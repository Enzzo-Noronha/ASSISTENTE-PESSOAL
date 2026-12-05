"""Roteiro de tela do JARVIS: abre a janela de verdade, simula frases ouvidas e confere o que acontece.

Uso (com o Ollama aberto):
    .\\.voice-env\\Scripts\\python.exe tests\\ui_harness.py [--saida PASTA] [--config comandos.json]

- Abre a interface numa janela 1366x768 (sem tirar o foco do que você está usando) por uns 2 minutos e
  salva capturas das telas na pasta de saída (padrão: %TEMP%\\jarvis-ui-harness). Não clique nessa janela
  enquanto roda: o roteiro avisa se alguém usou a janela, porque isso estraga as verificações seguintes.
- Nada de verdade acontece: apps, sites, teclas de mídia/volume, bloqueio e a fala são simulados.
- A IA é de verdade: usa o Ollama deste PC (IA local) e, se a nuvem estiver ligada, manda as frases de teste
  para a nuvem do Ollama (o nome do usuário não vai). Sem créditos na nuvem, confere que cai para a local.
- Não atrapalha um JARVIS aberto: usa outra porta, outro comandos.json e outro histórico.
- Sem --config começa com os comandos padrão; com --config, usa uma cópia do arquivo dado.

Não é um teste do unittest (não roda no `discover`): precisa de tela, Ollama e alguns minutos.
"""
import argparse
import builtins
import ctypes
import functools
import os
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

print = functools.partial(builtins.print, flush=True)

PROJECT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
parser.add_argument("--saida", type=Path, default=Path(tempfile.gettempdir()) / "jarvis-ui-harness",
                    help="pasta das capturas, do comandos.json e do histórico de teste")
parser.add_argument("--config", type=Path, help="comandos.json para copiar (padrão: comandos padrão)")
ARGS = parser.parse_args()
OUT = ARGS.saida.resolve()
sys.path.insert(0, str(PROJECT))
os.chdir(PROJECT)

import jarvis_web as jw  # noqa: E402
import speech  # noqa: E402
import webview  # noqa: E402
from PIL import Image  # noqa: E402

OUT.mkdir(parents=True, exist_ok=True)
jw.CONFIG = OUT / "comandos.json"
if ARGS.config:
    jw.CONFIG.write_bytes(ARGS.config.read_bytes())
elif jw.CONFIG.exists():
    jw.CONFIG.unlink()  # começa dos padrões
jw.INSTANCE_PORT = 47699  # não conflitar com um JARVIS aberto de verdade
jw.DATA_DIR = OUT / "data"
jw.HISTORY_FILE = jw.DATA_DIR / "historico.json"
if jw.HISTORY_FILE.exists():
    jw.HISTORY_FILE.unlink()

# Nada de som, fala, apps, mídia, volume ou bloqueio de verdade durante o teste.
SOUNDS, LAUNCHED, SPEECH_LOG, STATES, ASKED = [], [], [], [], []
jw.play = SOUNDS.append
jw.launch_app = LAUNCHED.append


def fake_speak(self, text):
    """No lugar de tocar: só registra o que seria falado (nada sai na caixa de som)."""
    SPEECH_LOG.append(text)
    time.sleep(0.2)


speech.NeuralVoice.speak = fake_speak


class FakeSystem:
    def __init__(self):
        self.calls = []

    def launch_app(self, app_id): self.calls.append(("app", app_id))
    def open(self, target): self.calls.append(("open", target))
    def send_key(self, key): self.calls.append(("key", key))
    def lock(self): self.calls.append(("lock",))


# --- captura da janela (PrintWindow), sem depender de nada além do Windows e do Pillow
user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
VP = ctypes.c_void_p
user32.GetWindowDC.restype = VP
user32.GetWindowDC.argtypes = [VP]
user32.ReleaseDC.argtypes = [VP, VP]
user32.PrintWindow.argtypes = [VP, VP, ctypes.c_uint]
user32.GetWindowRect.argtypes = [VP, ctypes.POINTER(wintypes.RECT)]
user32.IsWindowVisible.argtypes = [VP]
gdi32.CreateCompatibleDC.restype = VP
gdi32.CreateCompatibleDC.argtypes = [VP]
gdi32.CreateCompatibleBitmap.restype = VP
gdi32.CreateCompatibleBitmap.argtypes = [VP, ctypes.c_int, ctypes.c_int]
gdi32.SelectObject.argtypes = [VP, VP]
gdi32.GetDIBits.argtypes = [VP, VP, ctypes.c_uint, ctypes.c_uint, VP, VP, ctypes.c_uint]
gdi32.DeleteObject.argtypes = [VP]
gdi32.DeleteDC.argtypes = [VP]


