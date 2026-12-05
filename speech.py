"""Toques de aviso e fala do JARVIS: voz neural offline (Piper) e, como alternativa, as vozes do Windows."""
from __future__ import annotations

import io
import math
import queue
import re
import struct
import threading
import time
import wave
import winsound
from datetime import datetime
from pathlib import Path

import numpy as np


def make_tone(notes: tuple[tuple[float, float], ...], volume: float = 0.28) -> bytes:
    rate, frames = 22050, bytearray()
    for freq, duration in notes:
        count = int(rate * duration)
        for i in range(count):
            attack = min(1.0, i / (rate * 0.006))
            envelope = attack * (1 - i / count) ** 2
            sample = math.sin(2 * math.pi * freq * i / rate) + 0.25 * math.sin(4 * math.pi * freq * i / rate)
            frames += struct.pack("<h", int(32767 * volume * envelope * sample))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(bytes(frames))
    return buffer.getvalue()


SOUNDS = {
    "escutando": make_tone(((659.3, 0.07), (987.8, 0.11)), volume=0.22),
    "confirmado": make_tone(((784.0, 0.09), (1174.7, 0.16))),
    "erro": make_tone(((523.3, 0.10), (392.0, 0.18)), volume=0.22),
}


def play(name: str) -> None:
    sound = SOUNDS.get(name)
    if sound:
        threading.Thread(target=winsound.PlaySound, args=(sound, winsound.SND_MEMORY | winsound.SND_NODEFAULT),
                         daemon=True).start()


def time_phrase(now: datetime) -> str:
    hour, minute = now.hour, now.minute
    if hour == 0:
        hours = "meia-noite"
    elif hour == 12:
        hours = "meio-dia"
    elif hour == 1:
        hours = "uma hora"
    else:
        hours = f"{hour} horas"
    verb = "É" if hour in (0, 1, 12) else "São"
    if minute == 0:
        return f"{verb} {hours} em ponto."
    minutes = "um minuto" if minute == 1 else f"{minute} minutos"
    return f"{verb} {hours} e {minutes}."


SPEECH_ASSEMBLY = "System.Speech, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35"
NEURAL_VOLUME = 0.7  # o Piper normaliza no pico; 0,7 deixa no volume das vozes do Windows
# O espeak-ng (que o Piper usa para a pronúncia) erra algumas palavras que o JARVIS fala sempre.
PRONUNCIATION = {"jarvis": "Djárvis", "modo": "môdo", "modos": "môdos"}


def neural_text(text: str) -> str:
    """Texto com a grafia que faz a voz neural pronunciar como no Brasil ("JARVIS" -> "Djárvis")."""
    return re.sub(r"[^\W\d_]+", lambda m: PRONUNCIATION.get(m.group().lower(), m.group()), text)


def neural_voices(folder: Path | None) -> list[dict]:
    """Vozes do Piper em `folder` (pt_BR-faber-medium.onnx + .onnx.json) -> [{id, nome, idioma, arquivo}]."""
    if folder is None or not folder.is_dir():
        return []
    voices = []
    for model in sorted(folder.glob("*.onnx")):
        if not model.with_suffix(".onnx.json").exists():
            continue
        parts = model.stem.split("-")  # idioma-nome-qualidade
        name = parts[1].capitalize() if len(parts) > 1 else model.stem
        voices.append({"id": f"piper:{model.stem}", "nome": f"{name} (neural)", "idioma": parts[0].replace("_", "-"),
                       "arquivo": model})
    return voices


class NeuralVoice:
    """Voz neural offline do Piper: gera frase por frase (~0,1 s cada) e toca enquanto gera a próxima."""

    def __init__(self, model: Path) -> None:
        from piper_tts import PiperVoice, SynthesisConfig

        self.voice = PiperVoice.load(str(model))
        self.config = SynthesisConfig(normalize_audio=True, volume=NEURAL_VOLUME)
        self.rate = self.voice.config.sample_rate

    def chunks(self, text: str):
        for chunk in self.voice.synthesize(neural_text(text), syn_config=self.config):
            yield chunk.audio_int16_array

    def audio(self, text: str) -> np.ndarray:
        return np.concatenate([np.zeros(0, dtype=np.int16), *self.chunks(text)])

    def speak(self, text: str) -> None:
        import sounddevice as sd

        with sd.OutputStream(samplerate=self.rate, channels=1, dtype="int16") as stream:
            stream.write(np.zeros(int(self.rate * 0.05), dtype=np.int16))  # alguns fones cortam o começo
            for samples in self.chunks(text):
                stream.write(samples)
        # sair do `with` chama stop(), que espera o fim do que ainda está no buffer


