"""Validação e execução das ações, com as operações do Windows simuladas."""
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from actions import ActionError, ActionRunner, validate_action  # noqa: E402
from speech import time_phrase  # noqa: E402


class FakeSystem:
    def __init__(self):
        self.calls = []

    def launch_app(self, app_id):
        self.calls.append(("app", app_id))

    def open(self, target):
        self.calls.append(("open", target))

    def send_key(self, key):
        self.calls.append(("key", key))

    def lock(self):
        self.calls.append(("lock",))


class ValidateActionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.exe = self.dir / "programa.exe"
        self.exe.write_bytes(b"")
        self.txt = self.dir / "nota.txt"
        self.txt.write_text("x")

    def tearDown(self):
        self.temp.cleanup()

    def test_app(self):
        self.assertEqual(validate_action({"tipo": "app", "nome": " Spotify ", "app_id": "s!App"}),
                         {"tipo": "app", "nome": "Spotify", "app_id": "s!App"})
        with self.assertRaises(ActionError):
            validate_action({"tipo": "app", "nome": "Spotify"})

    def test_site(self):
        self.assertEqual(validate_action({"tipo": "site", "url": "youtube.com"})["url"], "https://youtube.com")
        self.assertEqual(validate_action({"tipo": "site", "url": "http://localhost:3000"})["url"], "http://localhost:3000")
        for bad in ("", "isso não é site", "https://semponto"):
            with self.subTest(url=bad), self.assertRaises(ActionError):
                validate_action({"tipo": "site", "url": bad})

    def test_pasta(self):
        self.assertEqual(validate_action({"tipo": "pasta", "caminho": str(self.dir)})["caminho"], str(self.dir))
        with self.assertRaises(ActionError):
            validate_action({"tipo": "pasta", "caminho": str(self.dir / "nao-existe")})
        with self.assertRaises(ActionError):
            validate_action({"tipo": "pasta", "caminho": str(self.exe)})

    def test_programa(self):
        self.assertEqual(validate_action({"tipo": "programa", "caminho": f'"{self.exe}"'})["caminho"], str(self.exe))
        with self.assertRaises(ActionError):
            validate_action({"tipo": "programa", "caminho": str(self.txt)})
        with self.assertRaises(ActionError):
            validate_action({"tipo": "programa", "caminho": str(self.dir / "sumiu.exe")})

    def test_midia_volume(self):
        self.assertEqual(validate_action({"tipo": "midia", "acao": "proxima"}), {"tipo": "midia", "acao": "proxima"})
        self.assertEqual(validate_action({"tipo": "volume", "acao": "mudo"}), {"tipo": "volume", "acao": "mudo"})
        with self.assertRaises(ActionError):
            validate_action({"tipo": "midia", "acao": "rebobinar"})
        with self.assertRaises(ActionError):
            validate_action({"tipo": "volume", "acao": "maximo"})

    def test_sem_campos_e_falar(self):
        self.assertEqual(validate_action({"tipo": "bloquear", "extra": 1}), {"tipo": "bloquear"})
        self.assertEqual(validate_action({"tipo": "horas"}), {"tipo": "horas"})
        self.assertEqual(validate_action({"tipo": "falar", "texto": "x" * 300})["texto"], "x" * 200)
        with self.assertRaises(ActionError):
            validate_action({"tipo": "falar", "texto": "  "})

    def test_tipo_desconhecido(self):
        for raw in ({"tipo": "formatar"}, {}, "app", None):
            with self.subTest(raw=raw), self.assertRaises(ActionError):
                validate_action(raw)


class ActionRunnerTest(unittest.TestCase):
    def setUp(self):
        self.system = FakeSystem()
        self.spoken = []
        self.runner = ActionRunner(self.spoken.append, self.system, clock=lambda: datetime(2026, 12, 5, 14, 30))

    def test_executa_cada_tipo(self):
        self.runner.run({"tipo": "app", "nome": "Spotify", "app_id": "s!App"})
        self.runner.run({"tipo": "site", "url": "https://youtube.com"})
        self.runner.run({"tipo": "pasta", "caminho": r"C:\Users"})
        self.runner.run({"tipo": "midia", "acao": "tocar_pausar"})
        self.runner.run({"tipo": "volume", "acao": "descer"})
        self.runner.run({"tipo": "volume", "acao": "mudo"})
        self.runner.run({"tipo": "bloquear"})
        self.assertEqual(self.system.calls, [
            ("app", "s!App"), ("open", "https://youtube.com"), ("open", r"C:\Users"),
            ("key", "play/pause media"), *[("key", "volume down")] * 5, ("key", "volume mute"), ("lock",)])

    def test_falas(self):
        self.runner.run({"tipo": "horas"})
        self.runner.run({"tipo": "falar", "texto": "Bora trabalhar!"})
        self.assertEqual(self.spoken, ["São 14 horas e 30 minutos.", "Bora trabalhar!"])
        self.assertEqual(self.system.calls, [])

    def test_frase_das_horas(self):
        cases = {(0, 0): "É meia-noite em ponto.", (0, 5): "É meia-noite e 5 minutos.",
                 (1, 1): "É uma hora e um minuto.", (12, 0): "É meio-dia em ponto.",
                 (13, 0): "São 13 horas em ponto.", (23, 59): "São 23 horas e 59 minutos."}
        for (hour, minute), expected in cases.items():
            with self.subTest(hora=f"{hour}:{minute}"):
                self.assertEqual(time_phrase(datetime(2026, 1, 1, hour, minute)), expected)


if __name__ == "__main__":
    unittest.main()
