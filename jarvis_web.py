"""JARVIS: assistente de voz local para Windows (backend da interface HTML)."""
from __future__ import annotations

import copy
import ctypes
import json
import logging
import os
import random
import re
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import winreg
from collections import deque
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

import keyboard
import psutil
import pystray
import sounddevice as sd
import webview
from PIL import Image, ImageDraw

from actions import SPEAKING_TYPES, ActionError, ActionRunner, describe, launch_app, validate_action
from assistant import RANDOM_MUSIC, Brain, BrainError, search_url, youtube_results, youtube_url
from routing import decide
from speech import Speaker, play
from voice import SENSITIVITY, VoiceEngine, best_app, check_phrase, phrase_words, words_of

APP_NAME = "JARVIS"
VERSION = "v15"
CONFIG_VERSION = 10
FROZEN = getattr(sys, "frozen", False)
ROOT = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", ROOT))
HTML = RESOURCE_ROOT / "web" / "index.html"
MODELS_DIR = RESOURCE_ROOT / "models"
CONFIG = ROOT / "comandos.json"
DATA_DIR = Path(os.environ.get("APPDATA", str(ROOT))) / APP_NAME
HISTORY_FILE = DATA_DIR / "historico.json"
CACHE_DIR = Path(os.environ.get("LOCALAPPDATA", str(ROOT))) / APP_NAME / "models"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_ARG = "--inicializacao"
INSTANCE_PORT = int(os.environ.get("JARVIS_INSTANCE_PORT", "47653"))  # outra porta só para testar lado a lado
BOOL_SETTINGS = ("som_confirmacao", "minimizar_para_bandeja", "iniciar_minimizado", "responder_falando",
                 "ia_ativa", "ia_nuvem")
WAKE_MODES = ("hey_jarvis", "frase")  # "frase" = só a frase própria ativa
CHOICE_SETTINGS = {"sensibilidade_ativacao": tuple(SENSITIVITY), "modelo_whisper": ("base", "small"),
                   "ativacao": WAKE_MODES}
TEXT_SETTINGS = ("nome_usuario", "voz_tts", "frase_ativacao", "ia_modelo_local", "ia_modelo_nuvem")
CLOUD_RETRY = 300  # segundos sem tentar a nuvem depois de uma falha (sem créditos, sem internet...)
SETTINGS = (*TEXT_SETTINGS, *BOOL_SETTINGS, *CHOICE_SETTINGS)
DEFAULTS = {
    "nome_usuario": "",
    "microfone": {"nome_preferido": "", "indice_reserva": None},
    "som_confirmacao": True,
    "minimizar_para_bandeja": True,
    "iniciar_minimizado": True,
    "responder_falando": True,
    "voz_tts": "",
    "sensibilidade_ativacao": "media",
    "modelo_whisper": "base",
    "ativacao": "hey_jarvis",
    "frase_ativacao": "",
    "ia_ativa": True,  # pedidos livres: o que não for comando vai para a IA do Ollama
    "ia_nuvem": True,  # tenta primeiro o modelo da nuvem; se falhar, usa o local
    "ia_modelo_local": "qwen2.5:1.5b",
    "ia_modelo_nuvem": "glm-5.3-flash:cloud",
    "comandos": [],
}
DEFAULT_COMMANDS = [
    {"id": "horas", "nome": "Que horas são", "frases": ["que horas são", "me diz as horas"], "atalho": "",
     "resposta": None, "acoes": [{"tipo": "horas"}]},
    {"id": "musica-tocar-pausar", "nome": "Tocar ou pausar música",
     "frases": ["pausar música", "tocar música", "pausa a música", "continua a música"], "atalho": "",
     "resposta": "", "acoes": [{"tipo": "midia", "acao": "tocar_pausar"}]},
    {"id": "musica-proxima", "nome": "Próxima música", "frases": ["próxima música", "pula a música"], "atalho": "",
     "resposta": "", "acoes": [{"tipo": "midia", "acao": "proxima"}]},
    {"id": "musica-anterior", "nome": "Música anterior", "frases": ["música anterior", "volta a música"],
     "atalho": "", "resposta": "", "acoes": [{"tipo": "midia", "acao": "anterior"}]},
    {"id": "volume-subir", "nome": "Aumentar volume", "frases": ["aumentar volume", "aumenta o volume", "mais alto"],
     "atalho": "", "resposta": "", "acoes": [{"tipo": "volume", "acao": "subir"}]},
    {"id": "volume-descer", "nome": "Diminuir volume", "frases": ["diminuir volume", "abaixa o volume", "mais baixo"],
     "atalho": "", "resposta": "", "acoes": [{"tipo": "volume", "acao": "descer"}]},
    {"id": "bloquear", "nome": "Bloquear computador", "frases": ["bloquear computador", "bloqueia o computador"],
     "atalho": "", "resposta": "Bloqueando o computador.", "acoes": [{"tipo": "bloquear"}]},
]
ORIGINS = {"voz": "por voz", "atalho": "pelo atalho", "interface": "pela interface", "bandeja": "pela bandeja"}
TRANSIENT_EVENTS = {"level", "metrics", "metrics_history"}
METRICS_INTERVAL = 2  # segundos
METRICS_KEPT = 150  # 5 minutos de amostras para o gráfico da Visão geral
LOG_NAME = "erros.log"  # em DATA_DIR, ao lado do histórico
log = logging.getLogger("jarvis")
log.addHandler(logging.NullHandler())  # sem setup_logging (testes, import): não escreve nada


# --------------------------------------------------------------------------- helpers

def normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", normalize(text)).strip("-") or "comando"


def setup_logging() -> Path | None:
    """O .exe não tem console: avisos e exceções não tratadas (de qualquer thread) vão para erros.log."""
    path = DATA_DIR / LOG_NAME
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=1, encoding="utf-8", delay=True)
    except OSError:
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(message)s"))
    for old in log.handlers[:]:
        log.removeHandler(old)
        old.close()
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False

    def thread_hook(args):
        if args.exc_type is not SystemExit:
            log.error("Erro na thread %s", getattr(args.thread, "name", "?"),
                      exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = lambda kind, value, tb: log.critical("Erro não tratado", exc_info=(kind, value, tb))
    threading.excepthook = thread_hook
    return path


def read_json(path: Path, kind: type, notices: list[str] | None, fallback: str):
    """Conteúdo de um JSON do JARVIS, ou None se não existir.

    Corrompido (ou do tipo errado): guarda uma cópia ao lado, avisa em `notices` e devolve None, para o
    JARVIS abrir com os padrões em vez de fechar sem dizer nada.
    """
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, kind):
            raise ValueError(f"esperava {kind.__name__}, veio {type(data).__name__}")
        return data
    except ValueError as error:  # JSONDecodeError e UnicodeDecodeError são ValueError
        backup = path.with_name(f"{path.stem}.corrompido-{datetime.now():%Y%m%d-%H%M%S}{path.suffix}")
        try:
            os.replace(path, backup)
            kept = f" A cópia ficou em {backup.name}."
        except OSError:
            kept = ""
        message = f"{path.name} estava corrompido ({error}) {fallback}.{kept}"
        log.error(message)
        if notices is not None:
            notices.append(message)
        return None


def write_json(path: Path, data, indent: int | None = None) -> None:
    """Grava num temporário e troca: se o PC desligar no meio, o arquivo antigo continua inteiro."""
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
    os.replace(temp, path)


def load_config(notices: list[str] | None = None) -> tuple[dict, bool]:
    """Lê comandos.json e converte formatos antigos. Devolve (config, mudou)."""
    data = read_json(CONFIG, dict, notices, "e o JARVIS abriu com os comandos padrão") or {}
    migrated = False
    old = data.get("comandos")
    if isinstance(old, dict):  # v1-v8: {"trabalho": {...}} + "atalho_trabalho"
        hotkey = data.pop("atalho_trabalho", "")
        data["comandos"] = [
            {"id": key, "nome": "Modo trabalho" if key == "trabalho" else key.capitalize(),
             "frases": value.get("frases", []), "atalho": hotkey if key == "trabalho" else "",
             "apps": value.get("apps", [])}
            for key, value in old.items()
        ]
        migrated = True
    for key, value in DEFAULTS.items():
        data.setdefault(key, copy.deepcopy(value))
    if data.get("versao_config", 0) < CONFIG_VERSION:  # v9: "apps" -> "acoes" + comandos padrão
        for command in data["comandos"]:
            apps = command.pop("apps", None) or []
            command.setdefault("acoes", [{"tipo": "app", "nome": a.get("nome", ""), "app_id": a["app_id"]}
                                         for a in apps if a.get("app_id")])
        taken = {c.get("id") for c in data["comandos"]}
        data["comandos"].extend(copy.deepcopy(c) for c in DEFAULT_COMMANDS if c["id"] not in taken)
        data["versao_config"] = CONFIG_VERSION
        migrated = True
    for command in data["comandos"]:
        command.setdefault("id", slugify(command.get("nome", "")))
        command.setdefault("frases", [])
        command.setdefault("atalho", "")
        command.setdefault("acoes", [])
        command.setdefault("resposta", None)
    return data, migrated


def write_config(config: dict) -> None:
    write_json(CONFIG, config, indent=2)


def tray_image() -> Image.Image:
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((4, 4, 60, 60), outline="#FBD920", width=7)
    draw.ellipse((22, 22, 42, 42), fill="#FBD920")
    return image


def input_devices() -> list[dict]:
    """Microfones pela API MME, que aceita 16 kHz em qualquer placa."""
    apis = sd.query_hostapis()
    mme = next((i for i, api in enumerate(apis) if api["name"] == "MME"), None)
    devices, seen = [], set()
    for index, device in enumerate(sd.query_devices()):
        if device["max_input_channels"] < 1 or (mme is not None and device["hostapi"] != mme):
            continue
        if device["name"] in seen:
            continue
        seen.add(device["name"])
        devices.append({"indice": index, "nome": device["name"]})
    return devices