class Speaker:
    """Fila de fala numa thread própria; `busy()` diz se está falando (para a escuta não se ouvir).

    `voice` é o id escolhido nas Configurações: "piper:..." (neural), o nome de uma voz do Windows,
    ou "" para a automática (a primeira em português, com as neurais na frente).
    """

    TAIL = 0.6  # segundos de silêncio depois da fala antes de voltar a escutar

    def __init__(self, neural_dir: Path | None = None, notice=None) -> None:
        self.neural_dir = neural_dir
        self.notice = notice or (lambda message: None)  # o app passa algo que registra no histórico
        self.voice = ""
        self.voices: list[dict] = []
        self.error = ""
        self.ready = threading.Event()
        self._queue: queue.Queue = queue.Queue()
        self._speaking = threading.Event()
        self._last_end = 0.0
        self._files: dict[str, Path] = {}
        self._neural: dict[str, NeuralVoice] = {}
        self._broken: set[str] = set()
        try:
            # Carrega o .NET aqui, na thread principal. Importar `clr` numa thread enquanto o pywebview
            # o importa na principal deixa o módulo pela metade ("clr has no attribute AddReference").
            import clr  # pythonnet, o mesmo que o pywebview usa
            # O nome curto "System.Speech" não acha a DLL no GAC do .NET Framework; o nome completo acha.
            clr.AddReference(SPEECH_ASSEMBLY)
        except Exception as error:  # sem System.Speech: o JARVIS segue só com os toques
            self.error = str(error)
        threading.Thread(target=self._run, daemon=True).start()

    def busy(self) -> bool:
        return self._speaking.is_set() or not self._queue.empty() or time.monotonic() - self._last_end < self.TAIL

    def say(self, text: str) -> None:
        if text and text.strip():
            self._queue.put(text.strip())

    def list_voices(self) -> list[dict]:
        self.ready.wait(5)
        return self.voices

    def choose(self) -> str:
        """Id da voz que vai falar: a escolhida, se existir e funcionar; senão a primeira em português."""
        usable = [v for v in self.voices if v["id"] not in self._broken]
        if any(v["id"] == self.voice for v in usable):
            return self.voice
        return next((v["id"] for v in usable if v["idioma"].lower().startswith("pt")),
                    usable[0]["id"] if usable else "")

    def _neural_voice(self, voice_id: str) -> NeuralVoice | None:
        if voice_id not in self._files or voice_id in self._broken:
            return None
        if voice_id not in self._neural:
            try:
                voice = NeuralVoice(self._files[voice_id])
                voice.audio("Ok.")  # aquece a pronúncia e o modelo sem tocar nada: a 1ª resposta sai rápida
                self._neural[voice_id] = voice
            except Exception as error:
                self._voice_failed(voice_id, error)
                return None
        return self._neural[voice_id]

    def _voice_failed(self, voice_id: str, error: Exception) -> None:
        self._broken.add(voice_id)  # cai para a próxima voz (a do Windows)
        name = next((v["nome"] for v in self.voices if v["id"] == voice_id), voice_id)
        self.notice(f"A voz {name} falhou ({error}); usando outra voz.")

    def _run(self) -> None:
        sapi_error, self.error = self.error, ""
        neural = neural_voices(self.neural_dir)
        for voice in neural:  # o caminho do arquivo fica aqui; a página só recebe id, nome e idioma
            self._files[voice["id"]] = voice.pop("arquivo")
        synth = None
        windows: list[dict] = []
        if not sapi_error:
            try:
                from System.Speech.Synthesis import SpeechSynthesizer

                synth = SpeechSynthesizer()
                synth.SetOutputToDefaultAudioDevice()
                windows = [{"id": v.VoiceInfo.Name, "nome": v.VoiceInfo.Name, "idioma": v.VoiceInfo.Culture.Name}
                           for v in synth.GetInstalledVoices() if v.Enabled]
            except Exception as error:
                sapi_error, synth = str(error), None
        self.voices = neural + windows
        if not self.voices:  # sem voz nenhuma: o JARVIS segue só com os toques
            self.error = sapi_error or "nenhuma voz encontrada"
            self.ready.set()
            return
        self.ready.set()
        self._neural_voice(self.choose())  # carrega já (~1 s) para a primeira resposta não atrasar
        while True:
            text = self._queue.get()
            self._speaking.set()
            try:
                self._speak(text, synth)
            except Exception as error:  # ex.: a voz do Windows escolhida foi desinstalada
                self.notice(f"Não consegui falar “{text[:40]}”: {error}")
            finally:
                self._last_end = time.monotonic()
                self._speaking.clear()

    def _speak(self, text: str, synth) -> None:
        for _ in range(len(self.voices)):  # se a voz neural falhar, tenta a próxima
            voice_id = self.choose()
            if not voice_id:
                return
            if voice_id in self._files:
                voice = self._neural_voice(voice_id)
                if voice is None:
                    continue
                try:
                    voice.speak(text)
                    return
                except Exception as error:
                    self._voice_failed(voice_id, error)
                    continue
            if synth is not None:
                synth.SelectVoice(voice_id)
                synth.Speak(text)
            return
