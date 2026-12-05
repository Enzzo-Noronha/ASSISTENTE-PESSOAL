"""Pedidos livres: regras embutidas, links do YouTube/busca e a ponte com o Ollama (sem rede de verdade)."""
import io
import json
import sys
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import assistant  # noqa: E402
from assistant import (Brain, BrainError, parse_intent, rule_intent, sanity_check, site_url, system_prompt,  # noqa: E402
                       youtube_url)


class RuleIntentTest(unittest.TestCase):
    def check(self, text, **expected):
        intent = rule_intent(text)
        self.assertIsNotNone(intent, text)
        for key, value in expected.items():
            self.assertEqual(intent.get(key), value, f"{text!r}: {intent}")
        return intent

    def test_random_music_on_youtube(self):
        self.check("coloca uma música aleatória no youtube pra mim", acao="youtube", aleatoria=True, forte=True)
        self.check("toca qualquer coisa", acao="youtube", aleatoria=True)
        self.check("Hey Jarvis, coloca alguma música no YouTube", acao="youtube", aleatoria=True)
        self.check("Coloque uma música leatória no YouTube.", acao="youtube", aleatoria=True)  # como o Whisper ouve

    def test_artist_on_youtube(self):
        self.check("toca Coldplay no YouTube", acao="youtube", busca="Coldplay", forte=True)
        self.check("Por favor, toca Djavan no You Tube.", acao="youtube", busca="Djavan", forte=True)
        self.check("põe aquela música do Legião Urbana, tempo perdido", acao="youtube",
                   busca="Legião Urbana tempo perdido", forte=False)
        self.check("quero ouvir jazz", acao="youtube", busca="jazz", forte=False)

    def test_leaves_play_command_alone(self):
        self.assertIsNone(rule_intent("toca uma música"))  # é o comando de tocar/pausar
        self.assertIsNone(rule_intent("bota um som aí"))  # vago: fica para a IA

    def test_media_and_volume_controls(self):
        cases = {"toca a próxima": ("midia", "proxima"), "pula essa música aí": ("midia", "proxima"),
                 "volta a anterior": ("midia", "anterior"), "pausa o vídeo": ("midia", "tocar_pausar"),
                 "para a música": ("midia", "tocar_pausar"), "continua": ("midia", "tocar_pausar"),
                 "aumenta o som": ("volume", "subir"), "bota mais alto": ("volume", "subir"),
                 "abaixa um pouco o volume": ("volume", "descer"), "deixa mais baixinho": ("volume", "descer"),
                 "silencia": ("volume", "mudo")}
        for text, (action, control) in cases.items():
            self.check(text, acao=action, controle=control, forte=False)
        for text in ("toca a próxima e aumenta o som", "pula para o capítulo dois", "mais"):
            intent = rule_intent(text)
            self.assertFalse(intent and intent["acao"] in ("midia", "volume"), f"{text!r}: {intent}")

    def test_search(self):
        self.check("pesquisa como fazer bolo de cenoura", acao="pesquisar", busca="como fazer bolo de cenoura")
        self.check("pesquisa no google o preço do dólar", acao="pesquisar", busca="o preço do dólar")
        self.check("Esquisa como fazer bolo de senoula.", acao="pesquisar", busca="como fazer bolo de senoula")
        self.check("procura vídeos de gato no youtube", acao="youtube", busca="vídeos de gato", modo="pesquisar")
        self.assertIsNone(rule_intent("pesquisa"))

    def test_sites(self):
        self.check("abre o site do G1", acao="site", url="https://g1.globo.com", forte=True)
        self.check("abre o youtube", acao="site", url="https://www.youtube.com", forte=False)
        self.check("abre o site uol.com.br", acao="site", url="https://uol.com.br")
        self.assertIsNone(rule_intent("abre o bloco de notas"))  # app: fica para o open_app_request

    def test_not_a_rule(self):
        for text in ("qual é a capital da Austrália", "bota um som aí", "que horas são", ""):
            self.assertIsNone(rule_intent(text), text)


class LinksTest(unittest.TestCase):
    def test_site_url(self):
        self.assertEqual(site_url("Mercado Livre"), "https://www.mercadolivre.com.br")
        self.assertEqual(site_url("github.com/python"), "https://github.com/python")
        self.assertTrue(site_url("Folha de São Paulo").startswith("https://duckduckgo.com/?q=%21ducky%20Folha"))

    def test_youtube_url(self):
        self.assertEqual(youtube_url("rock", finder=lambda q: "abcdefghijk"), "https://www.youtube.com/watch?v=abcdefghijk")
        self.assertEqual(youtube_url("rock", mix=True, finder=lambda q: "abcdefghijk"),
                         "https://www.youtube.com/watch?v=abcdefghijk&list=RDabcdefghijk")

    def test_youtube_url_falls_back_to_results(self):
        def broken(query):
            raise OSError("sem internet")
        self.assertEqual(youtube_url("samba de raiz", finder=broken),
                         "https://www.youtube.com/results?search_query=samba+de+raiz")
        self.assertIn("results?", youtube_url("x", finder=lambda q: None))


