"""Toques de aviso e fala do JARVIS (vozes offline do Windows via System.Speech)."""
from __future__ import annotations

import io
import math
import queue
import struct
import threading
import time
import wave
import winsound
from datetime import datetime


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


class Speaker:
    """Fila de fala numa thread própria; `busy()` diz se está falando (para a escuta não se ouvir)."""

    TAIL = 0.6  # segundos de silêncio depois da fala antes de voltar a escutar

    def __init__(self) -> None:
        self.voice = ""
        self.voices: list[dict] = []
        self.error = ""
        self.ready = threading.Event()
        self._queue: queue.Queue = queue.Queue()
        self._speaking = threading.Event()
        self._last_end = 0.0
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

    def _pick_voice(self, synth) -> None:
        names = [v["nome"] for v in self.voices]
        wanted = self.voice if self.voice in names else next(
            (v["nome"] for v in self.voices if v["idioma"].lower().startswith("pt")), "")
        if wanted:
            synth.SelectVoice(wanted)

    def _run(self) -> None:
        if self.error:
            self.ready.set()
            return
        try:
            from System.Speech.Synthesis import SpeechSynthesizer

            synth = SpeechSynthesizer()
            synth.SetOutputToDefaultAudioDevice()
            self.voices = [{"nome": v.VoiceInfo.Name, "idioma": v.VoiceInfo.Culture.Name}
                           for v in synth.GetInstalledVoices() if v.Enabled]
        except Exception as error:  # sem System.Speech: o JARVIS segue só com os toques
            self.error = str(error)
            self.ready.set()
            return
        self.ready.set()
        while True:
            text = self._queue.get()
            self._speaking.set()
            try:
                self._pick_voice(synth)
                synth.Speak(text)
            except Exception:
                pass
            finally:
                self._last_end = time.monotonic()
                self._speaking.clear()
