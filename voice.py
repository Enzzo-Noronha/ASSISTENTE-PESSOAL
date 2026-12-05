"""Pipeline de voz do JARVIS: ativação -> gravação -> Whisper -> comando.

A ativação é o "Hey Jarvis" (openWakeWord em ONNX) ou uma frase livre em português (Vosk com gramática).
"""
from __future__ import annotations

import json
import math
import queue
import re
import threading
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000
BLOCK = 1280  # 80 ms, o tamanho que o openWakeWord espera
SENSITIVITY = {"baixa": 0.7, "media": 0.5, "alta": 0.35}
PHRASE_CONFIDENCE = {"baixa": 0.85, "media": 0.7, "alta": 0.55}  # confiança mínima do Vosk na frase própria
PHRASE_WORDS = (2, 4)
VOSK_MODEL = "vosk-model-small-pt-0.3"
COMMAND_THRESHOLD = 0.72
APP_THRESHOLD = 0.78
FILLERS = {"hey", "hei", "ei", "ey", "rei", "jarvis", "jarves", "jervis", "jarvi", "ok", "okay", "favor", "please"}
OPEN_VERBS = {"abre", "abrir", "abra", "abri", "abriu", "abro", "inicia", "iniciar", "inicie", "executa", "executar",
              "execute"}
APP_STOPWORDS = {"o", "a", "os", "as", "um", "uma", "do", "da", "de", "no", "na", "meu", "minha", "pra", "para",
                 "app", "aplicativo", "programa", "ai", "aí"}
PREROLL_BLOCKS = 2
END_SILENCE = 0.8
NO_SPEECH_TIMEOUT = 4.0
MAX_RECORDING = 7.0


# --------------------------------------------------------------------------- texto e correspondência

def normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


def words_of(text: str, drop_fillers: bool = True) -> list[str]:
    text = re.sub(r"\bpor favor\b", " ", normalize(text))
    words = re.findall(r"[a-z0-9]+", text)
    return [w for w in words if not (drop_fillers and w in FILLERS)]


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def phrase_score(text_words: list[str], phrase: str) -> float:
    target = words_of(phrase)
    if not target or not text_words:
        return 0.0
    text, wanted = " ".join(text_words), " ".join(target)
    if f" {wanted} " in f" {text} ":
        return 1.0
    present = sum(1 for w in target if w in text_words or any(_similar(w, t) >= 0.8 for t in text_words))
    return max(_similar(text, wanted), 0.95 * present / len(target))


def best_command(text: str, commands: list[dict]) -> tuple[dict | None, float]:
    """Comando mais parecido com o que foi dito; (None, melhor_nota) se nenhum passar do limiar."""
    text_words = words_of(text)
    best, best_score = None, 0.0
    for command in commands:
        for phrase in [*command.get("frases", []), command.get("nome", "")]:
            score = phrase_score(text_words, phrase)
            if score > best_score:
                best, best_score = command, score
    return (best, best_score) if best_score >= COMMAND_THRESHOLD else (None, best_score)


def open_app_request(text: str) -> list[str] | None:
    """Para "abre o Spotify" devolve ["spotify"]; None se não for um pedido de abrir app."""
    words = words_of(text)
    for index, word in enumerate(words[:3]):
        if word in OPEN_VERBS:
            rest = [w for w in words[index + 1:] if w not in APP_STOPWORDS]
            return rest or None
    return None


def best_app(query: list[str], apps: list[dict]) -> tuple[dict | None, float]:
    wanted = " ".join(query)
    compact = wanted.replace(" ", "")
    best, best_score = None, 0.0
    for app in apps:
        name_words = words_of(app.get("nome", ""), drop_fillers=False)
        if not name_words:
            continue
        name = " ".join(name_words)
        if wanted == name or compact == name.replace(" ", ""):
            score = 1.0
        elif f" {wanted} " in f" {name} ":
            score = 0.9
        else:
            score = max(_similar(wanted, name), _similar(compact, name.replace(" ", "")),
                        max(_similar(compact, w) for w in name_words) * 0.95)
        if score > best_score:
            best, best_score = app, score
    return (best, best_score) if best_score >= APP_THRESHOLD else (None, best_score)


def audio_level(chunk: np.ndarray) -> int:
    if chunk.size == 0:
        return 0
    rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
    if rms < 1:
        return 0
    return max(0, min(100, int((20 * math.log10(rms / 32768) + 60) / 60 * 100)))


