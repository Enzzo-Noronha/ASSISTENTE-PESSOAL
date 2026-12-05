"""Frase de ativação própria (Vosk): validação, configuração e detecção em áudio sintetizado."""
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jarvis_web as jw  # noqa: E402
import voice  # noqa: E402

MODEL_DIR = ROOT / "models" / voice.VOSK_MODEL
HAS_MODEL = voice.vosk_model_present(MODEL_DIR)
SPEECH = "System.Speech, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35"
CLIPS = {
    "ei_computador": "Ei computador.",
    "ei_computador_e_comando": "Ei computador, hora de trabalhar.",
    "ola_assistente": "Olá assistente.",
    "computador_no_meio": "O computador está ligado desde cedo.",
    "palavras_separadas": "Ei, você viu meu computador?",
    "conversa": "Hoje eu fui ao mercado comprar pão e leite.",
}


def synthesize(folder: Path) -> bool:
    """Gera os áudios com a voz em português do Windows; False se não houver como."""
    try:
        import clr

        clr.AddReference(SPEECH)
        from System.Speech.AudioFormat import AudioBitsPerSample, AudioChannel, SpeechAudioFormatInfo
        from System.Speech.Synthesis import SpeechSynthesizer
    except Exception:
        return False
    synth = SpeechSynthesizer()
    voices = [v.VoiceInfo.Name for v in synth.GetInstalledVoices() if v.VoiceInfo.Culture.Name == "pt-BR"]
    if not voices:
        return False
    synth.SelectVoice(voices[0])
    fmt = SpeechAudioFormatInfo(16000, AudioBitsPerSample.Sixteen, AudioChannel.Mono)
    for name, text in CLIPS.items():
        synth.SetOutputToWaveFile(str(folder / f"{name}.wav"), fmt)
        synth.Speak(text)
    synth.SetOutputToNull()
    return True


class PhraseTextTest(unittest.TestCase):
    def test_normaliza_como_o_vosk(self):
        self.assertEqual(voice.phrase_words("  Ei, Computador! "), ["ei", "computador"])
        self.assertEqual(voice.phrase_words("Olá   ASSISTENTE"), ["olá", "assistente"])
        self.assertEqual(voice.phrase_words("sexta-feira 13"), ["sexta", "feira"])


@unittest.skipUnless(HAS_MODEL, "modelo do Vosk ausente em models/")
class PhraseCheckTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = voice.load_vosk(MODEL_DIR)

    def test_frase_valida(self):
        self.assertEqual(voice.check_phrase(self.model, "Ei, Computador!"), ("ei computador", ""))
        self.assertEqual(voice.check_phrase(self.model, "olá assistente")[1], "")

    def test_tamanho(self):
        self.assertIn("duas palavras", voice.check_phrase(self.model, "computador")[1])
        self.assertIn("quatro", voice.check_phrase(self.model, "ei meu caro amigo computador")[1])

    def test_palavra_fora_do_portugues(self):
        phrase, error = voice.check_phrase(self.model, "Hey Jarvis")
        self.assertEqual(phrase, "hey jarvis")
        self.assertIn("“jarvis”", error)

    def test_configuracao(self):
        """save_settings valida a frase antes de salvar e normaliza o texto."""
        engine = voice.VoiceEngine(None, ROOT / "models", Path(tempfile.gettempdir()))
        fake = SimpleNamespace(config=dict(jw.DEFAULTS), voice=engine)
        values = {"ativacao": "frase", "frase_ativacao": "Ei, computador"}
        self.assertEqual(jw.Jarvis.check_wake(fake, values), ("ei computador", ""))
        self.assertEqual(values["frase_ativacao"], "ei computador")
        self.assertIn("jarvis", jw.Jarvis.check_wake(fake, {"ativacao": "frase", "frase_ativacao": "oi jarvis"})[1])
        self.assertEqual(jw.Jarvis.check_wake(fake, {"ativacao": "hey_jarvis"}), ("", ""))
        self.assertEqual(jw.Jarvis.check_wake(fake, {"nome_usuario": "Ana"}), (None, ""))
        self.assertTrue(jw.Jarvis.check_wake(fake, {"ativacao": "outra"})[1])

    def test_motor_troca_na_hora(self):
        engine = voice.VoiceEngine(None, ROOT / "models", Path(tempfile.gettempdir()))
        engine.wake = "hey-jarvis"
        engine.set_wake_phrase("Olá assistente")
        self.assertIsInstance(engine.detector(), voice.PhraseDetector)
        self.assertEqual(engine.wake_phrase, "olá assistente")
        engine.set_sensitivity("alta")
        self.assertEqual(engine.threshold(engine.detector()), voice.PHRASE_CONFIDENCE["alta"])
        engine.set_wake_phrase("")
        self.assertEqual(engine.detector(), "hey-jarvis")
        self.assertEqual(engine.threshold(engine.detector()), voice.SENSITIVITY["alta"])


@unittest.skipUnless(HAS_MODEL, "modelo do Vosk ausente em models/")
class PhraseDetectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.temp.name)
        if not synthesize(cls.folder):
            cls.temp.cleanup()
            raise unittest.SkipTest("sem voz pt-BR do Windows para gerar os áudios")
        cls.model = voice.load_vosk(MODEL_DIR)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def audio(self, name: str, noise: bool = False) -> np.ndarray:
        with wave.open(str(self.folder / f"{name}.wav")) as w:
            clip = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
        rng = np.random.default_rng(7)
        floor = np.sqrt(np.mean(clip ** 2) / 10 ** 1.5) if noise else 40.0  # ruído a ~15 dB
        signal = np.concatenate((rng.normal(0, floor, 16000), clip + (rng.normal(0, floor, len(clip)) if noise else 0),
                                 rng.normal(0, floor, 24000)))
        return np.clip(signal, -32768, 32767).astype(np.int16)

    def best(self, phrase: str, audio: np.ndarray) -> float:
        detector = voice.PhraseDetector(self.model, phrase)
        blocks = (audio[i:i + voice.BLOCK] for i in range(0, len(audio), voice.BLOCK))
        return max(detector.process(block) for block in blocks)

    def test_dispara_com_a_frase(self):
        for name, noise in (("ei_computador", False), ("ei_computador", True), ("ei_computador_e_comando", False)):
            with self.subTest(name=name, noise=noise):
                self.assertGreaterEqual(self.best("ei computador", self.audio(name, noise)), voice.PHRASE_CONFIDENCE["media"])
        self.assertGreaterEqual(self.best("olá assistente", self.audio("ola_assistente")), voice.PHRASE_CONFIDENCE["media"])

    def test_nao_dispara_com_outras_falas(self):
        for name in ("computador_no_meio", "palavras_separadas", "conversa", "ola_assistente"):
            for noise in (False, True):
                with self.subTest(name=name, noise=noise):
                    self.assertEqual(self.best("ei computador", self.audio(name, noise)), 0.0)

    def test_reset_limpa_o_que_ja_ouviu(self):
        detector = voice.PhraseDetector(self.model, "ei computador")
        audio = self.audio("ei_computador")
        cut = len(audio) // 2 // voice.BLOCK * voice.BLOCK
        for i in range(0, cut, voice.BLOCK):
            detector.process(audio[i:i + voice.BLOCK])
        detector.reset()
        rest = [detector.process(audio[i:i + voice.BLOCK]) for i in range(cut, len(audio), voice.BLOCK)]
        self.assertEqual(max(rest), 0.0)


if __name__ == "__main__":
    unittest.main()
