"""Pedidos livres do JARVIS: o que você fala e não é um comando cadastrado.

1. Regras embutidas, na hora e sem IA: tocar no YouTube, pesquisar na internet, abrir sites.
2. O resto vai para a IA pelo Ollama: primeiro um modelo ":cloud" (se ligado), depois um modelo local.
Os dois caminhos devolvem a mesma "intenção": {"acao": ..., "busca"/"url"/"nome"/"resposta": ...}.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from voice import FILLERS, normalize

OLLAMA = "http://127.0.0.1:11434"
ACTIONS = ("youtube", "midia", "pesquisar", "site", "abrir_app", "responder", "nenhuma")
CONTROLS = ("tocar_pausar", "proxima", "anterior", "volume_subir", "volume_descer", "mudo")
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

# Para "toca uma música aleatória": uma busca variada, que vira um Mix do YouTube (segue tocando sozinho).
RANDOM_MUSIC = (
    "mpb clássicos", "rock nacional anos 80", "lofi hip hop para estudar", "samba de raiz", "pagode anos 90",
    "bossa nova clássicos", "indie rock", "jazz para relaxar", "pop internacional sucessos", "sertanejo raiz",
    "rap nacional", "reggae roots", "deep house", "clássicos do rock", "forró pé de serra", "soul anos 70",
    "trilhas sonoras de filmes", "acústico ao vivo", "city pop japonês", "blues clássico",
)
KNOWN_SITES = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com", "gmail": "https://mail.google.com",
    "g1": "https://g1.globo.com", "globo": "https://www.globo.com", "uol": "https://www.uol.com.br",
    "whatsapp": "https://web.whatsapp.com", "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com", "netflix": "https://www.netflix.com", "twitter": "https://x.com",
    "github": "https://github.com", "chatgpt": "https://chatgpt.com", "linkedin": "https://www.linkedin.com",
    "twitch": "https://www.twitch.tv", "wikipedia": "https://pt.wikipedia.org", "amazon": "https://www.amazon.com.br",
    "mercado livre": "https://www.mercadolivre.com.br", "outlook": "https://outlook.live.com",
    "google drive": "https://drive.google.com", "drive": "https://drive.google.com",
    "google maps": "https://maps.google.com", "maps": "https://maps.google.com", "spotify": "https://open.spotify.com",
}

PLAY_VERBS = {"toca", "toque", "tocar", "coloca", "coloque", "colocar", "poe", "ponha", "bota", "bote", "botar",
              "reproduz", "reproduza", "roda", "rode", "solta", "solte"}
PLAY_PHRASES = {"quero ouvir", "quero escutar", "quero ver", "deixa tocando"}
SEARCH_VERBS = {"pesquisa", "pesquise", "pesquisar", "procura", "procure", "procurar", "busca", "busque", "buscar",
                "esquisa"}  # "esquisa": o Whisper às vezes come o "p"
OPEN_VERBS = {"abre", "abra", "abrir", "entra", "entre", "entrar", "acessa", "acesse", "acessar"}
LEADING = {"um", "uma", "o", "a", "os", "as", "aquela", "aquele", "aquelas", "aqueles", "essa", "esse", "alguma",
           "algum", "algo", "musica", "musicas", "som", "sons", "clipe", "clipes", "video", "videos", "cancao", "do",
           "da", "de", "dos", "das", "no", "na", "pra", "para", "mim", "me", "ai", "ae"}
RANDOM_WORDS = {"aleatoria", "aleatorio", "aleatorias", "aleatorios", "qualquer", "coisa", "legal", "boa", "bom",
                "leatoria", "leatorio", "leatorias", "leatorios"}  # "leatória": como o Whisper costuma ouvir
MEDIA_WORDS = {"proxima", "anterior", "pausa", "pausar", "volume", "mais", "alto", "baixo", "faixa"}
TRAILING = {"pra mim", "para mim", "por favor", "ai", "ae", "agora", "aqui"}
SEARCH_PLACES = {"no google", "na internet", "na web", "no navegador", "sobre", "por", "pelo google"}

# Controle do que já está tocando: "toca a próxima", "pula essa", "pausa", "aumenta o som", "mais baixo".
CONTROL_WORDS = (
    ("midia", "proxima", {"proxima", "proximo", "pula", "pule", "pular", "avanca", "avance", "passa", "passe", "seguinte"}),
    ("midia", "anterior", {"anterior", "volta", "volte", "voltar"}),
    ("midia", "tocar_pausar", {"pausa", "pause", "pausar", "pare", "parar", "continua", "continue", "continuar",
                               "despausa", "retoma", "retome"}),
    ("volume", "subir", {"aumenta", "aumente", "aumentar", "sobe", "suba", "subir", "alto", "altinho"}),
    ("volume", "descer", {"abaixa", "abaixe", "abaixar", "diminui", "diminua", "diminuir", "desce", "baixa", "baixo",
                          "baixinho"}),
    ("volume", "mudo", {"muta", "mute", "mutar", "silencia", "silencie", "mudo"}),
)
CONTROL_FILLER = LEADING | PLAY_VERBS | {"essa", "esse", "isso", "faixa", "mais", "pouco", "pouquinho", "volume",
                                         "audio", "por", "favor", "agora", "deixa", "deixe"}
# Conferência das respostas da IA (modelos pequenos erram): mídia só se a frase fala de som/música...
CONTROL_HINTS = {w for _, _, vocab in CONTROL_WORDS for w in vocab} | {
    "musica", "musicas", "som", "volume", "audio", "video", "faixa", "tocando", "spotify", "youtube"}
# ...e fato recente vira pesquisa em vez de resposta inventada (data e hora a IA sabe).
RECENT_WORDS = {"ontem", "hoje", "ultimo", "ultima", "recente", "recentes", "placar", "cotacao", "noticia", "noticias"}
DATE_WORDS = {"dia", "data", "hora", "horas", "semana", "mes", "ano"}


# --------------------------------------------------------------------------- regras

def _tokens(text: str) -> tuple[list[str], list[str]]:
    """Palavras como foram ditas (para buscar) e normalizadas (para comparar)."""
    words = re.findall(r"[^\W_]+(?:[.-][^\W_]+)*", text)
    return words, [normalize(w) for w in words]


def _strip_phrases(words: list[str], norm: list[str], phrases: set[str], where: str) -> tuple[list, list]:
    changed = True
    while changed and norm:
        changed = False
        for phrase in phrases:
            size = len(phrase.split())
            part = norm[:size] if where == "start" else norm[-size:]
            if " ".join(part) == phrase and len(norm) >= size:
                words, norm = (words[size:], norm[size:]) if where == "start" else (words[:-size], norm[:-size])
                changed = True
                break
    return words, norm


def _without_youtube(words: list[str], norm: list[str]) -> tuple[list, list, bool]:
    """Tira "no YouTube" / "do You Tube" da frase e diz se estava lá."""
    out_w, out_n, found = [], [], False
    i = 0
    while i < len(norm):
        size = 2 if norm[i:i + 2] == ["you", "tube"] else 1 if norm[i] == "youtube" else 0
        if size:
            found = True
            if out_n and out_n[-1] in {"no", "do", "pelo", "pela", "na", "em", "o"}:
                out_w.pop()
                out_n.pop()
            i += size
            continue
        out_w.append(words[i])
        out_n.append(norm[i])
        i += 1
    return out_w, out_n, found


def site_url(name: str) -> str:
    """Endereço para "abre o site X": conhecido, com ponto (uol.com.br) ou o 1º resultado da busca."""
    key = " ".join(normalize(name).split())
    if key in KNOWN_SITES:
        return KNOWN_SITES[key]
    compact = key.replace(" ", "")
    if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+(/\S*)?", compact):
        return "https://" + compact
    return "https://duckduckgo.com/?q=" + urllib.parse.quote("!ducky " + name.strip())


def control_intent(norm: list[str]) -> dict | None:
    """Frase curta só com palavras de controle ("toca a próxima", "aumenta o som") -> mídia ou volume."""
    found = set()
    for index, word in enumerate(norm):
        if word == "para" and index == 0:  # "para a música"; no meio da frase é "para mim"
            found.add(("midia", "tocar_pausar"))
            continue
        match = next(((kind, key) for kind, key, vocab in CONTROL_WORDS if word in vocab), None)
        if match:
            found.add(match)
        elif word not in CONTROL_FILLER:
            return None
    if len(found) != 1:
        return None
    kind, key = found.pop()
    return {"acao": kind, "controle": key, "forte": False}


def rule_intent(text: str) -> dict | None:
    """Entende na hora os pedidos mais comuns. None = deixa para os comandos ou para a IA.

    "forte" diz que a frase pede isso com todas as letras (citou o YouTube, mandou pesquisar...) e vale
    mais que um comando parecido; sem isso, um comando cadastrado parecido ganha.
    """
    words, norm = _tokens(text)
    words, norm = _strip_phrases(words, norm, {"por favor", *FILLERS}, "start")
    if not norm:
        return None
    control = control_intent(norm)
    if control:
        return control
    kind, start = None, 0
    if " ".join(norm[:2]) in PLAY_PHRASES:
        kind, start = "tocar", 2
    elif norm[0] in PLAY_VERBS:
        kind, start = "tocar", 1
    elif norm[0] in SEARCH_VERBS:
        kind, start = "pesquisar", 1
    elif norm[0] in OPEN_VERBS:
        kind, start = "abrir", 1
    rest_w, rest_n = _strip_phrases(words[start:], norm[start:], TRAILING, "end")

    if kind == "abrir":
        rest_w, rest_n = _strip_phrases(rest_w, rest_n, {"o", "a", "os", "as"}, "start")
        if rest_n[:1] in (["site"], ["pagina"]):
            rest_w, rest_n = _strip_phrases(rest_w[1:], rest_n[1:], {"do", "da", "de", "dos", "das", "o", "a"}, "start")
            name = " ".join(rest_w)
            return {"acao": "site", "url": site_url(name), "nome": name, "forte": True} if name else None
        name = " ".join(rest_n)
        if name in KNOWN_SITES:
            return {"acao": "site", "url": KNOWN_SITES[name], "nome": " ".join(rest_w), "forte": False}
        return None

    rest_w, rest_n, youtube = _without_youtube(rest_w, rest_n)
    if kind == "pesquisar":
        rest_w, rest_n = _strip_phrases(rest_w, rest_n, SEARCH_PLACES, "start")
        rest_w, rest_n = _strip_phrases(rest_w, rest_n, SEARCH_PLACES, "end")
        query = " ".join(rest_w)
        if not query:
            return None
        if youtube:
            return {"acao": "youtube", "busca": query, "modo": "pesquisar", "forte": True}
        return {"acao": "pesquisar", "busca": query, "forte": True}

    if kind is None and not youtube:
        return None
    rest_w, rest_n = _strip_phrases(rest_w, rest_n, LEADING, "start")
    random_pick = not rest_n or all(n in RANDOM_WORDS | LEADING for n in rest_n)
    if not youtube and rest_n and all(n in MEDIA_WORDS | LEADING for n in rest_n):
        return None  # "toca a próxima": é para os comandos de mídia
    if random_pick:
        explicit = any(n in RANDOM_WORDS for n in rest_n)
        if not (youtube or explicit):
            return None  # "toca uma música": é o comando de tocar/pausar
        return {"acao": "youtube", "busca": "", "aleatoria": True, "forte": True}
    return {"acao": "youtube", "busca": " ".join(rest_w), "forte": youtube}


# --------------------------------------------------------------------------- YouTube e busca

def youtube_results(query: str) -> str:
    return "https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": query})


def youtube_first_video(query: str, timeout: float = 6) -> str | None:
    """Id do primeiro vídeo da busca (lê a página de resultados; sem chave de API)."""
    url = "https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": query, "sp": "EgIQAQ=="})
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "pt-BR,pt;q=0.9"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        page = response.read().decode("utf-8", "replace")
    match = re.search(r'"videoId":"([\w-]{11})"', page)
    return match.group(1) if match else None


def youtube_url(query: str, mix: bool = False, finder=youtube_first_video) -> str:
    """Link que já começa tocando; com `mix`, abre o Mix do YouTube a partir do vídeo (música sem parar)."""
    try:
        video = finder(query)
    except Exception:
        video = None
    if not video:
        return youtube_results(query)
    return f"https://www.youtube.com/watch?v={video}" + (f"&list=RD{video}" if mix else "")


def search_url(query: str) -> str:
    return "https://www.google.com/search?" + urllib.parse.urlencode({"q": query})


# --------------------------------------------------------------------------- IA (Ollama)

WEEKDAYS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")
MONTHS = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
          "novembro", "dezembro")
SCHEMA = {"type": "object", "properties": {
    "acao": {"type": "string", "enum": list(ACTIONS)},
    "controle": {"type": "string", "enum": list(CONTROLS)},
    "busca": {"type": "string"}, "url": {"type": "string"}, "nome": {"type": "string"},
    "resposta": {"type": "string"}}, "required": ["acao"]}


def system_prompt(now: datetime, user: str = "") -> str:
    when = f"{WEEKDAYS[now.weekday()]}, {now.day} de {MONTHS[now.month - 1]} de {now.year}, {now:%H:%M}"
    who = f" O usuário se chama {user}." if user else ""
    # O começo é fixo (o Ollama reaproveita o que já processou); data, hora e nome vão no fim.
    return f"""Você é o JARVIS, assistente de voz em português do Brasil num PC com Windows.