class BIH(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def find_hwnd(visible_only=True):
    pid, found = os.getpid(), []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, 256)
            if title.value == "JARVIS" and (not visible_only or user32.IsWindowVisible(hwnd)):
                found.append(hwnd)
        return True

    user32.EnumWindows(callback, 0)
    return found[0] if found else None


def capture(name):
    hwnd = find_hwnd()
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    hdc = user32.GetWindowDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mem, bmp)
    user32.PrintWindow(hwnd, mem, 2)
    header = BIH(ctypes.sizeof(BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buffer = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mem, bmp, 0, h, buffer, ctypes.byref(header), 0)
    Image.frombuffer("RGBA", (w, h), buffer, "raw", "BGRA", 0, 1).convert("RGB").save(OUT / f"{name}.png")
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(hwnd, hdc)
    print(f"capturado: {OUT / name}.png")


FAILED = []


def check(label, ok):
    if not ok:
        FAILED.append(label)
    print(("OK   " if ok else "FALHA") + " " + label)


def wait_for(condition, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.2)
    return condition()


def say_and_wait(jarvis, fake, text):
    """Simula uma frase ouvida (como o VoiceEngine faz) e espera o JARVIS falar a resposta."""
    before_speech, before_calls = len(SPEECH_LOG), len(fake.calls)
    started = time.time()
    jarvis.voice_heard(text, 0.9)
    wait_for(lambda: len(SPEECH_LOG) > before_speech, 8)
    took = time.time() - started
    spoken = SPEECH_LOG[before_speech:]
    calls = fake.calls[before_calls:]
    print(f"   “{text}” -> {jarvis.last_heard} | falou {spoken} | ações {calls} | {took:.1f}s")
    return spoken, calls, took


def cloud_notices(jarvis):
    return [i for i in jarvis.history.recent() if i["tipo"] == "erro" and "nuvem" in i["texto"]]


def script(jarvis, window):
    js = window.evaluate_js
    fake = FakeSystem()
    jarvis.actions.system = fake
    jarvis.config["nome_usuario"] = ""  # o teste não manda o nome de ninguém para a nuvem

    original_state = jarvis.set_listen_state

    def track_state(state, message=""):
        STATES.append(state)
        original_state(state, message)

    jarvis.set_listen_state = track_state
    original_ask = jarvis.brain.ask

    def track_ask(model, text, *args, **kwargs):
        ASKED.append(model)
        return original_ask(model, text, *args, **kwargs)

    jarvis.brain.ask = track_ask

    started = time.time()
    ready = wait_for(lambda: jarvis.ready and jarvis.listen_state["estado"] == "aguardando", 60)
    check(f"página conectada e aguardando em {time.time() - started:.1f}s", ready)
    check(f"interface carregou {jw.VERSION}", js("state.versao") == jw.VERSION)
    jarvis.tray_notified = True
    local_model, cloud_model = jarvis.config["ia_modelo_local"], jarvis.config["ia_modelo_nuvem"]
    use_cloud = jarvis.config["ia_nuvem"]
    print(f"   IA: local {local_model}, nuvem {cloud_model if use_cloud else 'desligada'}")
    check("IA ligada", jarvis.config["ia_ativa"])

    # --- Configurações: painel da IA com os modelos do Ollama
    js("show('config')")
    check("painel da IA conectou ao Ollama (o Ollama está aberto?)", wait_for(lambda: js("state.ia && state.ia.ok") is True, 8))
    local = js("[...document.querySelectorAll('#s-ia-local option')].map(o => o.value)") or []
    cloud = js("[...document.querySelectorAll('#s-ia-nuvem option')].map(o => o.value)") or []
    check(f"modelo local escolhido no seletor: {local}", local_model in local
          and js("document.querySelector('#s-ia-local').value") == local_model)
    check(f"seletores sem modelos de embedding: {cloud}", not any("embed" in m for m in local + cloud))
    print("   status:", js("document.querySelector('#ia-status').textContent"))
    time.sleep(0.5)
    capture("1-config-ia")

    # --- regras embutidas (sem IA)
    js("show('overview')")
    spoken, calls, _ = say_and_wait(jarvis, fake, "coloca uma música aleatória no youtube pra mim")
    urls = [c[1] for c in calls if c[0] == "open"]
    check("aleatória: abre um Mix do YouTube", urls and "youtube.com/watch?v=" in urls[0] and "&list=RD" in urls[0])
    check("aleatória: avisa o que vai tocar", spoken and spoken[0].startswith("Tocando uma seleção de"))
    check("aleatória: entendida pelas regras, sem IA", jarvis.last_heard["fonte"] == "regras" and not ASKED)
    last = jarvis.history.recent()[-1]
    check(f"histórico: {last['texto']} / {last['detalhe']}", last["tipo"] == "comando"
          and last["texto"].startswith("YouTube: ") and "regras" in last["detalhe"])
    time.sleep(0.6)
    capture("2-overview-youtube")

    spoken, calls, _ = say_and_wait(jarvis, fake, "toca Coldplay no YouTube")
    urls = [c[1] for c in calls if c[0] == "open"]
    check("Coldplay: abre o vídeo direto (sem Mix)", urls and "watch?v=" in urls[0] and "&list=" not in urls[0])
    check("Coldplay: fala “Tocando Coldplay no YouTube.”", spoken[:1] == ["Tocando Coldplay no YouTube."])

    spoken, calls, _ = say_and_wait(jarvis, fake, "pesquisa como fazer bolo de cenoura")
    check("pesquisa no Google", [c[1] for c in calls] == ["https://www.google.com/search?q=como+fazer+bolo+de+cenoura"])

    spoken, calls, _ = say_and_wait(jarvis, fake, "abre o site do G1")
    check("abre o site do G1", [c[1] for c in calls] == ["https://g1.globo.com"] and spoken[:1] == ["Abrindo G1."])

    # --- comandos cadastrados continuam valendo
    spoken, calls, _ = say_and_wait(jarvis, fake, "Que horas são?")
    check("“que horas são” continua sendo o comando", spoken and spoken[0].startswith(("São", "É")) and not calls)
    jarvis.voice_heard("toca a próxima", 0.9)
    print(f"   “toca a próxima” -> {jarvis.last_heard} | ações {fake.calls[-1:]}")
    check("“toca a próxima” pula a faixa", fake.calls[-1:] == [("key", "next track")])
    jarvis.voice_heard("aumenta o som", 0.9)
    check("“aumenta o som” sobe o volume", fake.calls[-5:] == [("key", "volume up")] * 5)
    check("nada disso chamou a IA", not ASKED)

    # --- IA: nuvem primeiro (se ligada); sem créditos ou sem internet, cai para a local
    STATES.clear()
    spoken, calls, took = say_and_wait(jarvis, fake, "qual é a capital da Austrália")
    cloud_ok = use_cloud and ASKED == [cloud_model]
    if cloud_ok:
        print("   a nuvem respondeu")
        check("veio da IA na nuvem", jarvis.last_heard["fonte"] == f"IA na nuvem · {cloud_model}")
        check("nenhum aviso da nuvem no histórico", not cloud_notices(jarvis))
    elif use_cloud:
        print("   a nuvem falhou; conferindo a troca para a local")
        check(f"tentou a nuvem e depois a local: {ASKED}", ASKED == [cloud_model, local_model])
        check("veio da IA local", jarvis.last_heard["fonte"] == f"IA local · {local_model}")
        check(f"aviso da nuvem no histórico: {[n['texto'] for n in cloud_notices(jarvis)]}", len(cloud_notices(jarvis)) == 1)
    else:
        check(f"só a IA local: {ASKED}", ASKED == [local_model])
    check("mostrou “pensando” enquanto a IA respondia", "pensando" in STATES)
    check("respondeu falando (Canberra)", any("Canberra" in s for s in spoken))
    check(f"resposta em {took:.1f}s (a 1ª da IA local inclui carregar o modelo)", took < 45)
    time.sleep(0.6)
    heard_card = js("document.querySelector('#overview-heard').textContent")
    print("   cartão:", heard_card)
    check("cartão sem “null”", "null" not in heard_card)
    check("cartão da Visão geral mostra a fonte",
          js("document.querySelector('#overview-heard .src').textContent") == jarvis.last_heard["fonte"])
    capture("3-overview-resposta")

    ASKED.clear()
    check("IA continua ligada (ninguém mexeu nas Configurações)", jarvis.config["ia_ativa"])
    spoken, calls, _ = say_and_wait(jarvis, fake, "bota um som aí")
    expected = [cloud_model] if cloud_ok else [local_model]
    check(f"segunda pergunta vai direto para {expected[0]} (sem insistir numa nuvem que falhou): {ASKED}", ASKED == expected)
    check("“bota um som aí” toca algo no YouTube", any("youtube.com" in c[1] for c in calls if c[0] == "open"))

    before = len(fake.calls)
    jarvis.voice_heard("dá uma pausa na música", 0.9)
    print(f"   “dá uma pausa na música” -> {jarvis.last_heard} | ações {fake.calls[before:]}")
    check("IA entende “dá uma pausa na música” como tocar/pausar", fake.calls[before:] == [("key", "play/pause media")])

    spoken, calls, _ = say_and_wait(jarvis, fake, "liga a luz da sala")
    check(f"pedido impossível não executa nada: {jarvis.last_heard}", not calls and not jarvis.last_heard["comando"])
    check("e diz que não consegue", spoken and "não" in spoken[-1].lower())
    if use_cloud and not cloud_ok:
        check("só um aviso da nuvem no histórico", len(cloud_notices(jarvis)) == 1)

    # --- desligar a IA pela interface
    js("show('config')")
    time.sleep(0.8)
    note = js("document.querySelector('#ia-note').textContent")
    print("   nota:", note)
    if use_cloud and not cloud_ok:
        check("nota da nuvem com o erro aparece", "Nuvem:" in note)
    capture("4-config-ia-nota")
    js("document.querySelector('[data-setting=\"ia_ativa\"]').click()")
    check("toggle desliga a IA", wait_for(lambda: jarvis.config["ia_ativa"] is False, 3))
    check("seletores ficam desativados", wait_for(lambda: js("document.querySelector('#s-ia-local').disabled") is True, 3))
    ASKED.clear()
    spoken, calls, _ = say_and_wait(jarvis, fake, "qual é a capital da França")
    check("sem IA: não pergunta para ninguém e diz que não entendeu", not ASKED and spoken[-1:] == ["Desculpe, não entendi."])
    spoken, calls, _ = say_and_wait(jarvis, fake, "toca Djavan no YouTube")
    check("sem IA: as regras continuam", any("youtube.com" in c[1] for c in calls if c[0] == "open"))
    js("document.querySelector('[data-setting=\"ia_ativa\"]').click()")
    check("toggle liga a IA de novo", wait_for(lambda: jarvis.config["ia_ativa"] is True, 3))

    other = next((m for m in local if m != local_model), None)
    if other:
        set_local = "const s = document.querySelector('#s-ia-local'); s.value = %r; s.dispatchEvent(new Event('change'))"
        js(set_local % other)
        check(f"trocar o modelo local ({other}) salva", wait_for(lambda: jarvis.config["ia_modelo_local"] == other, 3))
        js(set_local % local_model)
        wait_for(lambda: jarvis.config["ia_modelo_local"] == local_model, 3)
    else:
        print("   só um modelo local no Ollama: troca de modelo não testada")

    js("show('voz')")
    time.sleep(0.6)
    examples = js("document.querySelector('#examples').textContent")
    check("tela Voz mostra exemplos de pedidos livres", "toca Djavan no YouTube" in examples and "Responde com a IA" in examples)
    capture("5-voz")

    touched = [i["texto"] for i in jarvis.history.recent() if i["origem"] == "interface"]
    check(f"ninguém usou a janela durante o teste: {touched}", not touched)
    print(f"RESULTADO: {len(FAILED)} falha(s)" + (f": {FAILED}" if FAILED else ""))
    print(f"capturas em {OUT}")
    jarvis.quit()


def main():
    server, other = jw.claim_instance(show_existing=False)
    if other:
        print("FALHA: outro roteiro de tela já está aberto")
        return
    jarvis = jw.Jarvis()
    # Janela comum e sem foco: o que você estiver digitando não cai nos botões do JARVIS de teste.
    window = webview.create_window("JARVIS", jw.HTML.as_uri(), js_api=jw.Api(jarvis), width=1366, height=768,
                                   focus=False, background_color="#29272C")
    jarvis.window = window
    window.events.closing += jarvis.on_closing
    window.events.closed += jarvis.on_closed
    threading.Thread(target=jarvis.start, args=(server,), daemon=True).start()
    threading.Thread(target=script, args=(jarvis, window), daemon=True).start()
    webview.start(gui="edgechromium")
    print("encerrado")
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
