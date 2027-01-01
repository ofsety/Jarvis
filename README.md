# Jarvis

A voice and text assistant that lives on your Windows desktop. Say "Jarvis", ask in your own words, and it
answers aloud and does things on the computer: opens programs, finds files, reads and sends Telegram messages,
plays music, runs commands, hands work to Claude Code.

It runs on free tiers of cloud models, switches to the next model by itself when one hits a limit, and asks you
before anything that cannot be undone.

| Pixel | Classic |
|---|---|
| ![Home page in the Pixel style](docs/img/pixel.webp) | ![Home page in the Classic style](docs/img/classic.webp) |

**Languages.** The whole program works in Russian and Spanish: interface, answers, voice, wake word, spoken
commands. In English, Jarvis answers and speaks (say "Hey Jarvis"), but the interface stays in Russian. The switch is on the Home page.

## What it can do

**Voice**
- Wake word "Jarvis", recognized on your computer. Nothing is sent anywhere until it hears the word.
- Greetings when you call him, by the time of day, tone and style; add your own or turn them off in the settings.
- `Win+Alt` from any program: speak without opening the window. A small figure appears over the desktop and shows what
  Jarvis hears and does. `Win+Alt+Ctrl` opens the window as well.
- Interrupt it by simply talking, also with speakers: its own voice is removed from the microphone signal.
- After an answer you have a few seconds to go on without repeating the wake word.
- Dozens of voices to choose from, and an offline voice as a reserve.

**Conversation and memory**
- Remembers your preferences, contacts, projects and unfinished tasks. Everything it remembers can be seen, edited
  and deleted on the Memory page.
- Long conversations are summarized instead of being cut off. If a model fails halfway through a task, the next one
  continues from the same step.
- You set the length of answers, the tone and your own rules, by voice too: "answer shorter".

**Actions on the computer**

| Area | Examples |
|---|---|
| Programs and windows | open, close, switch, minimize |
| Files | find by description ("the PDF from last week"), read, create, move, delete |
| Web | search, read pages, control its own Chrome window |
| Telegram | what's new, read, reply, send text and voice messages |
| Music | Spotify web player, media keys, volume |
| Screen | screenshots and recording (ShareX), "help me with this": reads the open window, frames the button to press, or does it for you |
| Phone | send files and links over Wi-Fi (LocalSend), browse an Android phone (Sweech) |
| Everyday | reminders, timers, weather, clipboard, brightness, dark mode, sleep and shutdown |
| PowerToys | text from the screen, color picker, keep awake, image resize, mp3/mp4 conversion |
| Development | VS Code, git, code search, tests, Git Bash, Claude Code sessions |

**Safety**
- Deleting, overwriting, sending, `git push` and similar actions wait for your confirmation. It shows exactly what will
  be done; in a voice conversation you answer yes or no. No answer means no.
- The recipient of a message is never guessed.
- API keys are kept in one file outside the project and are hidden in the interface and in the logs.
- Paid models are blocked in the configuration.

**Look.** Two styles, each with its own figure and opening animation, ten base colors, any accent color, eleven font sets. You can add your own style as a folder:
[docs/STYLE_PACKS.md](docs/STYLE_PACKS.md).

## Requirements

- Windows 10 or 11, 64-bit
- Python 3.12 or 3.13
- About 2 GB of free disk space (most of it is Qt with its built-in browser)
- A microphone, if you want to talk
- An internet connection and at least one free API key (see below)

## Installation

### 1. Python and Git

Skip what you already have. In PowerShell:

```powershell
winget install Python.Python.3.13
winget install Git.Git
```

Open a new PowerShell window afterwards. Git also brings Git Bash, which Jarvis uses to run commands.

### 2. The program

```powershell
git clone https://github.com/ofsety/Jarvis.git jarvis
cd jarvis
python -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\python -m pip install -r requirements.txt
```

This installs every Python dependency. To leave parts out, choose the groups yourself, for example without the
developer tools:

```powershell
.venv\Scripts\python -m pip install -e ".[voice,wake,desktop]"
```

| Group | What it adds |
|---|---|
| *(always)* | PySide6 with WebEngine: the window |
| `voice` | microphone, offline voice, voice messages |
| `wake` | wake word, detection of the end of speech, echo cancellation |
| `desktop` | windows, volume, system monitor, Telegram, LocalSend |
| `dev` | pytest, ruff, mypy |

### 3. Start

```powershell
.venv\Scripts\python run.py
```

To get an icon on the desktop and in the Start menu, which starts Jarvis without a console:

```powershell
.venv\Scripts\python run.py --install-shortcut
```

The first time, Jarvis opens a guide that connects the services step by step: it gives you the link to each site, opens
the keys file in Notepad, shows the line where the key goes, and checks the key as soon as you save the file. You need
one free key (Groq) to begin. The voice, the spare models and Telegram can wait; the guide stays in Settings,
"Подключения" (Spanish: "Conexiones").

Then choose the language and the voice on the Home page and turn on the wake word there. The first time, Jarvis
downloads the speech models (about 45 MB for each language).

Closing the window leaves Jarvis in the tray. To quit, right-click the tray icon.

### 4. API keys by hand

Nobody else's keys are in this repository: everyone uses their own. The keys live only in this file, and you
can edit it yourself: `C:\Users\<you>\.config\jarvis\secrets.env`, one key per line.