class ParseIntentTest(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_intent('{"acao": "youtube", "busca": " rock "}'), {"acao": "youtube", "busca": "rock"})

    def test_text_around_json(self):
        self.assertEqual(parse_intent('Claro! {"acao": "pesquisar", "busca": "clima"} pronto')["busca"], "clima")

    def test_garbage(self):
        self.assertEqual(parse_intent("não sei"), {"acao": "nenhuma"})
        self.assertEqual(parse_intent('{"acao": "formatar_disco"}'), {"acao": "nenhuma"})
        self.assertEqual(parse_intent('["youtube"]'), {"acao": "nenhuma"})

    def test_media_control_from_ai(self):
        self.assertEqual(parse_intent('{"acao": "midia", "controle": "proxima"}'), {"acao": "midia", "controle": "proxima"})
        self.assertEqual(parse_intent('{"acao": "midia", "controle": "volume_subir"}'), {"acao": "volume", "controle": "subir"})
        self.assertEqual(parse_intent('{"acao": "midia", "controle": "mudo"}'), {"acao": "volume", "controle": "mudo"})
        self.assertEqual(parse_intent('{"acao": "midia", "controle": "desligar_pc"}'), {"acao": "nenhuma"})
        self.assertEqual(parse_intent('{"acao": "midia"}'), {"acao": "nenhuma"})

    def test_sanity_check(self):
        mute = {"acao": "volume", "controle": "mudo"}
        self.assertEqual(sanity_check(mute, "liga a luz da sala"), {"acao": "nenhuma"})
        self.assertEqual(sanity_check(mute, "tira o som do vídeo"), mute)
        made_up = {"acao": "responder", "resposta": "O Flamengo ganhou."}
        self.assertEqual(sanity_check(made_up, "quem ganhou o jogo do Flamengo ontem"),
                         {"acao": "pesquisar", "busca": "quem ganhou o jogo do Flamengo ontem"})
        today = {"acao": "responder", "resposta": "Hoje é sábado."}
        self.assertEqual(sanity_check(today, "que dia é hoje"), today)
        self.assertEqual(sanity_check({"acao": "responder", "resposta": "Canberra."}, "capital da Austrália")["acao"], "responder")

    def test_answer_without_text(self):
        self.assertEqual(parse_intent('{"acao": "responder", "resposta": "  "}')["acao"], "nenhuma")

    def test_limits(self):
        self.assertEqual(len(parse_intent(json.dumps({"acao": "responder", "resposta": "a" * 900}))["resposta"]), 400)

    def test_prompt_has_date_and_name(self):
        prompt = system_prompt(datetime(2026, 12, 5, 14, 30), "Enzzo")
        self.assertIn("sábado, 5 de dezembro de 2026, 14:30", prompt)
        self.assertIn("Enzzo", prompt)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class BrainTest(unittest.TestCase):
    def http_error(self, code, body=b'{"error": "x"}'):
        return urllib.error.HTTPError("http://x", code, "erro", {}, io.BytesIO(body))

    def test_ask_parses_reply(self):
        reply = {"message": {"content": '{"acao": "responder", "resposta": "56."}'}}
        with mock.patch.object(assistant.urllib.request, "urlopen", return_value=FakeResponse(json.dumps(reply).encode())) as opened:
            intent = Brain().ask("qwen2.5:1.5b", "quanto é 7 vezes 8")
        self.assertEqual(intent, {"acao": "responder", "resposta": "56."})
        sent = json.loads(opened.call_args[0][0].data)
        self.assertEqual(sent["model"], "qwen2.5:1.5b")
        self.assertEqual(sent["messages"][-1]["content"], "quanto é 7 vezes 8")
        self.assertIn("format", sent)

    def test_errors_become_short_messages(self):
        cases = [(self.http_error(402), "sem créditos"), (self.http_error(401), "ollama signin"),
                 (self.http_error(404), "não está instalado"),
                 (urllib.error.URLError(ConnectionRefusedError()), "não está aberto"),
                 (urllib.error.URLError(TimeoutError()), "demorou"), (TimeoutError(), "demorou")]
        for error, words in cases:
            with mock.patch.object(assistant.urllib.request, "urlopen", side_effect=error):
                with self.assertRaises(BrainError) as caught:
                    Brain().ask("glm-5.3-flash:cloud", "oi")
            self.assertIn(words, str(caught.exception))

    def test_models_split_local_and_cloud(self):
        tags = {"models": [{"name": "qwen2.5:1.5b"}, {"name": "nomic-embed-text:latest"},
                           {"name": "glm-5.3-flash:cloud"}, {"name": "gemma4:31b-cloud"}]}
        with mock.patch.object(assistant.urllib.request, "urlopen", return_value=FakeResponse(json.dumps(tags).encode())):
            models = Brain().models()
        self.assertEqual(models, {"local": ["qwen2.5:1.5b"], "nuvem": ["gemma4:31b-cloud", "glm-5.3-flash:cloud"]})


if __name__ == "__main__":
    unittest.main()