# --------------------------------------------------------------------------- modelos

class WakeWord:
    """Port direto do pré-processamento do openWakeWord 0.6 (melspectrogram -> embedding -> classificador)."""

    def __init__(self, model_dir: Path) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = 1
        session = lambda name: ort.InferenceSession(str(model_dir / name), sess_options=options,
                                                    providers=["CPUExecutionProvider"])
        self.mel = session("melspectrogram.onnx")
        self.embedding = session("embedding_model.onnx")
        self.classifier = session("hey_jarvis_v0.1.onnx")
        self.classifier_input = self.classifier.get_inputs()[0].name
        self.frames = self.classifier.get_inputs()[0].shape[1]
        self.reset()

    def _melspectrogram(self, samples: np.ndarray) -> np.ndarray:
        spec = np.squeeze(self.mel.run(None, {"input": samples.astype(np.float32)[None, :]})[0])
        return spec / 10 + 2

    def _embed(self, windows: np.ndarray) -> np.ndarray:
        return self.embedding.run(None, {"input_1": windows.astype(np.float32)})[0].squeeze()

    def reset(self) -> None:
        self.raw = np.zeros(0, dtype=np.int16)
        self.mel_buffer = np.ones((76, 32), dtype=np.float32)
        noise = np.random.randint(-1000, 1000, SAMPLE_RATE * 4).astype(np.int16)
        spec = self._melspectrogram(noise)
        windows = [spec[i:i + 76] for i in range(0, spec.shape[0], 8) if spec[i:i + 76].shape[0] == 76]
        self.features = self._embed(np.array(windows)[..., None])
        self.predictions = 0

    def process(self, chunk: np.ndarray) -> float:
        self.raw = np.concatenate((self.raw, chunk))[-(BLOCK + 480):]
        self.mel_buffer = np.vstack((self.mel_buffer, self._melspectrogram(self.raw)))[-970:]
        window = self.mel_buffer[-76:][None, :, :, None]
        self.features = np.vstack((self.features, self._embed(window)))[-120:]
        score = float(self.classifier.run(None, {self.classifier_input: self.features[-self.frames:][None].astype(np.float32)})[0][0][0])
        self.predictions += 1
        return score if self.predictions >= 5 else 0.0


def phrase_words(text: str) -> list[str]:
    """Palavras da frase de ativação como o Vosk escreve: minúsculas, com acento, sem pontuação."""
    return re.findall(r"[^\W\d_]+", str(text).lower())


def vosk_model_present(path: Path) -> bool:
    return (path / "final.mdl").exists() or (path / "am" / "final.mdl").exists()


_vosk_models: dict[Path, object] = {}
_vosk_lock = threading.Lock()


def load_vosk(path: Path):
    """Modelo do Vosk em português, carregado uma vez só (~0,5 s, ~50 MB)."""
    with _vosk_lock:
        if path not in _vosk_models:
            from vosk import Model, SetLogLevel

            SetLogLevel(-1)
            if not vosk_model_present(path):
                raise FileNotFoundError(f"modelo do Vosk não encontrado em {path}")
            _vosk_models[path] = Model(str(path))
        return _vosk_models[path]


def check_phrase(model, text: str) -> tuple[str, str]:
    """(frase normalizada, erro). O erro é "" quando a frase serve como ativação."""
    words = phrase_words(text)
    phrase = " ".join(words)
    if len(words) < PHRASE_WORDS[0]:
        return phrase, "Use pelo menos duas palavras, como “ei computador”."
    if len(words) > PHRASE_WORDS[1]:
        return phrase, "Use no máximo quatro palavras."
    unknown = [w for w in dict.fromkeys(words) if model.vosk_model_find_word(w) < 0]
    if unknown:
        listed = ", ".join(f"“{w}”" for w in unknown)
        return phrase, (f"O reconhecedor em português não conhece {listed}. "
                        "Troque por palavras do português (nomes como “Jarvis” não funcionam).")
    return phrase, ""


