"""Tipos de ação que um comando do JARVIS pode executar: validação e execução."""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable

from speech import time_phrase

MEDIA_KEYS = {"tocar_pausar": "play/pause media", "proxima": "next track", "anterior": "previous track"}
VOLUME_KEYS = {"subir": ("volume up", 5), "descer": ("volume down", 5), "mudo": ("volume mute", 1)}
PROGRAM_EXTENSIONS = {".exe", ".lnk", ".bat", ".cmd", ".url"}
SPEAKING_TYPES = {"horas", "falar"}
TYPES = ("app", "site", "pasta", "programa", "midia", "volume", "bloquear", "horas", "falar")


class ActionError(ValueError):
    pass


def validate_action(raw: dict) -> dict:
    """Devolve a ação limpa ou levanta ActionError com uma mensagem para a interface."""
    if not isinstance(raw, dict):
        raise ActionError("Ação inválida.")
    kind = raw.get("tipo")
    if kind == "app":
        app_id, name = str(raw.get("app_id", "")).strip(), str(raw.get("nome", "")).strip()
        if not app_id:
            raise ActionError("Escolha um aplicativo.")
        return {"tipo": "app", "nome": name or app_id, "app_id": app_id}
    if kind == "site":
        url = str(raw.get("url", "")).strip()
        if not url:
            raise ActionError("Informe o endereço do site.")
        if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
            url = "https://" + url
        if not re.match(r"^https?://[^\s/]+\.[^\s/]+|^https?://localhost", url, re.I):
            raise ActionError(f"Endereço inválido: {url}")
        return {"tipo": "site", "url": url}
    if kind in ("pasta", "programa"):
        path = Path(str(raw.get("caminho", "")).strip().strip('"'))
        if not str(path) or str(path) == ".":
            raise ActionError("Escolha o caminho.")
        if kind == "pasta" and not path.is_dir():
            raise ActionError(f"Pasta não encontrada: {path}")
        if kind == "programa":
            if not path.is_file():
                raise ActionError(f"Arquivo não encontrado: {path}")
            if path.suffix.lower() not in PROGRAM_EXTENSIONS:
                raise ActionError("Escolha um programa (.exe, .lnk, .bat, .cmd ou .url).")
        return {"tipo": kind, "caminho": str(path)}
    if kind == "midia":
        action = raw.get("acao")
        if action not in MEDIA_KEYS:
            raise ActionError("Escolha a ação de mídia.")
        return {"tipo": "midia", "acao": action}
    if kind == "volume":
        action = raw.get("acao")
        if action not in VOLUME_KEYS:
            raise ActionError("Escolha a ação de volume.")
        return {"tipo": "volume", "acao": action}
    if kind in ("bloquear", "horas"):
        return {"tipo": kind}
    if kind == "falar":
        text = str(raw.get("texto", "")).strip()[:200]
        if not text:
            raise ActionError("Escreva o que o JARVIS deve falar.")
        return {"tipo": "falar", "texto": text}
    raise ActionError(f"Tipo de ação desconhecido: {kind}")


def describe(action: dict) -> str:
    kind = action.get("tipo")
    if kind == "app":
        return f"Abrir {action.get('nome', '')}"
    if kind == "site":
        return re.sub(r"^https?://(www\.)?", "", action.get("url", "")).split("/")[0]
    if kind in ("pasta", "programa"):
        return Path(action.get("caminho", "")).name or action.get("caminho", "")
    if kind == "midia":
        return {"tocar_pausar": "Tocar/pausar", "proxima": "Próxima faixa", "anterior": "Faixa anterior"}.get(action.get("acao"), "Mídia")
    if kind == "volume":
        return {"subir": "Volume +", "descer": "Volume −", "mudo": "Mudo"}.get(action.get("acao"), "Volume")
    return {"bloquear": "Bloquear tela", "horas": "Dizer as horas", "falar": "Falar texto"}.get(kind, str(kind))


def launch_app(app_id: str) -> None:
    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class SystemOps:
    """Operações reais do Windows. Os testes trocam por uma versão falsa."""

    def launch_app(self, app_id: str) -> None:
        launch_app(app_id)

    def open(self, target: str) -> None:
        os.startfile(target)

    def send_key(self, key: str) -> None:
        import keyboard
        keyboard.send(key)

    def lock(self) -> None:
        ctypes.windll.user32.LockWorkStation()


class ActionRunner:
    def __init__(self, speak: Callable[[str], None], system: SystemOps | None = None,
                 clock: Callable[[], datetime] = datetime.now) -> None:
        self.speak = speak
        self.system = system or SystemOps()
        self.clock = clock

    def run(self, action: dict) -> None:
        kind = action["tipo"]
        if kind == "app":
            self.system.launch_app(action["app_id"])
        elif kind == "site":
            self.system.open(action["url"])
        elif kind in ("pasta", "programa"):
            self.system.open(action["caminho"])
        elif kind == "midia":
            self.system.send_key(MEDIA_KEYS[action["acao"]])
        elif kind == "volume":
            key, times = VOLUME_KEYS[action["acao"]]
            for _ in range(times):
                self.system.send_key(key)
        elif kind == "bloquear":
            self.system.lock()
        elif kind == "horas":
            self.speak(time_phrase(self.clock()))
        elif kind == "falar":
            self.speak(action["texto"])
        else:
            raise ActionError(f"Tipo de ação desconhecido: {kind}")
