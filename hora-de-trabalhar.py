"""JARVIS: assistente local por voz, atalho e interface do Windows."""

from __future__ import annotations

import json
import logging
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import winsound
from pathlib import Path

import keyboard
import pystray
import sounddevice as sd
from PIL import Image, ImageDraw
from vosk import KaldiRecognizer, Model, SetLogLevel

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", ROOT))
MODEL_PATH = RESOURCE_ROOT / "vosk-model-small-pt-0.3"
CONFIG_PATH = ROOT / "comandos.json"
logging.basicConfig(filename=ROOT / "jarvis.log", level=logging.INFO, format="%(asctime)s %(message)s")
UI_EVENTS: queue.Queue[tuple[str, str]] = queue.Queue()


def report(message: str) -> None:
    print(message)
    logging.info(message)
    UI_EVENTS.put(("log", message))


def load_config() -> dict:
    with CONFIG_PATH.open(encoding="utf-8") as file:
        return json.load(file)


def find_microphone(config: dict) -> tuple[int, dict]:
    preferred_name = config["microfone"]["nome_preferido"].lower()
    devices = sd.query_devices()
    for index, device in enumerate(devices):
        if device["max_input_channels"] and preferred_name in device["name"].lower():
            return index, device
    fallback = config["microfone"]["indice_reserva"]
    if fallback < len(devices) and devices[fallback]["max_input_channels"]:
        return fallback, devices[fallback]
    raise RuntimeError("Nao foi possivel encontrar o microfone configurado.")


def beep(success: bool = True) -> None:
    winsound.MessageBeep(winsound.MB_OK if success else winsound.MB_ICONHAND)


