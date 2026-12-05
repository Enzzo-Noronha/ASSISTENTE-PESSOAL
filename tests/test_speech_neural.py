"""Voz neural (Piper): pronúncia, descoberta das vozes, escolha da voz e geração do áudio (sem tocar nada)."""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import speech  # noqa: E402

PIPER_DIR = ROOT / "models" / "piper"
FABER = PIPER_DIR / "pt_BR-faber-medium.onnx"


class PronunciationTest(unittest.TestCase):
    def test_grafias(self):
        self.assertEqual(speech.neural_text("Eu sou o JARVIS. Ok, Modo trabalho."), "Eu sou o Djárvis. Ok, môdo trabalho.")
        self.assertEqual(speech.neural_text("modos de jarvis"), "môdos de Djárvis")
        self.assertEqual(speech.neural_text("São 10 horas, Enzzo."), "São 10 horas, Enzzo.")  # resto intacto
        self.assertEqual(speech.neural_text("acomodou"), "acomodou")  # só palavras inteiras


class VoiceChoiceTest(unittest.TestCase):
    def test_descobre_as_vozes_da_pasta(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for name in ("pt_BR-faber-medium.onnx", "pt_BR-faber-medium.onnx.json", "en_US-sem-config.onnx"):
                (folder / name).write_bytes(b"")
            voices = speech.neural_voices(folder)
        self.assertEqual([(v["id"], v["nome"], v["idioma"]) for v in voices],
                         [("piper:pt_BR-faber-medium", "Faber (neural)", "pt-BR")])
        self.assertEqual(speech.neural_voices(None), [])
        self.assertEqual(speech.neural_voices(Path(temp) / "nao-existe"), [])

    def test_automatica_prefere_a_neural_e_respeita_a_escolha(self):
        speaker = speech.Speaker.__new__(speech.Speaker)
        speaker._broken = set()
        speaker.voices = [{"id": "piper:pt_BR-faber-medium", "idioma": "pt-BR"},
                          {"id": "Microsoft Zira Desktop", "idioma": "en-US"},
                          {"id": "Microsoft Maria Desktop", "idioma": "pt-BR"}]
        speaker.voice = ""
        self.assertEqual(speaker.choose(), "piper:pt_BR-faber-medium")
        speaker.voice = "Microsoft Maria Desktop"  # quem escolheu a Maria antes continua com ela
        self.assertEqual(speaker.choose(), "Microsoft Maria Desktop")
        speaker.voice = "voz que sumiu"
        self.assertEqual(speaker.choose(), "piper:pt_BR-faber-medium")
        speaker.voice = ""
        speaker._broken.add("piper:pt_BR-faber-medium")  # neural quebrada -> Windows em português
        self.assertEqual(speaker.choose(), "Microsoft Maria Desktop")


class BrokenVoiceTest(unittest.TestCase):
    def test_voz_quebrada_avisa_e_usa_a_do_windows(self):
        notices = []
        with tempfile.TemporaryDirectory() as temp:
            for name in ("pt_BR-quebrada-medium.onnx", "pt_BR-quebrada-medium.onnx.json"):
                (Path(temp) / name).write_bytes(b"isto nao e um modelo")
            speaker = speech.Speaker(Path(temp), notice=notices.append)
            self.assertTrue(speaker.ready.wait(10))
            deadline = time.time() + 10
            while not notices and time.time() < deadline:
                time.sleep(0.1)
        self.assertEqual(len(notices), 1)
        self.assertIn("Quebrada (neural) falhou", notices[0])
        windows_pt = [v["id"] for v in speaker.voices if v["idioma"] == "pt-BR" and not v["id"].startswith("piper:")]
        if windows_pt:
            self.assertEqual(speaker.choose(), windows_pt[0])


@unittest.skipUnless(FABER.exists(), "modelo do Faber ausente em models/piper")
class NeuralVoiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.voice = speech.NeuralVoice(FABER)

    def test_gera_audio(self):
        audio = self.voice.audio("Ok, modo trabalho.")
        seconds = len(audio) / self.voice.rate
        self.assertEqual(self.voice.rate, 22050)
        self.assertTrue(0.6 < seconds < 3, seconds)
        peak = np.abs(audio).max() / 32767
        self.assertAlmostEqual(peak, speech.NEURAL_VOLUME, delta=0.05)

    def test_le_numeros_por_extenso(self):
        phonemes = lambda text: self.voice.voice.phonemize(speech.neural_text(text))
        self.assertEqual(phonemes("São 10 horas e 15 minutos."), phonemes("São dez horas e quinze minutos."))
        self.assertEqual(phonemes("JARVIS"), phonemes("Djárvis"))

    def test_toca_frase_por_frase(self):
        written = []

        class FakeStream:
            def __init__(self, samplerate, channels, dtype):
                written.append(("abriu", samplerate, channels, dtype))

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                written.append(("fechou",))

            def write(self, data):
                written.append(("bloco", len(data)))

        with mock.patch("sounddevice.OutputStream", FakeStream):
            self.voice.speak("Bom dia. São dez horas.")
        self.assertEqual(written[0], ("abriu", 22050, 1, "int16"))
        self.assertEqual(written[-1], ("fechou",))
        blocks = [w[1] for w in written if w[0] == "bloco"]
        self.assertEqual(blocks[0], int(22050 * 0.05))  # silêncio inicial
        self.assertEqual(len(blocks), 3)  # silêncio + uma por frase

    def test_speaker_usa_a_neural(self):
        speaker = speech.Speaker(PIPER_DIR)
        self.assertTrue(speaker.ready.wait(10))
        self.assertEqual(speaker.voices[0]["id"], "piper:pt_BR-faber-medium")
        self.assertNotIn("arquivo", speaker.voices[0])  # a página não recebe caminhos
        self.assertEqual(speaker.choose(), "piper:pt_BR-faber-medium")
        self.assertEqual(speaker.error, "")


if __name__ == "__main__":
    unittest.main()
