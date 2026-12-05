"""O que fazer com uma frase ouvida: comando cadastrado, app, regra embutida ou IA.

Função pura (sem janela, som nem rede) para a ordem de decisão poder ser testada frase por frase.
"""
from __future__ import annotations

from dataclasses import dataclass

from assistant import rule_intent
from voice import best_app, best_command, open_app_request, words_of


@dataclass
class Decision:
    tipo: str  # "nada" (só silêncio/ruído), "comando", "app", "regra" ou "ia" (ninguém entendeu localmente)
    command: dict | None = None
    app: dict | None = None
    intent: dict | None = None
    score: float = 0.0  # semelhança do melhor comando ou app (0-1)


def decide(text: str, commands: list[dict], apps: list[dict]) -> Decision:
    """Ordem: frase idêntica a um comando > app ("abre o X") > regra embutida > comando parecido > IA.

    Uma regra "forte" (citou o YouTube, mandou pesquisar, "abre o site") vale mais que um comando só
    parecido; uma regra fraca ("quero ouvir jazz", "toca a próxima") perde para qualquer comando que passe
    do limiar.
    """
    if not words_of(text):
        return Decision("nada")
    command, score = best_command(text, commands)
    app, app_score = None, 0.0
    query = open_app_request(text)
    if query:
        app, app_score = best_app(query, apps)
    use_app = app is not None and (command is None or app_score > score)
    rule = rule_intent(text) if max(score, app_score) < 1.0 else None
    if rule and not rule["forte"] and (command or use_app):
        rule = None
    if rule:
        return Decision("regra", intent=rule, score=max(score, app_score))
    if use_app:
        return Decision("app", app=app, score=app_score)
    if command:
        return Decision("comando", command=command, score=score)
    return Decision("ia", score=score)
