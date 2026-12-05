"""Erros não somem: arquivo corrompido não impede o JARVIS de abrir, e tudo vai para o erros.log."""
import json
import logging
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import jarvis_web as jw  # noqa: E402


class TempDataTest(unittest.TestCase):
    """CONFIG, DATA_DIR e HISTORY_FILE numa pasta temporária; ganchos de exceção restaurados no fim."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.saved = (jw.CONFIG, jw.DATA_DIR, jw.HISTORY_FILE, sys.excepthook, threading.excepthook)
        jw.CONFIG = self.dir / "comandos.json"
        jw.DATA_DIR = self.dir / "data"
        jw.HISTORY_FILE = jw.DATA_DIR / "historico.json"

    def tearDown(self):
        jw.CONFIG, jw.DATA_DIR, jw.HISTORY_FILE, sys.excepthook, threading.excepthook = self.saved
        for handler in jw.log.handlers[:]:
            jw.log.removeHandler(handler)
            handler.close()
        jw.log.addHandler(logging.NullHandler())  # como no import: sem log configurado, nada vai para o console
        self.temp.cleanup()

    def log_text(self):
        for handler in jw.log.handlers:
            handler.flush()
        path = jw.DATA_DIR / jw.LOG_NAME
        return path.read_text(encoding="utf-8") if path.exists() else ""


class CorruptFilesTest(TempDataTest):
    def test_config_corrompido_abre_com_padroes_e_guarda_copia(self):
        jw.CONFIG.write_text('{"comandos": [ {"id": "trabalho", ', encoding="utf-8")
        notices = []
        data, migrated = jw.load_config(notices)
        self.assertEqual([c["id"] for c in data["comandos"]], [c["id"] for c in jw.DEFAULT_COMMANDS])
        self.assertTrue(migrated)
        backups = list(self.dir.glob("comandos.corrompido-*.json"))
        self.assertEqual(len(backups), 1)
        self.assertIn('"trabalho"', backups[0].read_text(encoding="utf-8"))  # nada se perde
        self.assertFalse(jw.CONFIG.exists())
        self.assertEqual(len(notices), 1)
        self.assertIn("comandos padrão", notices[0])
        self.assertIn(backups[0].name, notices[0])

    def test_config_que_nao_e_objeto_tambem_e_corrompido(self):
        jw.CONFIG.write_text("[1, 2, 3]", encoding="utf-8")
        notices = []
        data, _ = jw.load_config(notices)
        self.assertIn("esperava dict", notices[0])
        self.assertEqual(len(data["comandos"]), len(jw.DEFAULT_COMMANDS))

    def test_config_bom_nao_gera_aviso(self):
        jw.write_config({"nome_usuario": "Ana", "comandos": []})
        notices = []
        data, _ = jw.load_config(notices)
        self.assertEqual(data["nome_usuario"], "Ana")
        self.assertEqual(notices, [])

    def test_historico_corrompido_recomeca_e_guarda_copia(self):
        jw.DATA_DIR.mkdir()
        jw.HISTORY_FILE.write_text('[{"t": "2026-12-05T10:00:00", "tipo": "coma', encoding="utf-8")
        notices = []
        history = jw.History(notices)
        self.assertEqual(history.items, [])
        self.assertEqual(len(list(jw.DATA_DIR.glob("historico.corrompido-*.json"))), 1)
        self.assertIn("recomeçou vazio", notices[0])

    def test_historico_grava_inteiro_sem_sobrar_temporario(self):
        history = jw.History()
        history.add("sistema", "um")
        history.add("comando", "dois", "voz", "Ouvi")
        self.assertEqual([i["texto"] for i in json.loads(jw.HISTORY_FILE.read_text(encoding="utf-8"))], ["um", "dois"])
        self.assertEqual(sorted(p.name for p in jw.DATA_DIR.iterdir()), ["historico.json"])

    def test_queda_no_meio_da_gravacao_mantem_o_arquivo_antigo(self):
        history = jw.History()
        history.add("sistema", "antes")
        with mock.patch.object(jw.os, "replace", side_effect=OSError("disco cheio")):
            history.add("sistema", "depois")  # falha ao trocar: o arquivo antigo fica intacto
        self.assertEqual([i["texto"] for i in json.loads(jw.HISTORY_FILE.read_text(encoding="utf-8"))], ["antes"])


class LoggingTest(TempDataTest):
    def test_avisos_e_erros_de_thread_vao_para_o_log(self):
        path = jw.setup_logging()
        self.assertEqual(path, jw.DATA_DIR / jw.LOG_NAME)
        jw.log.warning("teste de aviso")

        def broken():
            raise RuntimeError("falha dentro da thread")

        thread = threading.Thread(target=broken, name="voz-teste")
        thread.start()
        thread.join()
        text = self.log_text()
        self.assertIn("teste de aviso", text)
        self.assertIn("Erro na thread voz-teste", text)
        self.assertIn("RuntimeError: falha dentro da thread", text)

    def test_chamar_duas_vezes_nao_duplica(self):
        jw.setup_logging()
        jw.setup_logging()
        jw.log.warning("uma vez")
        self.assertEqual(self.log_text().count("uma vez"), 1)

    def test_falha_ao_abrir_mostra_aviso_e_registra(self):
        with mock.patch.object(jw, "run_app", side_effect=RuntimeError("comandos.json sem permissão")), \
                mock.patch.object(jw.ctypes.windll.user32, "MessageBoxW") as box, \
                mock.patch.object(jw.os, "_exit") as exit_:
            jw.main()
        exit_.assert_called_once_with(1)
        message = box.call_args[0][1]
        self.assertIn("comandos.json sem permissão", message)
        self.assertIn(jw.LOG_NAME, message)
        self.assertIn("comandos.json sem permissão", self.log_text())


class StartupNoticeTest(TempDataTest):
    def test_aviso_de_config_corrompida_entra_no_historico(self):
        jw.CONFIG.write_text("{quebrado", encoding="utf-8")
        with mock.patch.object(jw, "Speaker"), mock.patch.object(jw, "VoiceEngine"), \
                mock.patch.object(jw, "ActionRunner"):
            jarvis = jw.Jarvis()
        self.assertTrue(jarvis.config_recreated)
        with mock.patch.object(jarvis, "register_hotkeys"), mock.patch.object(jarvis, "sync_startup"), \
                mock.patch.object(jarvis, "start_tray"), mock.patch.object(jw.threading, "Thread"):
            jarvis.start(None)
        texts = [(i["tipo"], i["texto"]) for i in jarvis.history.recent()]
        self.assertTrue(any(kind == "erro" and "comandos.json estava corrompido" in text for kind, text in texts), texts)
        self.assertFalse(any("convertida" in text for _, text in texts))  # não finge que foi uma conversão
        self.assertTrue(jw.CONFIG.exists())  # recriado com os padrões


if __name__ == "__main__":
    unittest.main()
