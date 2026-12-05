"""Ordem de decisão das frases ouvidas (routing.decide): o que cada frase faz de verdade.

Compara o efeito, não o caminho: "pausar música" pode ser o comando cadastrado ou a regra embutida,
desde que acabe em tocar/pausar.
"""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import jarvis_web as jw  # noqa: E402
from routing import decide  # noqa: E402

WORK = {"id": "trabalho", "nome": "Modo trabalho", "frases": ["hora de trabalhar"], "atalho": "ctrl+alt+w",
        "resposta": None, "acoes": [{"tipo": "app", "nome": "Claude", "app_id": "Claude!Claude"},
                                    {"tipo": "app", "nome": "Spotify", "app_id": "Spotify!App"}]}
COMMANDS = [WORK, *copy.deepcopy(jw.DEFAULT_COMMANDS)]
APPS = [{"nome": "Spotify", "app_id": "Spotify!App"}, {"nome": "Claude", "app_id": "Claude!Claude"},
        {"nome": "Bloco de Notas", "app_id": "notepad"}, {"nome": "Calculadora", "app_id": "calc"}]


def outcome(decision) -> tuple:
    """Efeito da decisão, num formato fácil de comparar."""
    if decision.tipo in ("nada", "ia"):
        return (decision.tipo,)
    if decision.tipo == "app":
        return ("app", decision.app["app_id"])
    if decision.tipo == "comando":
        actions = decision.command["acoes"]
        if len(actions) == 1 and actions[0]["tipo"] in ("midia", "volume"):
            return (actions[0]["tipo"], actions[0]["acao"])
        return ("comando", decision.command["id"])
    intent = decision.intent
    if intent["acao"] in ("midia", "volume"):
        return (intent["acao"], intent["controle"])
    if intent["acao"] == "youtube":
        return ("youtube", "aleatoria" if intent.get("aleatoria") else intent["busca"])
    if intent["acao"] == "pesquisar":
        return ("pesquisar", intent["busca"])
    return ("site", intent["url"])


CASES = {
    # comandos cadastrados
    "Que horas são?": ("comando", "horas"),
    "Hey Jarvis, hora de trabalhar.": ("comando", "trabalho"),
    "bloquear computador": ("comando", "bloquear"),
    "pausar música": ("midia", "tocar_pausar"),
    "toca uma música": ("midia", "tocar_pausar"),
    "próxima música": ("midia", "proxima"),
    # mídia e volume sem comando exato (v14: "toca a próxima" chegou a ir para o YouTube)
    "toca a próxima": ("midia", "proxima"),
    "pula essa música aí": ("midia", "proxima"),
    "volta a música": ("midia", "anterior"),
    "aumenta o som": ("volume", "subir"),
    "abaixa o volume": ("volume", "descer"),
    # apps
    "abre o Spotify": ("app", "Spotify!App"),
    "abre o bloco de notas": ("app", "notepad"),
    "Abra a calculadora, por favor.": ("app", "calc"),
    # regras embutidas
    "abre o youtube": ("site", "https://www.youtube.com"),
    "abre o site do G1": ("site", "https://g1.globo.com"),
    "toca Coldplay no YouTube": ("youtube", "Coldplay"),
    "coloca uma música aleatória no youtube pra mim": ("youtube", "aleatoria"),
    "toca música no YouTube": ("youtube", "aleatoria"),  # regra forte vence "tocar música" (só parecido)
    "pesquisa como fazer bolo de cenoura": ("pesquisar", "como fazer bolo de cenoura"),
    # ninguém entende localmente: IA
    "qual é a capital da Austrália": ("ia",),
    "bota um som aí": ("ia",),
    "liga a luz da sala": ("ia",),
    # só ruído
    "": ("nada",),
    "...": ("nada",),
    "Hey Jarvis.": ("nada",),
}


class RoutingTest(unittest.TestCase):
    def test_frases(self):
        for text, expected in CASES.items():
            with self.subTest(text=text):
                self.assertEqual(outcome(decide(text, COMMANDS, APPS)), expected)

    def test_frase_do_usuario_vence_regra(self):
        rock = {"id": "rock", "nome": "Rock no Spotify", "frases": ["toca rock"], "atalho": "", "resposta": None,
                "acoes": [{"tipo": "site", "url": "https://open.spotify.com/playlist/rock"}]}
        commands = [*COMMANDS, rock]
        self.assertEqual(outcome(decide("toca rock", commands, APPS)), ("comando", "rock"))
        # a frase cadastrada inteira dentro do que foi dito também ganha da regra do YouTube
        self.assertEqual(outcome(decide("toca rock no YouTube", commands, APPS)), ("comando", "rock"))
        # sem a frase, a regra continua valendo
        self.assertEqual(outcome(decide("toca jazz no YouTube", commands, APPS)), ("youtube", "jazz"))

    def test_app_vence_comando_parecido(self):
        tasks = {"id": "tarefas", "nome": "Bloco de tarefas", "frases": ["abre o bloco de tarefas"], "atalho": "",
                 "resposta": None, "acoes": [{"tipo": "pasta", "caminho": "C:\\Tarefas"}]}
        commands = [*COMMANDS, tasks]
        # sem o app na lista, o comando parecido passa do limiar e seria usado...
        self.assertEqual(outcome(decide("abre o bloco de notas", commands, [])), ("comando", "tarefas"))
        # ...mas o app com o nome falado ganha dele
        self.assertEqual(outcome(decide("abre o bloco de notas", commands, APPS)), ("app", "notepad"))

    def test_nome_do_comando_dito_inteiro_vence_app(self):
        # nome ou frase cadastrada inteira dentro do que foi dito vale 1,0: é escolha do usuário
        notes = {"id": "notas", "nome": "Notas", "frases": ["abrir minhas notas"], "atalho": "", "resposta": None,
                 "acoes": [{"tipo": "pasta", "caminho": "C:\\Notas"}]}
        self.assertEqual(outcome(decide("abre o bloco de notas", [*COMMANDS, notes], APPS)), ("comando", "notas"))

    def test_regra_fraca_perde_para_comando(self):
        play = {"id": "jazz", "nome": "Jazz", "frases": ["quero ouvir um jazz"], "atalho": "", "resposta": None,
                "acoes": [{"tipo": "site", "url": "https://open.spotify.com/jazz"}]}
        # "quero ouvir jazz" é regra fraca do YouTube; o comando parecido (sem o "um") ganha
        self.assertEqual(outcome(decide("quero ouvir jazz", [*COMMANDS, play], APPS)), ("comando", "jazz"))
        self.assertEqual(outcome(decide("quero ouvir jazz", COMMANDS, APPS)), ("youtube", "jazz"))

    def test_nota_do_melhor_comando(self):
        decision = decide("que horas são", COMMANDS, APPS)
        self.assertEqual(decision.score, 1.0)
        self.assertLess(decide("qual é a capital da Austrália", COMMANDS, APPS).score, 0.72)


if __name__ == "__main__":
    unittest.main()