Transforme o pedido em UMA ação, em JSON. Ações:
- responder: perguntas de conhecimento geral (capitais, história, ciência, quem fez algo, o que é algo), contas, data e hora, conversa ou piada. Responda você mesmo em "resposta": até 2 frases curtas, para ser falada, sem markdown.
- pesquisar: só o que muda com o tempo e você não sabe (notícias, clima, cotações, preços, resultados de jogos) ou quando mandam pesquisar. "busca" = o termo.
- youtube: tocar uma música, artista, gênero, podcast ou vídeo novo no YouTube. "busca" = o que procurar; vazia se for aleatório.
- midia: controlar o que já está tocando ou o volume. "controle" = tocar_pausar, proxima, anterior, volume_subir, volume_descer ou mudo.
- site: abrir um site. "url" = endereço completo com https://.
- abrir_app: abrir um programa instalado no computador. "nome" = nome do programa.
- nenhuma: o PC não consegue fazer (acender luzes, aparelhos da casa, ligar ou mandar mensagem para alguém) ou a frase não faz sentido.
Exemplos:
"qual é a capital do Japão" -> {{"acao": "responder", "resposta": "A capital do Japão é Tóquio."}}
"quanto é 7 vezes 8" -> {{"acao": "responder", "resposta": "7 vezes 8 é 56."}}
"como está o tempo amanhã" -> {{"acao": "pesquisar", "busca": "previsão do tempo amanhã"}}
"bota um rock aí" -> {{"acao": "youtube", "busca": "rock"}}
"deixa mais baixinho" -> {{"acao": "midia", "controle": "volume_descer"}}
"abre o site da Netflix" -> {{"acao": "site", "url": "https://www.netflix.com"}}
"liga a luz da sala" -> {{"acao": "nenhuma"}}
Agora: {when}.{who}
Responda só com o JSON."""


def parse_intent(content: str) -> dict:
    """JSON da IA -> intenção limpa. Aceita texto em volta do JSON (alguns modelos da nuvem fazem isso)."""
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        match = re.search(r"\{.*\}", content or "", re.S)
        try:
            data = json.loads(match.group()) if match else {}
        except ValueError:
            data = {}
    if not isinstance(data, dict):
        data = {}
    action = data.get("acao") if data.get("acao") in ACTIONS else "nenhuma"
    intent = {"acao": action}
    for key, limit in (("busca", 120), ("url", 300), ("nome", 80), ("resposta", 400)):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            intent[key] = value.strip()[:limit]
    if action == "responder" and "resposta" not in intent:
        intent["acao"] = "nenhuma"
    if action == "midia":  # internamente: {"acao": "midia"|"volume", "controle": tecla do actions.py}
        control = data.get("controle")
        if control not in CONTROLS:
            return {"acao": "nenhuma"}
        if control.startswith("volume_") or control == "mudo":
            return {"acao": "volume", "controle": control.removeprefix("volume_")}
        return {"acao": "midia", "controle": control}
    return intent


def sanity_check(intent: dict, text: str) -> dict:
    """Segura os erros típicos de modelo pequeno: "liga a luz" virar "mudo", inventar o placar de ontem."""
    words = set(_tokens(text)[1])
    if intent["acao"] in ("midia", "volume") and not words & CONTROL_HINTS:
        return {"acao": "nenhuma"}
    if intent["acao"] == "responder" and words & RECENT_WORDS and not words & DATE_WORDS:
        return {"acao": "pesquisar", "busca": text.strip()[:120]}
    return intent


def is_cloud(model: str) -> bool:
    return model.endswith(":cloud") or model.endswith("-cloud")


class BrainError(Exception):
    """Falha da IA com uma mensagem curta para o histórico ("o Ollama não está aberto")."""


class Brain:
    def __init__(self, host: str = OLLAMA) -> None:
        self.host = host
        self.cloud_retry_at = 0.0  # depois de uma falha da nuvem, espera um pouco antes de tentar de novo
        self.cloud_error = ""

    def _request(self, path: str, payload: dict | None, timeout: float) -> dict:
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(self.host + path, data, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")
            try:
                message = json.loads(body).get("error", body)
            except ValueError:
                message = body
            model = (payload or {}).get("model", "")
            if error.code == 402:
                raise BrainError("sem créditos na conta do Ollama") from None
            if error.code == 401:
                raise BrainError("faça login no Ollama (ollama signin)") from None
            if error.code == 404:
                raise BrainError(f"o modelo {model} não está instalado") from None
            raise BrainError(f"erro {error.code}: {str(message)[:120]}") from None
        except (TimeoutError, OSError) as error:  # URLError é OSError
            reason = getattr(error, "reason", error)
            if isinstance(reason, TimeoutError) or "timed out" in str(reason):
                raise BrainError("a IA demorou demais") from None
            raise BrainError("o Ollama não está aberto") from None

    def models(self) -> dict:
        """{"local": [...], "nuvem": [...]} com o que está no Ollama (sem os modelos de embedding)."""
        names = sorted(m.get("name", "") for m in self._request("/api/tags", None, 4).get("models", []))
        usable = [n for n in names if n and "embed" not in n]
        return {"local": [n for n in usable if not is_cloud(n)], "nuvem": [n for n in usable if is_cloud(n)]}

    def ask(self, model: str, text: str, user: str = "", now: datetime | None = None, timeout: float = 30) -> dict:
        payload = {"model": model, "stream": False, "format": SCHEMA, "keep_alive": "10m",
                   "options": {"temperature": 0.2, "num_ctx": 2048},
                   "messages": [{"role": "system", "content": system_prompt(now or datetime.now(), user)},
                                {"role": "user", "content": text}]}
        content = self._request("/api/chat", payload, timeout).get("message", {}).get("content", "")
        return sanity_check(parse_intent(content), text)