```
GROQ_API_KEY_1="gsk_..."
NVIDIA_API_KEY_1="nvapi-..."
CARTESIA_API_KEY_1="sk_car_..."
OPENROUTER_API_KEY_1="sk-or-..."
```

| Service | Used for | Where to get a key |
|---|---|---|
| Groq | fast answers and speech recognition (recommended) | [console.groq.com](https://console.groq.com) |
| NVIDIA | larger models | [build.nvidia.com](https://build.nvidia.com) |
| Cartesia | natural voice | [play.cartesia.ai](https://play.cartesia.ai) |
| OpenRouter | reserve, only `:free` models | [openrouter.ai](https://openrouter.ai) |

Voices from the [fish.audio](https://fish.audio) library work too (free model): add `FISH_API_KEY_1`, and the ids of the
voices to `~/.config/jarvis/jarvis.toml`; then pick one in the list of voices on Home.

```toml
[tts.fish]
voices = ["<id from the address of the voice>"]
```

Without a Cartesia key Jarvis speaks with the voices installed in Windows. For speech recognition you need a Groq or a
Cartesia key. A saved file is used at once, without a restart.

## Optional programs

Each one adds the abilities named in the table. Jarvis works without them and tells you if something is missing.

| Program | Adds | Install |
|---|---|---|
| Google Chrome | web pages, Spotify, ChatGPT | `winget install Google.Chrome` |
| ShareX | screenshots, screen recording | `winget install ShareX.ShareX` |
| PowerToys | text from the screen, color picker, keep awake | `winget install Microsoft.PowerToys` |
| LocalSend | files to and from a phone | `winget install LocalSend.LocalSend`, and the app on the phone |
| Sweech | files of an Android phone | the app on the phone, from Google Play |
| ripgrep | faster code search | `winget install BurntSushi.ripgrep.MSVC` |
| Ollama | a local model when the cloud is unavailable | `winget install Ollama.Ollama`, or the guide in Jarvis, which also picks a model for your hardware |
| VS Code, Claude Code, Telegram Desktop | their own tools | from their websites |

**Telegram.** The guide has a step for it. By hand: create an application at [my.telegram.org](https://my.telegram.org) (API development tools) and add its
two values to `secrets.env`:

```
TELEGRAM_API_ID=1234567
TELEGRAM_API_HASH=0123456789abcdef0123456789abcdef
```

Then log in on the Tools page. The session file stays in `~/.config/jarvis`; treat it like a password.

## Useful commands

```powershell
.venv\Scripts\python run.py --background         # only the tray icon
.venv\Scripts\python run.py --autostart on       # start with Windows (off to disable)
.venv\Scripts\python run.py --once "What time is it?"   # one question in the console
.venv\Scripts\python run.py --test-mic           # check the microphone
.venv\Scripts\python run.py --transcribe a.wav   # check speech recognition without a microphone
```

## Where things are

| Path | Content |
|---|---|
| `~/.config/jarvis/secrets.env` | your API keys |
| `~/.config/jarvis/jarvis.toml` | your settings; also written by the Settings page |
| `~/.config/jarvis/models/` | downloaded speech models |
| `data/` | conversations, memory, logs, your style packs |
| `src/assistant/config/providers.toml` | default models, their order and limits |

## What leaves your computer

- The text of the conversation goes to the model that answers. After the wake word or the key press, your phrase goes to
  Groq or Cartesia for recognition, and the answer goes to Cartesia to be spoken.
- Reading Telegram, the clipboard or the screen means that this content goes to the model too. Jarvis
  looks at the screen only when you ask about it.
- The wake word, the end of a phrase and echo cancellation are processed locally. Conversations and memory are stored
  only in `data/`.

## Known limits

- Free tiers are limited per minute and per day. When a key is used up, Jarvis moves on to the next model, which may be
  slower.
- Spotify and the web chats are controlled through their web pages, so a redesign of a site can break them. You log in
  yourself; Jarvis never types passwords. Their Spanish pages have not been tried yet.
- Jarvis cannot make Telegram calls or record round video messages. It opens the chat and says what to press.
- Transfers with LocalSend and Sweech are covered by tests, but have not been tried with a real phone.
- The first `Win+Alt` after a start takes about six seconds, while the speech models load.

## Development

```powershell
.venv\Scripts\python -m pytest -q          # no network needed
```

Start with [DEVELOPMENT.md](DEVELOPMENT.md) and [ARCHITECTURE.md](ARCHITECTURE.md). The reasons behind the main choices
are in [DECISIONS.md](DECISIONS.md). Detailed notes in Russian: [providers and memory](docs/PROVIDERS_AND_MEMORY.md),
[tools and voice](docs/TOOLS_AND_VOICE.md).

**Adding a language.** The Russian text in the code is the key; translations are in
`src/assistant/locales/<code>.json`. `tests/unit/test_languages.py` shows what is still missing.

## License

[MIT](LICENSE).

## Third-party parts

The fonts in `src/assistant/ui_web/static/fonts` are under the SIL Open Font License, Anime.js and Motion under the
MIT License; the license texts are next to the files. The "Hey Jarvis" model of openWakeWord is downloaded separately and
is licensed for non-commercial use.