class PhraseDetector:
    """Frase de ativação livre: o Vosk só pode escolher entre a frase e [unk] (qualquer outra coisa).

    Dispara quando um trecho de fala termina exatamente na frase, dita sozinha (antes dela pode haver ruído).
    """

    def __init__(self, model, phrase: str) -> None:
        from vosk import KaldiRecognizer

        self.words = phrase_words(phrase)
        self.phrase = " ".join(self.words)
        grammar = json.dumps([self.phrase, "[unk]"], ensure_ascii=False)
        self.recognizer = KaldiRecognizer(model, SAMPLE_RATE, grammar)
        self.recognizer.SetWords(True)

    def reset(self) -> None:
        self.recognizer.Reset()

    def process(self, chunk: np.ndarray) -> float:
        """Confiança (0-1) no bloco em que a frase acaba de ser reconhecida; 0 nos outros."""
        if not self.recognizer.AcceptWaveform(chunk.astype(np.int16).tobytes()):
            return 0.0
        words = json.loads(self.recognizer.Result()).get("result", [])
        while words and words[0]["word"] == "[unk]":
            words = words[1:]
        if [w["word"] for w in words] != self.words:
            return 0.0
        return float(min(w["conf"] for w in words))


class Transcriber:
    def __init__(self, size: str, bundled: Path, cache: Path) -> None:
        from faster_whisper import WhisperModel

        local = bundled / f"whisper-{size}"
        source = str(local) if (local / "model.bin").exists() else size
        self.model = WhisperModel(source, device="cpu", compute_type="int8", cpu_threads=4, download_root=str(cache))

    def transcribe(self, audio: np.ndarray, prompt: str = "") -> str:
        segments, _ = self.model.transcribe(audio, language="pt", beam_size=1, best_of=1, temperature=0.0,
                                            condition_on_previous_text=False, without_timestamps=True,
                                            initial_prompt=prompt or None, vad_filter=False)
        kept = [s.text.strip() for s in segments if not (s.no_speech_prob > 0.6 and s.avg_logprob < -1.0)]
        return " ".join(t for t in kept if t).strip()


class CommandRecorder:
    """Grava o comando depois do "Hey Jarvis" até 0,8 s de silêncio (Silero VAD do faster-whisper)."""

    def __init__(self, preroll: list[np.ndarray]) -> None:
        from faster_whisper.vad import VadOptions

        self.preroll = list(preroll)
        self.chunks: list[np.ndarray] = []
        self.blocks_since_check = 0
        self.options = VadOptions(threshold=0.5, min_silence_duration_ms=300, speech_pad_ms=0, min_speech_duration_ms=150)

    def _speech(self) -> list[dict]:
        from faster_whisper.vad import get_speech_timestamps

        return get_speech_timestamps(np.concatenate(self.chunks).astype(np.float32) / 32768, self.options)

    def add(self, chunk: np.ndarray) -> str | None:
        """None = continua gravando; "pronto" = tem fala; "vazio" = ninguém falou."""
        self.chunks.append(chunk)
        self.blocks_since_check += 1
        samples = len(self.chunks) * BLOCK
        seconds = samples / SAMPLE_RATE
        if seconds >= MAX_RECORDING:
            return "pronto" if self._speech() else "vazio"
        if self.blocks_since_check < 5:
            return None
        self.blocks_since_check = 0
        speech = self._speech()
        if not speech:
            return "vazio" if seconds >= NO_SPEECH_TIMEOUT else None
        return "pronto" if (samples - speech[-1]["end"]) / SAMPLE_RATE >= END_SILENCE else None

    def audio(self) -> np.ndarray:
        return np.concatenate(self.preroll + self.chunks).astype(np.float32) / 32768


# --------------------------------------------------------------------------- motor

