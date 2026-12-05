"""Escolha do comando e do app a partir do texto transcrito pelo Whisper."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jarvis_web import DEFAULT_COMMANDS  # noqa: E402
from voice import best_app, best_command, open_app_request, words_of  # noqa: E402

COMMANDS = [{"id": "trabalho", "nome": "Modo trabalho", "frases": ["hora de trabalhar", "jarvis trabalhar"]},
            *DEFAULT_COMMANDS]
APPS = [{"nome": "Spotify", "app_id": "s"}, {"nome": "Google Chrome", "app_id": "c"},
        {"nome": "Claude", "app_id": "cl"}, {"nome": "ChatGPT / Codex", "app_id": "o"},
        {"nome": "Visual Studio Code", "app_id": "v"}]


def command_id(text):
    command, _ = best_command(text, COMMANDS)
    return command and command["id"]


def app_id(text):
    query = open_app_request(text)
    if not query:
        return None
    app, _ = best_app(query, APPS)
    return app and app["app_id"]


class BestCommandTest(unittest.TestCase):
    def test_frases_exatas_e_com_pontuacao(self):
        self.assertEqual(command_id("hora de trabalhar"), "trabalho")
        self.assertEqual(command_id("Hora de trabalhar."), "trabalho")
        self.assertEqual(command_id("Que horas são?"), "horas")
        self.assertEqual(command_id("Próxima música."), "musica-proxima")

    def test_ignora_chamada_e_por_favor(self):
        self.assertEqual(command_id("Ei Jarvis, hora de trabalhar"), "trabalho")
        self.assertEqual(command_id("Hey Jarvis, pausa a música por favor"), "musica-tocar-pausar")
        self.assertEqual(command_id("JARVIS. que horas são"), "horas")

    def test_erros_de_transcricao(self):
        self.assertEqual(command_id("hora de trabaia"), "trabalho")
        self.assertEqual(command_id("Almenta o volume."), "volume-subir")
        self.assertEqual(command_id("abaixa o volumi"), "volume-descer")

    def test_frase_dentro_de_frase_maior(self):
        self.assertEqual(command_id("acho que já é hora de trabalhar né"), "trabalho")

    def test_ruido_nao_vira_comando(self):
        for text in ("", "obrigado", "Legendas pela comunidade Amara.org", "o tempo hoje está bom", "Jarvis"):
            with self.subTest(text=text):
                self.assertIsNone(command_id(text))

    def test_words_of(self):
        self.assertEqual(words_of("Hey, JARVIS! Abre o Spotify, por favor."), ["abre", "o", "spotify"])


class OpenAppTest(unittest.TestCase):
    def test_pedidos_de_abrir(self):
        self.assertEqual(app_id("abre o Spotify"), "s")
        self.assertEqual(app_id("Abriu Spotify."), "s")
        self.assertEqual(app_id("Jarvis, abrir o Google Chrome"), "c")
        self.assertEqual(app_id("abre o chrome"), "c")
        self.assertEqual(app_id("abre o visual studio"), "v")
        self.assertEqual(app_id("inicia o Claude"), "cl")

    def test_nao_e_pedido_de_abrir(self):
        self.assertIsNone(open_app_request("hora de trabalhar"))
        self.assertIsNone(open_app_request("abre"))
        self.assertIsNone(open_app_request("ontem eu fui lá e abri a porta"))

    def test_app_inexistente(self):
        self.assertIsNone(app_id("abre o Photoshop"))


if __name__ == "__main__":
    unittest.main()