def create_window(microphone_name: str, run_work_mode, stop_event: threading.Event, tray_icon: pystray.Icon) -> tk.Tk:
    root = tk.Tk()
    root.title("JARVIS")
    root.state("zoomed")
    root.minsize(1000, 650)
    root.configure(bg="#29272C")

    sidebar = tk.Frame(root, bg="#222024", width=235)
    sidebar.pack(side="left", fill="y")
    sidebar.pack_propagate(False)
    content = tk.Frame(root, bg="#29272C")
    content.pack(side="right", fill="both", expand=True)

    tk.Label(sidebar, text="◉  JARVIS", font=("Segoe UI", 20, "bold"), fg="#FBD920", bg="#222024").pack(anchor="w", padx=26, pady=(34, 30))
    for text, active in (("▦  Visão geral", True), ("◉  Voz", False), ("ϟ  Comandos", False), ("◷  Histórico", False), ("⚙  Configurações", False)):
        tk.Label(sidebar, text=text, font=("Segoe UI", 11, "bold" if active else "normal"), fg="#29272C" if active else "#B5AFBA", bg="#FBD920" if active else "#222024", padx=17, pady=11, anchor="w").pack(fill="x", padx=15, pady=3)
    side_status = tk.Frame(sidebar, bg="#302D34")
    side_status.pack(side="bottom", fill="x", padx=16, pady=22)
    tk.Label(side_status, text="STATUS DE VOZ", font=("Segoe UI", 9, "bold"), fg="#AAA5AF", bg="#302D34").pack(anchor="w", padx=14, pady=(13, 2))
    tk.Label(side_status, text="●  Ouvindo comandos", font=("Segoe UI", 10, "bold"), fg="#FBD920", bg="#302D34").pack(anchor="w", padx=14, pady=(0, 13))

    header = tk.Frame(content, bg="#29272C")
    header.pack(fill="x", padx=38, pady=(30, 18))
    tk.Label(header, text="TERÇA-FEIRA, 4 DE DEZEMBRO\n11:28", justify="left", font=("Segoe UI", 10, "bold"), fg="#AAA5AF", bg="#29272C").pack(side="left")
    tk.Button(header, text="Minimizar para bandeja", command=root.withdraw, font=("Segoe UI", 10, "bold"), bg="#3A363E", fg="#F7F4F8", activebackground="#4A454E", relief="flat", padx=14, pady=9).pack(side="right")

    tk.Label(content, text="Bom dia, João.", font=("Segoe UI", 28, "bold"), fg="#FFFFFF", bg="#29272C").pack(anchor="w", padx=38)
    tk.Label(content, text="Seu ambiente de trabalho está preparado.", font=("Segoe UI", 12), fg="#B5AFBA", bg="#29272C").pack(anchor="w", padx=38, pady=(5, 20))

    body = tk.Frame(content, bg="#29272C")
    body.pack(fill="both", expand=True, padx=38, pady=(0, 30))
    body.grid_columnconfigure(0, weight=3)
    body.grid_columnconfigure(1, weight=2)
    body.grid_rowconfigure(1, weight=1)

    voice = tk.Frame(body, bg="#302D34", highlightbackground="#47424B", highlightthickness=1)
    voice.grid(row=0, column=0, sticky="nsew", padx=(0, 9), pady=(0, 9))
    tk.Label(voice, text="COMANDO DE VOZ", font=("Segoe UI", 9, "bold"), fg="#FBD920", bg="#302D34").pack(anchor="w", padx=23, pady=(23, 7))
    tk.Label(voice, text="Estou ouvindo.", font=("Segoe UI", 23, "bold"), fg="#FFFFFF", bg="#302D34").pack(anchor="w", padx=23)
    tk.Label(voice, text='Diga “Hora de trabalhar” quando estiver pronto.\nMicrofone: ' + microphone_name, font=("Segoe UI", 10), fg="#B5AFBA", bg="#302D34", justify="left").pack(anchor="w", padx=23, pady=(7, 17))
    tk.Button(voice, text="▶  Ativar modo trabalho", command=lambda: run_work_mode("interface"), font=("Segoe UI", 11, "bold"), bg="#FBD920", fg="#29272C", activebackground="#FFE565", relief="flat", padx=16, pady=10).pack(anchor="w", padx=23, pady=(0, 22))

    quick = tk.Frame(body, bg="#302D34", highlightbackground="#47424B", highlightthickness=1)
    quick.grid(row=0, column=1, sticky="nsew", padx=(9, 0), pady=(0, 9))
    tk.Label(quick, text="COMANDOS RÁPIDOS", font=("Segoe UI", 9, "bold"), fg="#AAA5AF", bg="#302D34").pack(anchor="w", padx=20, pady=(20, 10))
    for label, source in (("Modo trabalho", "interface"), ("Abrir Codex", "codex"), ("Foco musical", "spotify")):
        tk.Button(quick, text=label + "                                      ›", command=lambda name=source: run_work_mode(name), anchor="w", font=("Segoe UI", 10, "bold"), bg="#39353D", fg="#F7F4F8", activebackground="#984AF6", relief="flat", padx=13, pady=11).pack(fill="x", padx=20, pady=4)

    activity_panel = tk.Frame(body, bg="#302D34", highlightbackground="#47424B", highlightthickness=1)
    activity_panel.grid(row=1, column=0, sticky="nsew", padx=(0, 9), pady=(9, 0))
    tk.Label(activity_panel, text="ATIVIDADE RECENTE", font=("Segoe UI", 9, "bold"), fg="#AAA5AF", bg="#302D34").pack(anchor="w", padx=20, pady=(18, 8))
    activity = tk.Text(activity_panel, height=9, bg="#302D34", fg="#E8E3EA", insertbackground="#E8E3EA", relief="flat", font=("Consolas", 10), padx=20, pady=8)
    activity.pack(fill="both", expand=True)
    activity.configure(state="disabled")

    metrics = tk.Frame(body, bg="#302D34", highlightbackground="#47424B", highlightthickness=1)
    metrics.grid(row=1, column=1, sticky="nsew", padx=(9, 0), pady=(9, 0))
    tk.Label(metrics, text="COMPUTADOR", font=("Segoe UI", 9, "bold"), fg="#AAA5AF", bg="#302D34").pack(anchor="w", padx=20, pady=(18, 14))
    metric_row = tk.Frame(metrics, bg="#302D34")
    metric_row.pack(fill="x", padx=15)
    for name, value, color in (("CPU", "45%", "#FBD920"), ("RAM", "62%", "#984AF6"), ("DISCO", "28%", "#FBD920")):
        card = tk.Frame(metric_row, bg="#39353D")
        card.pack(side="left", expand=True, fill="both", padx=4)
        tk.Label(card, text=value, font=("Segoe UI", 17, "bold"), fg=color, bg="#39353D").pack(pady=(16, 2))
        tk.Label(card, text=name, font=("Segoe UI", 9, "bold"), fg="#B5AFBA", bg="#39353D").pack(pady=(0, 15))

    def append_log(message: str) -> None:
        activity.configure(state="normal")
        activity.insert("end", f"{message}\n")
        activity.see("end")
        activity.configure(state="disabled")

    def close_application() -> None:
        stop_event.set()
        tray_icon.stop()
        root.destroy()

    def handle_events() -> None:
        while True:
            try:
                event, value = UI_EVENTS.get_nowait()
            except queue.Empty:
                break
            if event == "log":
                append_log(value)
            elif event == "show":
                root.deiconify()
                root.lift()
                root.focus_force()
            elif event == "quit":
                close_application()
                return
        if not stop_event.is_set():
            root.after(150, handle_events)

    root.protocol("WM_DELETE_WINDOW", root.withdraw)
    root.after(150, handle_events)
    return root