class VoiceEngine:
    """Thread de áudio. Fala com o app pelo `handler` (métodos voice_*) e pelos callables abaixo."""

    def __init__(self, handler, models_dir: Path, cache_dir: Path) -> None:
        self.handler = handler
        self.models_dir = models_dir
        self.cache_dir = cache_dir
        self.stop = threading.Event()
        self.restart = threading.Event()
        self.manual = threading.Event()
        self.paused = False
        self.sensitivity = "media"
        self.whisper_size = "base"
        self.wake_phrase = ""  # "" = "Hey Jarvis"; senão a frase própria (só ela ativa)
        self.mute = lambda: False
        self.prompt = lambda: ""
        self.wake: WakeWord | None = None
        self.phrase: PhraseDetector | None = None
        self.whisper: Transcriber | None = None
        self.busy = False

    def start(self) -> None:
        threading.Thread(target=self.run, daemon=True).start()

    def set_sensitivity(self, level: str) -> None:
        self.sensitivity = level if level in SENSITIVITY else "media"

    def vosk_model(self):
        return load_vosk(self.models_dir / VOSK_MODEL)

    def set_wake_phrase(self, phrase: str) -> None:
        """Troca a ativação na hora: "" volta ao "Hey Jarvis". Levanta exceção se o Vosk não carregar."""
        detector = PhraseDetector(self.vosk_model(), phrase) if phrase else None
        self.wake_phrase = detector.phrase if detector else ""
        self.phrase = detector

    def detector(self):
        return self.phrase or self.wake

    def threshold(self, detector) -> float:
        table = PHRASE_CONFIDENCE if isinstance(detector, PhraseDetector) else SENSITIVITY
        return table[self.sensitivity]

    def listen_now(self) -> None:
        self.manual.set()

    def load(self) -> bool:
        self.handler.voice_state("carregando")
        try:
            self.wake = WakeWord(self.models_dir / "openwakeword")
        except Exception as error:
            self.handler.voice_state("erro", f"O modelo do “Hey Jarvis” não carregou: {error}")
            return False
        if self.wake_phrase and self.phrase is None:
            try:
                self.set_wake_phrase(self.wake_phrase)
            except Exception as error:
                self.wake_phrase = ""
                self.handler.voice_notice(f"A frase de ativação não carregou ({error}); usando “Hey Jarvis”.")
        for size in dict.fromkeys([self.whisper_size, "base"]):
            try:
                self.whisper = Transcriber(size, self.models_dir, self.cache_dir)
                if size != self.whisper_size:
                    self.handler.voice_notice(f"Whisper {self.whisper_size} indisponível; usando o base.")
                return True
            except Exception as error:
                failure = error
        self.handler.voice_state("erro", f"O Whisper não carregou: {failure}")
        return False

    def run(self) -> None:
        if not self.load():
            return
        while not self.stop.is_set():
            try:
                self.stream()
            except Exception as error:
                self.handler.voice_state("erro", f"Microfone indisponível: {error}")
                self.restart.wait(5)

    def stream(self) -> None:
        import sounddevice as sd

        self.restart.clear()
        device = self.handler.resolve_device()
        if device is None:
            raise RuntimeError("nenhum microfone encontrado")
        audio: queue.Queue[bytes] = queue.Queue()

        def receive(indata, frames, time_info, status):
            audio.put(bytes(indata))

        recorder: CommandRecorder | None = None
        recent: list[np.ndarray] = []
        counter = 0
        with sd.RawInputStream(samplerate=SAMPLE_RATE, blocksize=BLOCK, dtype="int16", channels=1,
                               device=device["indice"], callback=receive):
            self.handler.voice_device(device)
            self.handler.voice_state("aguardando")
            while not self.stop.is_set() and not self.restart.is_set():
                try:
                    chunk = np.frombuffer(audio.get(timeout=0.5), dtype=np.int16)
                except queue.Empty:
                    continue
                counter += 1
                if counter % 3 == 0:
                    self.handler.voice_level(0 if self.paused else audio_level(chunk))
                if self.paused:
                    recorder = None
                    self.manual.clear()
                    continue
                if recorder is not None:
                    result = recorder.add(chunk)
                    if result == "pronto":
                        self.transcribe(recorder.audio())
                        recorder = None
                    elif result == "vazio":
                        recorder = None
                        self.detector().reset()
                        self.handler.voice_nothing()
                    continue
                if self.busy:
                    continue
                recent = (recent + [chunk])[-PREROLL_BLOCKS:]
                if self.manual.is_set():
                    self.manual.clear()
                    recorder = CommandRecorder([])
                    self.handler.voice_wake("manual")
                    continue
                detector = self.detector()
                score = detector.process(chunk)
                if score > 0 and score >= self.threshold(detector) and not self.mute():
                    detector.reset()
                    recorder = CommandRecorder(recent)
                    self.handler.voice_wake("palavra")

    def transcribe(self, audio: np.ndarray) -> None:
        self.busy = True
        self.handler.voice_state("entendendo")

        def work():
            started = time.monotonic()
            try:
                text = self.whisper.transcribe(audio, self.prompt())
            except Exception as error:
                text = ""
                self.handler.voice_notice(f"Erro ao transcrever: {error}")
            try:
                self.handler.voice_heard(text, time.monotonic() - started)
            finally:
                self.detector().reset()
                self.busy = False
                if not self.paused:
                    self.handler.voice_state("aguardando")

        threading.Thread(target=work, daemon=True).start()
