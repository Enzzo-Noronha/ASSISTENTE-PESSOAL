# JARVIS: assistente pessoal por voz para Windows

O JARVIS é um assistente de voz em português que roda **100% no computador**, sem nuvem. Você diz **"Hey Jarvis"**, ouve um bipe e fala o comando: "hora de trabalhar", "que horas são", "abre o Spotify", "aumenta o volume"…

A interface é uma central de comando em tela cheia, feita em HTML com [pywebview](https://pywebview.flowrl.com/).

## O que ele faz

- **Palavra de ativação** "Hey Jarvis", com [openWakeWord](https://github.com/dscripka/openWakeWord) rodando em `onnxruntime`.
- **Frase de ativação própria** (Configurações > Frase de ativação): qualquer frase de 2 a 4 palavras em português, como "ei computador". Quem reconhece a frase é o [Vosk](https://alphacephei.com/vosk/), com uma gramática que só aceita a frase escolhida. Com ela ligada, só a frase própria chama o JARVIS.
- **Transcrição local** do comando com [faster-whisper](https://github.com/SYSTRAN/faster-whisper), com o Silero VAD detectando quando você parou de falar.
- **Comandos configuráveis**: frases, atalho de teclado e uma lista de ações:
  - abrir app, site, pasta ou programa;
  - mídia (tocar, pausar, próxima) e volume;
  - bloquear a tela;
  - dizer as horas ou falar um texto.
- **"Abre o …"** abre qualquer app instalado pelo nome.
- **Respostas faladas** com a voz neural **Faber**, do [Piper](https://github.com/OHF-Voice/piper1-gpl). Ela roda no próprio PC e gera cada frase em cerca de 0,1 s. As vozes do Windows (System.Speech) continuam como alternativa nas Configurações.
- **Visão geral** com o círculo de voz que reage ao microfone, blocos de comandos rápidos, atividade recente e CPU, RAM e disco dos últimos 5 minutos.
- **Histórico, editor de comandos e configurações**, ícone na bandeja e opção de iniciar com o Windows.

## Rodar a partir do código

Requisitos: Windows 11, Python 3.12 e um microfone.

```powershell
py -3.12 -m venv .voice-env
.\.voice-env\Scripts\pip install -r requirements.txt
.\.voice-env\Scripts\python jarvis_web.py
```

Na primeira execução, confirme em **Configurações > Privacidade e segurança > Microfone** que os aplicativos da área de trabalho podem usar o microfone.

### Modelos

Os modelos não estão no repositório porque são grandes. Coloque-os nestas pastas:

| Pasta | Arquivos | Origem |
|---|---|---|
| `models/openwakeword/` | `melspectrogram.onnx`, `embedding_model.onnx`, `hey_jarvis_v0.1.onnx` | [openWakeWord v0.5.1](https://github.com/dscripka/openWakeWord/releases/tag/v0.5.1) (licença CC BY-NC-SA 4.0) |
| `models/whisper-base/` | `config.json`, `model.bin`, `tokenizer.json`, `vocabulary.txt` | [Systran/faster-whisper-base](https://huggingface.co/Systran/faster-whisper-base) |
| `models/piper/` | `pt_BR-faber-medium.onnx`, `pt_BR-faber-medium.onnx.json` | [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices/tree/main/pt/pt_BR/faber/medium) (dataset CC0) |
| `models/vosk-model-small-pt-0.3/` | a pasta inteira, descompactada | [Vosk](https://alphacephei.com/vosk/models) (`vosk-model-small-pt-0.3.zip`) |

Sem a pasta `whisper-base`, o faster-whisper baixa o modelo na primeira vez que for usado. O modelo do Vosk só é carregado quando uma frase própria está ligada. A primeira versão (`hora-de-trabalhar.py`) procura esse mesmo modelo na raiz do projeto.

## Gerar o JARVIS.exe

```powershell
.\.voice-env\Scripts\pyinstaller.exe --noconfirm --clean --windowed --name JARVIS --collect-all webview --collect-all faster_whisper --collect-all vosk --collect-data piper_tts --collect-binaries piper_tts --collect-binaries ctranslate2 --collect-binaries onnxruntime --collect-binaries av --hidden-import pystray._win32 --add-data "models;models" --add-data "web;web" --distpath .\release-vN --workpath .\build-vN .\jarvis_web.py
```

Depois, copie o `comandos.json` para o lado do `JARVIS.exe`. A interface edita esse arquivo, então ele guarda os seus comandos.

## Estrutura

| Arquivo | Papel |
|---|---|
| `jarvis_web.py` | aplicativo: janela, API da página, bandeja, configuração e histórico |
| `voice.py` | ativação ("Hey Jarvis" ou frase própria), gravação, Whisper e reconhecimento dos comandos |
| `actions.py` | tipos de ação (app, site, pasta, mídia, volume…) |
| `speech.py` | voz neural (Piper) ou do Windows, ajustes de pronúncia e sons de confirmação |
| `web/index.html` | interface |
| `comandos.json` | comandos e configurações |
| `tests/` | testes: `.\.voice-env\Scripts\python -m unittest discover -s tests` |
| `hora-de-trabalhar.py` | primeira versão, só com Vosk e Tkinter (mantida como histórico) |

## Licenças de terceiros

O piper-tts (voz neural) e o espeak-ng que ele traz são GPL-3.0. A voz Faber foi treinada com dados CC0. Os modelos do openWakeWord são CC BY-NC-SA 4.0, e o Vosk e o faster-whisper usam licenças Apache 2.0 e MIT.