def main() -> None:
    if not MODEL_PATH.is_dir():
        raise FileNotFoundError(f"Modelo de portugues ausente: {MODEL_PATH}")

    config = load_config()
    work = config["comandos"]["trabalho"]
    phrases = [phrase.lower() for phrase in work["frases"]]
    stop_event = threading.Event()
    activation_lock = threading.Lock()
    last_activation = 0.0

    def run_work_mode(source: str) -> None:
        nonlocal last_activation
        with activation_lock:
            now = time.monotonic()
            if now - last_activation < 1:
                return
            last_activation = now
        report(f"Modo trabalho ativado por {source}.")
        beep()
        for app in work["apps"]:
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app['app_id']}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            report(f"  Aberto: {app['nome']}")

    def show_window(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        UI_EVENTS.put(("show", ""))

    def quit_app(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        stop_event.set()
        UI_EVENTS.put(("quit", ""))
        icon.stop()

    def make_tray_icon() -> pystray.Icon:
        image = Image.new("RGB", (64, 64), "#111827")
        draw = ImageDraw.Draw(image)
        draw.ellipse((8, 8, 56, 56), fill="#22c55e")
        draw.rectangle((29, 18, 35, 42), fill="white")
        draw.ellipse((25, 38, 39, 52), outline="white", width=3)
        return pystray.Icon("JARVIS", image, "JARVIS — ouvindo", menu=pystray.Menu(
            pystray.MenuItem("Mostrar JARVIS", show_window),
            pystray.MenuItem("Ativar modo trabalho", lambda icon, item: run_work_mode("bandeja")),
            pystray.MenuItem("Encerrar JARVIS", quit_app),
        ))

    def register_hotkey() -> None:
        try:
            keyboard.add_hotkey(config["atalho_trabalho"], lambda: run_work_mode("atalho"))
            report(f"Atalho pronto: {config['atalho_trabalho'].upper()}")
        except Exception as error:
            report(f"Aviso: atalho global indisponivel ({error}).")

    SetLogLevel(-1)
    grammar = {"[unk]"}
    for phrase in phrases:
        grammar.add(phrase)
        grammar.update(phrase.split())
    recognizer = KaldiRecognizer(Model(str(MODEL_PATH)), 16_000, json.dumps(sorted(grammar)))
    microphone_id, microphone = find_microphone(config)
    audio: queue.Queue[bytes] = queue.Queue()

    def receive(indata, frames, time_info, status) -> None:
        if status:
            report(f"Aviso do microfone: {status}")
        audio.put(bytes(indata))

    def listen() -> None:
        last_heard = ""
        last_wake_word = 0.0
        with sd.RawInputStream(samplerate=16_000, blocksize=8_000, dtype="int16", channels=1, device=microphone_id, callback=receive):
            while not stop_event.is_set():
                try:
                    chunk = audio.get(timeout=0.5)
                except queue.Empty:
                    continue
                is_final = recognizer.AcceptWaveform(chunk)
                result = recognizer.Result() if is_final else recognizer.PartialResult()
                text = json.loads(result).get("text" if is_final else "partial", "").lower()
                if is_final:
                    last_heard = ""
                if text and (is_final or text != last_heard):
                    report(f"Ouvi: {text}")
                    last_heard = text
                now = time.monotonic()
                words = text.split()
                if "hora" in words or "jarvis" in words:
                    last_wake_word = now
                if any(phrase in text for phrase in phrases) or ("trabalhar" in words and now - last_wake_word <= 5):
                    run_work_mode("voz")
                    last_wake_word = 0.0
        keyboard.unhook_all_hotkeys()

    tray_icon = make_tray_icon()
    threading.Thread(target=register_hotkey, daemon=True).start()
    threading.Thread(target=tray_icon.run, daemon=True).start()
    threading.Thread(target=listen, daemon=True).start()
    report(f'Microfone em uso: {microphone["name"]}')
    report('Fale "Hora de trabalhar" ou "Jarvis trabalhar".')
    window = create_window(microphone["name"], run_work_mode, stop_event, tray_icon)
    window.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        beep(False)
        report(f"Erro: {error}")