def claim_instance(show_existing: bool):
    """Retorna (servidor, outro_jarvis_aberto)."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        server.bind(("127.0.0.1", INSTANCE_PORT))
        server.listen(4)
        return server, False
    except OSError:
        server.close()
    try:
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
        with socket.create_connection(("127.0.0.1", INSTANCE_PORT), timeout=2) as client:
            client.settimeout(2)
            client.sendall(b"show" if show_existing else b"ping")
            if client.recv(16) == b"jarvis":
                return None, True
    except OSError:
        pass
    return None, False


class History:
    LIMIT = 1000

    def __init__(self, notices: list[str] | None = None) -> None:
        self.lock = threading.Lock()
        try:
            self.items = read_json(HISTORY_FILE, list, notices, "e o histórico recomeçou vazio") or []
        except OSError as error:
            log.warning("Não consegui ler o histórico: %s", error)
            self.items = []

    def add(self, kind: str, text: str, origin: str = "", detail: str = "") -> dict:
        item = {"t": datetime.now().isoformat(timespec="seconds"), "tipo": kind, "texto": text, "origem": origin}
        if detail:
            item["detalhe"] = detail
        with self.lock:
            self.items = (self.items + [item])[-self.LIMIT:]
            self._save()
        return item

    def recent(self, limit: int = 500) -> list[dict]:
        with self.lock:
            return self.items[-limit:]

    def clear(self) -> None:
        with self.lock:
            self.items = []
            self._save()

    def _save(self) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            write_json(HISTORY_FILE, self.items)
        except OSError as error:
            log.warning("Não consegui salvar o histórico: %s", error)


# --------------------------------------------------------------------------- core

class Jarvis:
    def __init__(self) -> None:
        self.notices: list[str] = []  # arquivos corrompidos na abertura: vão para o histórico em start()
        self.config, self.migrated = load_config(self.notices)
        self.config_recreated = bool(self.notices)
        self.history = History(self.notices)
        self.window = None
        self.tray = None
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.ready = False
        self.pending: list[str] = []
        self.visible = True
        self.quitting = False
        self.paused = False
        self.device = None
        self.listen_state = {"estado": "carregando", "mensagem": ""}
        self.last_heard: dict | None = None
        self.metrics: deque[dict] = deque(maxlen=METRICS_KEPT)
        self.last_run: dict[str, float] = {}
        self.hotkeys_enabled = True
        self.hotkey_handles: list = []
        self.installed = None
        self.tray_notified = False
        self.brain = Brain()
        self.local_error = ""

        self.speaker = Speaker(MODELS_DIR / "piper", notice=lambda message: self.record("erro", message, "sistema"))
        self.speaker.voice = self.config.get("voz_tts", "")
        self.actions = ActionRunner(self.speaker.say)
        self.voice = VoiceEngine(self, MODELS_DIR, CACHE_DIR)
        self.voice.whisper_size = self.config.get("modelo_whisper", "base")
        self.voice.set_sensitivity(self.config.get("sensibilidade_ativacao", "media"))
        if self.config.get("ativacao") == "frase":
            self.voice.wake_phrase = self.config.get("frase_ativacao", "")  # o Vosk carrega junto com os modelos
        self.voice.mute = self.speaker.busy
        self.voice.prompt = self.whisper_prompt

    @property
    def commands(self) -> list[dict]:
        return self.config["comandos"]

    def start(self, server) -> None:
        if self.migrated:
            if self.persist() is None and not self.config_recreated:
                self.history.add("sistema", "Configuração convertida para v10 (ações e comandos padrão)", "sistema")
        self.register_hotkeys()
        self.sync_startup()
        self.history.add("sistema", f"JARVIS {VERSION} iniciado", "sistema")
        for notice in self.notices:
            self.history.add("erro", notice, "sistema")
        log.info("JARVIS %s iniciado", VERSION)
        self.voice.start()
        threading.Thread(target=self.monitor, daemon=True).start()
        threading.Thread(target=self.serve_instance, args=(server,), daemon=True).start()
        threading.Thread(target=self.installed_apps, daemon=True).start()
        self.start_tray()

    # ---- ponte Python -> página
    def emit(self, kind: str, value=None) -> None:
        payload = json.dumps({"kind": kind, "value": value})
        with self.lock:
            if not self.ready:
                if kind not in TRANSIENT_EVENTS:
                    self.pending = (self.pending + [payload])[-100:]
                return
        self._send(payload)

    def _send(self, payload: str) -> None:
        try:
            self.window.evaluate_js(f"window.jarvisEvent({payload})")
        except Exception:
            pass

    def bootstrap(self) -> dict:
        with self.lock:
            self.ready = True
            pending, self.pending = self.pending, []

        def flush():
            time.sleep(0.3)
            for payload in pending:
                self._send(payload)

        threading.Thread(target=flush, daemon=True).start()
        self.speaker.ready.wait(2)
        return {
            "versao": VERSION,
            "config": self.settings(),
            "comandos": self.commands_state(),
            "dispositivos": [d["nome"] for d in input_devices()],
            "microfone": self.device["nome"] if self.device else "",
            "escuta": self.listen_state,
            "pausado": self.paused,
            "ultima_fala": self.last_heard,
            "historico": self.history.recent(),
            "vozes": self.speaker.voices,
            "metricas": list(self.metrics),
            "inicializacao": {"disponivel": FROZEN, "ativo": self.startup_value() is not None},
        }

    def record(self, kind: str, text: str, origin: str, detail: str = "") -> None:
        if kind == "erro":
            log.warning("%s%s", text, f" ({detail})" if detail else "")
        self.emit("history", self.history.add(kind, text, origin, detail))

    def persist(self) -> str | None:
        try:
            write_config(self.config)
            return None
        except OSError as error:
            return f"Não consegui salvar comandos.json: {error}"

    # ---- comandos
    def find_command(self, command_id):
        return next((c for c in self.commands if c.get("id") == command_id), None)

    def commands_state(self) -> list[dict]:
        with self.lock:
            return copy.deepcopy(self.commands)

    def respond(self, text: str) -> None:
        if text and self.config.get("responder_falando", True):
            self.speaker.say(text)

    @staticmethod
    def response_for(command: dict) -> str:
        response = command.get("resposta")
        if response is None:
            speaks = any(a.get("tipo") in SPEAKING_TYPES for a in command.get("acoes", []))
            return "" if speaks else f"Ok, {command['nome']}."
        return response

    def run_command(self, command_id, origin: str = "interface", heard: str = "") -> dict:
        command = self.find_command(command_id)
        if command is None:
            return {"ok": False, "erro": "Comando não encontrado."}
        now = time.monotonic()
        with self.lock:
            if now - self.last_run.get(command_id, -60.0) < 2:
                return {"ok": False, "erro": "Esse comando acabou de ser executado."}
            self.last_run[command_id] = now
        if origin in ("voz", "atalho") and self.config.get("som_confirmacao", True):
            play("confirmado")
        if origin != "interface":
            self.respond(self.response_for(command))
        failures = []
        for action in command.get("acoes", []):
            try:
                self.actions.run(action)
            except Exception as error:
                failures.append(f"{describe(action)}: {error}")
        self.record("comando", command["nome"], origin, f'Ouvi "{heard}"' if heard else "")
        self.emit("command", {"id": command_id, "nome": command["nome"], "origem": origin})
        self.emit("activity", f"{command['nome']} executado {ORIGINS.get(origin, '')}.")
        for failure in failures:
            self.record("erro", failure, "sistema")
            self.emit("activity", f"Falhou: {failure}")
        return {"ok": True} if not failures else {"ok": False, "erro": failures[0]}

    def command_apps(self) -> list[dict]:
        seen, apps = set(), []
        for command in self.commands:
            for action in command.get("acoes", []):
                if action.get("tipo") == "app" and action["app_id"] not in seen:
                    seen.add(action["app_id"])
                    apps.append({"nome": action.get("nome", ""), "app_id": action["app_id"]})
        return apps

    def open_app(self, app_id: str, name: str = "") -> dict:
        if not any(a["app_id"] == app_id for a in self.command_apps()):
            return {"ok": False, "erro": "Aplicativo não está em nenhum comando."}
        launch_app(app_id)
        label = name or app_id
        self.record("app", f"Abrir {label}", "interface")
        self.emit("activity", f"{label} aberto pela interface.")
        return {"ok": True}

    def save_command(self, data: dict) -> dict:
        name = str(data.get("nome", "")).strip()[:40]
        phrases = [str(p).strip() for p in data.get("frases", []) if str(p).strip()][:12]
        hotkey = str(data.get("atalho", "")).strip().lower()
        response = data.get("resposta")
        response = None if response is None else str(response).strip()[:200]
        command_id = data.get("id")
        if not name:
            return {"ok": False, "erro": "Dê um nome ao comando."}
        if not phrases and not hotkey:
            return {"ok": False, "erro": "Adicione pelo menos uma frase de voz ou um atalho."}
        try:
            actions = [validate_action(a) for a in data.get("acoes", [])]
        except ActionError as error:
            return {"ok": False, "erro": str(error)}
        if not actions:
            return {"ok": False, "erro": "Adicione pelo menos uma ação."}
        if hotkey:
            try:
                keyboard.parse_hotkey(hotkey)
            except ValueError:
                return {"ok": False, "erro": f"Atalho inválido: {hotkey}"}
            clash = next((c for c in self.commands if c.get("atalho", "").lower() == hotkey and c["id"] != command_id), None)
            if clash:
                return {"ok": False, "erro": f'O atalho já é usado por "{clash["nome"]}".'}
        with self.lock:
            command = self.find_command(command_id) if command_id else None
            if command is None:
                base, taken = slugify(name), {c["id"] for c in self.commands}
                new_id, n = base, 2
                while new_id in taken:
                    new_id, n = f"{base}-{n}", n + 1
                command = {"id": new_id}
                self.commands.append(command)
            command.update(nome=name, frases=phrases, atalho=hotkey, acoes=actions, resposta=response)
            error = self.persist()
        if error:
            return {"ok": False, "erro": error}
        self.commands_changed()
        self.record("sistema", f'Comando "{name}" salvo', "interface")
        return {"ok": True, "comandos": self.commands_state()}

    def delete_command(self, command_id) -> dict:
        with self.lock:
            command = self.find_command(command_id)
            if command is None:
                return {"ok": False, "erro": "Comando não encontrado."}
            self.commands.remove(command)
            error = self.persist()
        if error:
            return {"ok": False, "erro": error}
        self.commands_changed()
        self.record("sistema", f'Comando "{command["nome"]}" excluído', "interface")
        return {"ok": True, "comandos": self.commands_state()}

    def commands_changed(self) -> None:
        self.register_hotkeys()
        self.emit("commands", self.commands_state())
        if self.tray:
            self.tray.update_menu()

    def installed_apps(self) -> list[dict]:
        if self.installed is None:
            script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                      "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress")
            try:
                result = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True,
                                        timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
                items = json.loads(result.stdout.decode("utf-8-sig", "replace") or "[]")
            except (OSError, ValueError, subprocess.SubprocessError):
                return []
            if isinstance(items, dict):
                items = [items]
            self.installed = sorted(({"nome": i["Name"], "app_id": i["AppID"]} for i in items if i.get("AppID")),
                                    key=lambda a: a["nome"].lower())
        return self.installed

    def pick_path(self, kind: str) -> dict:
        if kind == "pasta":
            result = self.window.create_file_dialog(webview.FileDialog.FOLDER)
        else:
            types = ("Programas (*.exe;*.lnk;*.bat;*.cmd;*.url)", "Todos os arquivos (*.*)")
            result = self.window.create_file_dialog(webview.FileDialog.OPEN, file_types=types)
        if not result:
            return {"ok": False}
        return {"ok": True, "caminho": result[0] if isinstance(result, (list, tuple)) else str(result)}

    # ---- voz (chamado pelo VoiceEngine)
    def whisper_prompt(self) -> str:
        names = []
        for command in self.commands:
            names.extend(command.get("frases", [])[:1] or [command["nome"]])
        names.extend(a["nome"] for a in self.command_apps())
        # Frases em português: "YouTube, Google" soltos puxavam o Whisper para o inglês ("abre o" virou "Apple").
        intro = "JARVIS, abre o YouTube, toca uma música, pesquisa no Google. "
        return (intro + ", ".join(dict.fromkeys(n for n in names if n)) + ".")[:240]

    def resolve_device(self):
        devices = input_devices()
        mic = self.config.get("microfone") or {}
        preferred = (mic.get("nome_preferido") or "").lower()
        if preferred:
            for test in (lambda n: n == preferred, lambda n: preferred in n or n in preferred):
                found = next((d for d in devices if test(d["nome"].lower())), None)
                if found:
                    return found
        found = next((d for d in devices if d["indice"] == mic.get("indice_reserva")), None)
        if found:
            return found
        try:
            default = sd.default.device[0]
        except Exception:
            default = None
        return next((d for d in devices if d["indice"] == default), devices[0] if devices else None)

    def voice_state(self, state: str, message: str = "") -> None:
        self.set_listen_state(state, message)

    def voice_level(self, level: int) -> None:
        if self.visible:
            self.emit("level", level)

    def voice_device(self, device: dict) -> None:
        self.device = device
        self.emit("device", {"nome": device["nome"]})
        self.emit("activity", f"Ouvindo pelo {device['nome']}.")

    def voice_wake(self, source: str) -> None:
        play("escutando")
        self.set_listen_state("comando")

    def voice_nothing(self) -> None:
        play("erro")
        self.emit("activity", "Não ouvi nenhum comando.")
        self.set_listen_state("aguardando")

    def voice_notice(self, message: str) -> None:
        self.record("erro", message, "sistema")
        self.emit("activity", message)

    def app_candidates(self) -> list[dict]:
        seen = {a["app_id"] for a in self.command_apps()}
        return self.command_apps() + [a for a in (self.installed or []) if a["app_id"] not in seen]

    def voice_heard(self, text: str, seconds: float) -> None:
        """Executa o que routing.decide escolheu; o que ninguém entendeu localmente vai para a IA."""
        decision = decide(text, self.commands, self.app_candidates())
        if decision.tipo == "nada":
            self.voice_nothing()
            return
        if decision.tipo == "regra":
            self.run_intent(decision.intent, text, seconds, "regras")
            return
        if decision.tipo in ("app", "comando"):
            label = f"Abrir {decision.app['nome']}" if decision.app else decision.command["nome"]
            self.last_heard = {"texto": text, "comando": label, "pontuacao": round(decision.score, 2),
                               "segundos": round(seconds, 1)}
            self.emit("heard", self.last_heard)
            if decision.app:
                self.open_app_by_voice(decision.app, text)
            else:
                self.run_command(decision.command["id"], "voz", heard=text)
            return
        intent, source = self.understand(text) if self.config.get("ia_ativa", True) else (None, "")
        if intent and intent["acao"] != "nenhuma":
            self.run_intent(intent, text, seconds, source)
            return
        self.last_heard = {"texto": text, "comando": None, "pontuacao": round(decision.score, 2),
                           "segundos": round(seconds, 1), "fonte": source}
        self.emit("heard", self.last_heard)
        self.record("fala", text, "voz", f"Não entendi ({source})" if source else "Nenhum comando reconhecido")
        play("erro")
        self.respond("Desculpe, não entendi." if not source else "Desculpe, isso eu não consigo fazer.")

    # ---- pedidos livres (assistant.py)
    def cloud_usable(self) -> bool:
        return (self.config.get("ia_nuvem", True) and bool(self.config.get("ia_modelo_nuvem"))
                and time.time() >= self.brain.cloud_retry_at)

    def understand(self, text: str) -> tuple[dict | None, str]:
        """Pergunta à IA: nuvem primeiro (se ligada), depois a local. (intenção, de onde veio) ou (None, "")."""
        self.set_listen_state("pensando")
        user = self.config.get("nome_usuario", "")
        if self.cloud_usable():
            model = self.config["ia_modelo_nuvem"]
            try:
                intent = self.brain.ask(model, text, user, timeout=12)
                self.brain.cloud_error = ""
                return intent, f"IA na nuvem · {model}"
            except BrainError as error:
                self.brain.cloud_retry_at = time.time() + CLOUD_RETRY
                if str(error) != self.brain.cloud_error:
                    self.brain.cloud_error = str(error)
                    self.voice_notice(f"IA na nuvem indisponível ({error}); usando a IA local.")
        model = self.config.get("ia_modelo_local", "")
        if not model:
            return None, ""
        try:
            intent = self.brain.ask(model, text, user, timeout=45)
            self.local_error = ""
            return intent, f"IA local · {model}"
        except BrainError as error:
            if str(error) != self.local_error:
                self.local_error = str(error)
                self.voice_notice(f"IA local indisponível: {error}.")
            return None, ""

    def run_intent(self, intent: dict, heard: str, seconds: float, source: str) -> None:
        """Faz o que a regra ou a IA entendeu: YouTube, mídia/volume, pesquisar, abrir site/app ou responder."""
        action = intent["acao"]
        target, say, label = None, "", ""  # target() devolve o endereço a abrir
        step = None  # ou uma ação do actions.py (mídia e volume)
        if action in ("midia", "volume"):
            step = {"tipo": action, "acao": intent["controle"]}
            label = describe(step)  # sem fala: a música já está tocando
        elif action == "youtube":
            query = intent.get("busca", "")
            surprise = intent.get("aleatoria") or not query
            if surprise:
                query = random.choice(RANDOM_MUSIC)
            if intent.get("modo") == "pesquisar":
                label, say = f"YouTube: buscar {query}", f"Procurando {query} no YouTube."
                target = lambda: youtube_results(query)
            else:
                label = f"YouTube: {query}"
                say = f"Tocando uma seleção de {query} no YouTube." if surprise else f"Tocando {query} no YouTube."
                target = lambda: youtube_url(query, mix=surprise)
        elif action == "pesquisar":
            query = intent.get("busca") or heard
            label, say = f"Pesquisar: {query}", f"Pesquisando {query}."
            target = lambda: search_url(query)
        elif action == "site":
            try:
                url = validate_action({"tipo": "site", "url": intent.get("url", "")})["url"]
            except ActionError:
                url = ""
            if url:
                name = intent.get("nome") or describe({"tipo": "site", "url": url})
                label, say, target = f"Site: {name}", f"Abrindo {name}.", lambda: url
        elif action == "abrir_app":
            app, _ = best_app(words_of(intent.get("nome", "")), self.app_candidates())
            if app:
                self.last_heard = {"texto": heard, "comando": f"Abrir {app['nome']}", "pontuacao": None,
                                   "segundos": round(seconds, 1), "fonte": source}
                self.emit("heard", self.last_heard)
                self.open_app_by_voice(app, heard, source)
                return
            say, label = f"Não encontrei o programa {intent.get('nome', '')}.", ""
        elif action == "responder":
            label, say = "Resposta", intent.get("resposta", "")

        self.last_heard = {"texto": heard, "comando": label or None, "pontuacao": None, "segundos": round(seconds, 1),
                           "fonte": source, "resposta": say if action == "responder" else ""}
        self.emit("heard", self.last_heard)
        if not label:  # a IA entendeu algo que não dá para fazer
            self.record("fala", heard, "voz", say or f"Não consegui fazer ({source})")
            play("erro")
            self.respond(say or "Desculpe, isso eu não consigo fazer.")
            return
        if action != "responder" and self.config.get("som_confirmacao", True):
            play("confirmado")
        self.respond(say)
        failure = ""
        try:
            if step:
                self.actions.run(step)
            elif target:
                self.actions.system.open(target())
        except Exception as error:
            failure = f"{label}: {error}"
        detail = f'Ouvi "{heard}" · {source}'
        if action == "responder":
            self.record("comando", say, "voz", detail)
            self.emit("activity", say)
        else:
            self.record("comando", label, "voz", detail)
            self.emit("activity", f"{label} · {source}.")
        self.emit("command", {"id": None, "nome": label, "origem": "voz"})
        if failure:
            self.record("erro", failure, "sistema")
            self.emit("activity", f"Falhou: {failure}")

    def ai_status(self) -> dict:
        try:
            models = self.brain.models()
        except BrainError as error:
            return {"ok": False, "erro": str(error), "local": [], "nuvem": []}
        return {"ok": True, **models, "erro_nuvem": self.brain.cloud_error, "erro_local": self.local_error}

    def open_app_by_voice(self, app: dict, heard: str, source: str = "") -> None:
        if self.config.get("som_confirmacao", True):
            play("confirmado")
        self.respond(f"Abrindo {app['nome']}.")
        launch_app(app["app_id"])
        self.record("app", f"Abrir {app['nome']}", "voz", f'Ouvi "{heard}"' + (f" · {source}" if source else ""))
        self.emit("command", {"id": None, "nome": f"Abrir {app['nome']}", "origem": "voz"})
        self.emit("activity", f"{app['nome']} aberto por voz.")

    def listen_now(self) -> dict:
        if self.paused:
            return {"ok": False, "erro": "A escuta está pausada."}
        if self.listen_state["estado"] != "aguardando":
            return {"ok": False, "erro": "O JARVIS ainda não está pronto para ouvir."}
        self.voice.listen_now()
        return {"ok": True}

    # ---- atalhos
    def register_hotkeys(self) -> None:
        with self.lock:
            for handle in self.hotkey_handles:
                try:
                    keyboard.remove_hotkey(handle)
                except (KeyError, ValueError):
                    pass
            self.hotkey_handles = []
            if not self.hotkeys_enabled:
                return
            for command in self.commands:
                hotkey = command.get("atalho", "").strip()
                if not hotkey:
                    continue
                try:
                    self.hotkey_handles.append(keyboard.add_hotkey(hotkey, self.hotkey_action(command["id"])))
                except (ValueError, ImportError) as error:
                    self.emit("activity", f"Atalho inválido em {command['nome']}: {error}")

    def hotkey_action(self, command_id):
        return lambda: threading.Thread(target=self.run_command, args=(command_id, "atalho"), daemon=True).start()

    def set_hotkeys_enabled(self, enabled: bool) -> dict:
        with self.lock:
            if bool(enabled) != self.hotkeys_enabled:
                self.hotkeys_enabled = bool(enabled)
                self.register_hotkeys()
        return {"ok": True}

    # ---- microfone e escuta
    def set_microphone(self, name: str) -> dict:
        device = next((d for d in input_devices() if d["nome"] == name), None)
        if device is None:
            return {"ok": False, "erro": "Microfone não encontrado."}
        with self.lock:
            self.config["microfone"] = {"nome_preferido": name, "indice_reserva": device["indice"]}
            error = self.persist()
        if error:
            return {"ok": False, "erro": error}
        self.voice.restart.set()
        self.record("sistema", f"Microfone alterado para {name}", "interface")
        return {"ok": True}

    def set_paused(self, paused: bool) -> dict:
        self.paused = bool(paused)
        self.voice.paused = self.paused
        self.emit("paused", self.paused)
        self.emit("activity", "Escuta pausada." if self.paused else "Escuta retomada.")
        if self.tray:
            self.tray.update_menu()
        return {"ok": True, "pausado": self.paused}

    def set_listen_state(self, state: str, message: str = "") -> None:
        new = {"estado": state, "mensagem": message}
        if new == self.listen_state:
            return
        self.listen_state = new
        self.emit("listen", new)
        if state == "erro":
            self.record("erro", message, "sistema")
            self.emit("activity", message)

    def monitor(self) -> None:
        """Mede sempre (o gráfico da Visão geral mostra os últimos minutos), mas só envia com a janela visível."""
        psutil.cpu_percent()  # a primeira leitura é sempre 0
        while not self.stop.wait(METRICS_INTERVAL):
            disk = psutil.disk_usage(ROOT.anchor)
            sample = {
                "t": int(time.time() * 1000),
                "cpu": psutil.cpu_percent(),
                "ram": psutil.virtual_memory().percent,
                "disk": disk.percent,
                "livre_gb": round(disk.free / 2**30),
            }
            self.metrics.append(sample)
            if self.visible:
                self.emit("metrics", sample)

    # ---- configurações
    def settings(self) -> dict:
        return {key: self.config.get(key) for key in SETTINGS}

    def wake_label(self) -> str:
        phrase = self.voice.wake_phrase
        return phrase[:1].upper() + phrase[1:] if phrase else "Hey Jarvis"

    def check_wake(self, values: dict) -> tuple[str | None, str]:
        """Valida a troca de ativação. (frase a usar ou None se nada mudou, erro)."""
        if "ativacao" not in values and "frase_ativacao" not in values:
            return None, ""
        mode = values.get("ativacao", self.config.get("ativacao", "hey_jarvis"))
        text = values.get("frase_ativacao", self.config.get("frase_ativacao", ""))
        if mode not in WAKE_MODES:
            return None, "Valor inválido para ativacao."
        if mode == "hey_jarvis":
            values["frase_ativacao"] = " ".join(phrase_words(text))[:60]
            return "", ""
        try:
            phrase, error = check_phrase(self.voice.vosk_model(), text)
        except Exception as exc:
            return None, f"O reconhecedor em português não carregou: {exc}"
        values["frase_ativacao"] = phrase
        return (None, error) if error else (phrase, "")

    def save_settings(self, values: dict) -> dict:
        values = dict(values)
        wake, error = self.check_wake(values)
        if error:
            return {"ok": False, "erro": error}
        with self.lock:
            for key in SETTINGS:
                if key not in values:
                    continue
                value = values[key]
                if key in BOOL_SETTINGS:
                    self.config[key] = bool(value)
                elif key in CHOICE_SETTINGS:
                    if value not in CHOICE_SETTINGS[key]:
                        return {"ok": False, "erro": f"Valor inválido para {key}."}
                    self.config[key] = value
                else:
                    self.config[key] = str(value).strip()[:60]
            error = self.persist()
        if error:
            return {"ok": False, "erro": error}
        self.speaker.voice = self.config.get("voz_tts", "")
        self.voice.set_sensitivity(self.config.get("sensibilidade_ativacao", "media"))
        if wake is not None and wake != self.voice.wake_phrase:
            try:
                self.voice.set_wake_phrase(wake)
            except Exception as exc:
                return {"ok": False, "erro": f"A frase de ativação não carregou: {exc}"}
            self.record("sistema", f"Ativação agora é “{self.wake_label()}”", "interface")
        return {"ok": True, "config": self.settings()}

    def test_voice(self) -> dict:
        if self.speaker.error:
            return {"ok": False, "erro": f"Voz indisponível: {self.speaker.error}"}
        name = self.config.get("nome_usuario", "").strip()
        self.speaker.say(f"Olá{', ' + name if name else ''}. Eu sou o JARVIS. Estou pronto para ajudar.")
        return {"ok": True}

    @staticmethod
    def startup_command():
        return f'"{sys.executable}" {STARTUP_ARG}' if FROZEN else None

    @staticmethod
    def startup_value():
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                return winreg.QueryValueEx(key, APP_NAME)[0]
        except OSError:
            return None

    @staticmethod
    def write_startup(command) -> None:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if command:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass

    def set_startup(self, enabled: bool) -> dict:
        command = self.startup_command()
        if command is None:
            return {"ok": False, "erro": "Disponível apenas no JARVIS.exe."}
        try:
            self.write_startup(command if enabled else None)
        except OSError as error:
            return {"ok": False, "erro": f"Não consegui alterar a inicialização: {error}"}
        self.record("sistema", "Inicialização com o Windows " + ("ativada" if enabled else "desativada"), "interface")
        return {"ok": True, "ativo": bool(enabled)}

    def sync_startup(self) -> None:
        """Se a inicialização está ligada, aponta para esta release."""
        current, command = self.startup_value(), self.startup_command()
        if current and command and current != command:
            try:
                self.write_startup(command)
            except OSError:
                pass

    # ---- janela, bandeja e instância única
    def show_window(self) -> None:
        self.visible = True
        if self.window:
            self.window.show()
        self.emit("metrics_history", list(self.metrics))  # preenche o gráfico do tempo em que ficou na bandeja

    def hide_window(self) -> dict:
        self.visible = False
        if self.window:
            self.window.hide()
        if self.tray and not self.tray_notified:
            self.tray_notified = True
            try:
                self.tray.notify(f"O JARVIS continua ouvindo. Diga “{self.wake_label()}” ou clique no ícone da bandeja.", APP_NAME)
            except Exception:
                pass
        return {"ok": True}

    def on_closing(self):
        if self.quitting or not self.config.get("minimizar_para_bandeja", True):
            return True
        threading.Thread(target=self.hide_window, daemon=True).start()
        return False

    def on_closed(self) -> None:
        self.stop.set()
        self.voice.stop.set()
        if self.tray:
            self.tray.stop()

    def quit(self) -> None:
        self.quitting = True
        self.stop.set()
        self.voice.stop.set()
        if self.tray:
            self.tray.stop()
        if self.window:
            self.window.destroy()

    def start_tray(self) -> None:
        def command_items():
            return [pystray.MenuItem(c["nome"], self.tray_action(c["id"])) for c in self.commands]

        menu = pystray.Menu(
            pystray.MenuItem("Abrir JARVIS", lambda: self.show_window(), default=True),
            pystray.MenuItem("Ouvir agora", lambda: self.listen_now()),
            pystray.MenuItem("Comandos", pystray.Menu(command_items), visible=lambda item: bool(self.commands)),
            pystray.MenuItem("Pausar escuta", lambda: self.set_paused(not self.paused), checked=lambda item: self.paused),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Sair", lambda: threading.Thread(target=self.quit, daemon=True).start()),
        )
        self.tray = pystray.Icon(APP_NAME, tray_image(), APP_NAME, menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def tray_action(self, command_id):
        return lambda: threading.Thread(target=self.run_command, args=(command_id, "bandeja"), daemon=True).start()

    def serve_instance(self, server) -> None:
        if server is None:
            return
        while not self.stop.is_set():
            try:
                connection, _ = server.accept()
            except OSError:
                return
            with connection:
                try:
                    message = connection.recv(16)
                    connection.sendall(b"jarvis")
                    if message.startswith(b"show"):
                        self.show_window()
                except OSError:
                    pass


class Api:
    """Métodos chamados pela página via window.pywebview.api."""

    def __init__(self, jarvis: Jarvis) -> None:
        self._jarvis = jarvis

    def bootstrap(self): return self._jarvis.bootstrap()
    def run_command(self, command_id): return self._jarvis.run_command(command_id, "interface")
    def open_app(self, app_id, name=""): return self._jarvis.open_app(app_id, name)
    def save_command(self, data): return self._jarvis.save_command(data)
    def delete_command(self, command_id): return self._jarvis.delete_command(command_id)
    def installed_apps(self): return self._jarvis.installed_apps()
    def pick_path(self, kind): return self._jarvis.pick_path(kind)
    def set_hotkeys_enabled(self, enabled): return self._jarvis.set_hotkeys_enabled(enabled)
    def set_microphone(self, name): return self._jarvis.set_microphone(name)
    def set_paused(self, paused): return self._jarvis.set_paused(paused)
    def listen_now(self): return self._jarvis.listen_now()
    def get_history(self): return self._jarvis.history.recent()
    def save_settings(self, values): return self._jarvis.save_settings(values)
    def set_startup(self, enabled): return self._jarvis.set_startup(enabled)
    def test_voice(self): return self._jarvis.test_voice()
    def ai_status(self): return self._jarvis.ai_status()
    def minimize(self): return self._jarvis.hide_window()

    def test_sound(self):
        play("confirmado")
        return {"ok": True}

    def clear_history(self):
        self._jarvis.history.clear()
        return {"ok": True}

    def open_folder(self):
        os.startfile(ROOT)
        return {"ok": True}

    def quit(self):
        threading.Thread(target=self._jarvis.quit, daemon=True).start()
        return {"ok": True}


def fatal(error: BaseException) -> None:
    """Falha antes de a janela abrir: registra e mostra uma caixa de aviso (sem console, ninguém veria)."""
    log.critical("O JARVIS não conseguiu abrir", exc_info=error)
    message = f"O JARVIS não conseguiu abrir.\n\n{error}\n\nDetalhes em {DATA_DIR / LOG_NAME}"
    ctypes.windll.user32.MessageBoxW(None, message, APP_NAME, 0x10)  # 0x10 = ícone de erro


def main() -> None:
    setup_logging()
    try:
        run_app()
    except Exception as error:
        fatal(error)
        os._exit(1)


def run_app() -> None:
    from_startup = STARTUP_ARG in sys.argv
    server, already_running = claim_instance(show_existing=not from_startup)
    if already_running:
        return
    jarvis = Jarvis()
    start_hidden = from_startup and jarvis.config.get("iniciar_minimizado", True)
    jarvis.visible = not start_hidden
    window = webview.create_window(APP_NAME, HTML.as_uri(), js_api=Api(jarvis), fullscreen=True,
                                   hidden=start_hidden, background_color="#29272C")
    jarvis.window = window
    window.events.closing += jarvis.on_closing
    window.events.closed += jarvis.on_closed
    threading.Thread(target=jarvis.start, args=(server,), daemon=True).start()
    webview.start(gui="edgechromium")
    jarvis.stop.set()
    os._exit(0)


if __name__ == "__main__":
    main()
