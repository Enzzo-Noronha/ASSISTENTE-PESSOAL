"""Conversão do comandos.json dos formatos antigos para o v10."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import jarvis_web as jw  # noqa: E402

V9 = {
    "nome_usuario": "Enzzo",
    "microfone": {"nome_preferido": "Microfone (AB13X USB Audio)", "indice_reserva": 1},
    "som_confirmacao": False,
    "minimizar_para_bandeja": True,
    "iniciar_minimizado": True,
    "comandos": [{"id": "trabalho", "nome": "Modo trabalho", "frases": ["hora de trabalhar"], "atalho": "ctrl+alt+w",
                  "apps": [{"nome": "Claude", "app_id": "Claude!Claude"}, {"nome": "Spotify", "app_id": "Spotify!App"}]}],
}
V1 = {"atalho_trabalho": "ctrl+alt+w",
      "comandos": {"trabalho": {"frases": ["hora de trabalhar"], "apps": [{"nome": "Claude", "app_id": "Claude!Claude"}]}}}


class ConfigMigrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = jw.CONFIG
        jw.CONFIG = Path(self.temp.name) / "comandos.json"

    def tearDown(self):
        jw.CONFIG = self.original
        self.temp.cleanup()

    def write(self, data):
        jw.CONFIG.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_v9_vira_v10(self):
        self.write(V9)
        data, migrated = jw.load_config()
        self.assertTrue(migrated)
        self.assertEqual(data["versao_config"], 10)
        self.assertEqual(data["nome_usuario"], "Enzzo")
        self.assertFalse(data["som_confirmacao"])
        self.assertTrue(data["responder_falando"])
        self.assertEqual(data["sensibilidade_ativacao"], "media")
        self.assertEqual(data["modelo_whisper"], "base")
        work = data["comandos"][0]
        self.assertNotIn("apps", work)
        self.assertEqual(work["acoes"], [{"tipo": "app", "nome": "Claude", "app_id": "Claude!Claude"},
                                         {"tipo": "app", "nome": "Spotify", "app_id": "Spotify!App"}])
        self.assertIsNone(work["resposta"])
        ids = [c["id"] for c in data["comandos"]]
        self.assertEqual(ids, ["trabalho", *[c["id"] for c in jw.DEFAULT_COMMANDS]])

    def test_padroes_entram_uma_vez_so(self):
        self.write(V9)
        data, _ = jw.load_config()
        data["comandos"] = [c for c in data["comandos"] if c["id"] != "bloquear"]  # usuário excluiu um
        jw.write_config(data)
        again, migrated = jw.load_config()
        self.assertFalse(migrated)
        self.assertNotIn("bloquear", [c["id"] for c in again["comandos"]])
        self.assertEqual(len(again["comandos"]), len(jw.DEFAULT_COMMANDS))

    def test_padrao_com_id_existente_nao_duplica(self):
        v9 = json.loads(json.dumps(V9))
        v9["comandos"].append({"id": "horas", "nome": "Minhas horas", "frases": ["horas"], "atalho": "", "apps": []})
        self.write(v9)
        data, _ = jw.load_config()
        hours = [c for c in data["comandos"] if c["id"] == "horas"]
        self.assertEqual(len(hours), 1)
        self.assertEqual(hours[0]["nome"], "Minhas horas")

    def test_v1_vira_v10(self):
        self.write(V1)
        data, migrated = jw.load_config()
        self.assertTrue(migrated)
        work = data["comandos"][0]
        self.assertEqual(work["atalho"], "ctrl+alt+w")
        self.assertEqual(work["acoes"], [{"tipo": "app", "nome": "Claude", "app_id": "Claude!Claude"}])
        self.assertNotIn("atalho_trabalho", data)

    def test_sem_arquivo(self):
        data, migrated = jw.load_config()
        self.assertTrue(migrated)
        self.assertEqual(len(data["comandos"]), len(jw.DEFAULT_COMMANDS))

    def test_resposta(self):
        self.assertEqual(jw.Jarvis.response_for({"nome": "Modo trabalho", "acoes": [{"tipo": "app"}]}),
                         "Ok, Modo trabalho.")
        self.assertEqual(jw.Jarvis.response_for({"nome": "Horas", "acoes": [{"tipo": "horas"}]}), "")
        self.assertEqual(jw.Jarvis.response_for({"nome": "X", "resposta": "", "acoes": []}), "")
        self.assertEqual(jw.Jarvis.response_for({"nome": "X", "resposta": "Feito!", "acoes": [{"tipo": "horas"}]}),
                         "Feito!")


if __name__ == "__main__":
    unittest.main()
