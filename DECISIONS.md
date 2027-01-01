# Architecture Decision Records

## D1. Environment tooling: pip + venv
Owner prefers classic workflow; uv/poetry rejected as extra tooling
for a single-user local project. Migration to uv later is trivial.
## D2. Dependency source of truth: pyproject.toml
requirements.txt kept only as a compatibility export (-e .[dev]).
## D3. Config loading: stdlib only
tomllib + dataclass + tiny .env parser behind load_settings().
Zero runtime dependencies; swap to pydantic-settings later without
touching callers if the schema grows (Blocks 2-3).
## D4. Logging: stdlib logging + custom JSON formatter
Wrapped in setup_logging(); structlog rejected for now, revisit when
request-id tracing appears. SecretRedactingFilter masks sk-...,
KEY=value and Bearer ... patterns in every handler (spec s22).
## D5. Python floor: >=3.12
Machine runs 3.13.2; tomllib needs 3.11+ anyway.
## D6. No empty placeholder packages
agent/, llm/, tools/ etc. are created by their own blocks (spec 38)
instead of dead scaffolding now; allowed by spec section 5.
## D7. Providers: NVIDIA, Groq, Cartesia, OpenRouter(:free), Ollama (2026-12)
Owner decision. All cloud LLMs speak the OpenAI-compatible protocol, so one
adapter (llm/openai_compat.py) serves NVIDIA, Groq and OpenRouter; stdlib
urllib only, no vendor SDKs. Paid endpoints are blocked by policy.
## D8. Secrets outside the project
~/.config/jarvis/secrets.env via Path.home(); PROVIDER_API_KEY_N, any N.
Read-only for the app; values reachable only via ApiKey.reveal(); every
loaded value is registered with the log redaction filter.
## D9. Key pool per provider, failover per model
Key-specific/temporary errors rotate keys inside one provider; request
errors (404 model, 400) go straight to the router. Several keys of one
account are not treated as independent quota.
## D10. Memory = SQLite, four layers, originals never deleted
Compaction writes a structured summary next to the full history.
Long-term memory only via explicit memory_remember (no auto-save of every
message). Unicode ulower()/LIKE registered on connections (SQLite folds
ASCII only).
## D11. Handoff = rebuilt prompt + checkpoint block, not hidden reasoning
Each model gets a prompt rebuilt for its own budget; the state block lists
done/remaining steps and actions that must not be repeated. The journal,
not the model, enforces no-repeat.
## D12. GUI: PySide6 (owner decision); old Tkinter GUI removed
Work runs in QThreadPool; EventBus -> Qt signal; permission dialog marshalled
to the GUI thread while the worker waits. Recording stays in a child
process (PortAudio segfaults on this machine), playback via winsound.
## D13. Wake word in a child process, local only
openWakeWord + Silero VAD run next to PyAudio in the recorder child process
(PortAudio crashes in-process here). Nothing is sent anywhere before the
wake word; the captured phrase then goes to the STT chain like push-to-talk.
## D14. Risk per call, decided by the app
Tools classify each call (permission_for/risk_note/blocked_reason). A short
deny-list is refused without asking; anything changing state asks; without
a confirmation UI nothing above LOW runs. Tool args are passed as a dict so
argument names never collide with the registry's own parameters.
## D15. Only relevant tool groups are sent to the model
40+ tool specs cost ~4-5k tokens per request (Groq free tier: 8000 TPM).
Core tools are always sent; desktop groups by topic of the last turns.
## D16. Chrome via DevTools in a dedicated profile; Claude Code via its CLI
No keystroke automation anywhere. Chrome refuses remote debugging of the
main profile, and a separate profile keeps the user's tabs/cookies out of
reach. Claude Code is driven with `claude -p --resume/--continue`
(plan by default, acceptEdits on request, never bypassPermissions).
## D17. Telegram via Telethon, never guessing the recipient
Own account (MTProto) with a GUI login; ambiguous or unknown recipients are
refused with candidates so the assistant asks. Fallback tg:// + clipboard:
the user presses Enter.
## D18. «Джарвис» via offline Vosk, not a trained wake-word model
Training openWakeWord needs thousands of synthetic clips and GPU hours.
Vosk small-ru (45 MB) recognises the word itself: fed only while the VAD
hears speech, matched on partial results with inflections. 25/25 hits and
0/36 false alarms on synthetic voices; grammar mode was rejected (19 false
alarms). openWakeWord stays for "Hey Jarvis" (Vosk misses English).
## D19. Ask only for irreversible actions; voice yes/no in voice turns
`[permissions] confirm = "high"`: MEDIUM runs without a question, HIGH asks.
Overwriting a non-empty file is HIGH per call; a move that refuses an
existing destination is LOW. In a voice turn the tool's own question is
spoken and «да»/«нет» decides; no clear answer = not done.
## D21. Reply style is config, rendered into the system prompt
`[style]` (length for chat and voice, tone, ты/вы, custom rules) is part of
the system prompt, so every model in the chain gets it. A voice turn adds a
note via Session.channel. The `reply_style` tool lets the user change it in
conversation; it is LOW risk (only Jarvis' own settings) and saved to
jarvis.toml.
## D20. Background mode: tray, modifier-only hotkeys, one instance
Win+Alt / Win+Alt+Ctrl through a WH_KEYBOARD_LL hook (observe only, mask key
0xE8 so Start does not open), because RegisterHotKey needs a non-modifier.
Closing hides to the tray; a second launch signals the first via
QLocalServer. Shortcuts start pythonw (no console).
2026-12-23: two starts 3.5 s apart gave two assistants talking at once. The pipe
opens only when the window is ready, and Windows allows two servers under one
name. So a named mutex decides who runs, from the first moment to the end of the
exit; a launch in between waits for the pipe or for the mutex.
## D22. Barge-in: playback in the mic process + WebRTC AEC3 + own delay tracking
Echo cancellation needs the exact far-end signal and its timing, so while
hands-free is on, answers are played by the listener child in lockstep with
the microphone (output stream open only while talking: no sleep blocking).
AEC3 from `livekit` (Apache-2.0, maintained; the other Windows wheels were
small unknown packages). AEC3 bridges only ~400 ms of delay (measured), so
a GCC-PHAT tracker shifts the reference when needed (two agreeing
measurements; fresh AEC3 after a shift). Barge-in by speech is enabled only
once the echo path is known (delay measured, or the mic barely hears the
speaker, as with driver-side AEC on Intel Smart Sound microphones).

## D23. Listener child: one sender thread + a watchdog
A multiprocessing Connection must not be written from several threads (on
Windows a second writer gets ValueError and the command is lost). All
commands go through a queue and one sender thread; the reader thread only
reads. After sleep/resume a PortAudio input stream can block forever (seen
on this laptop: child at 0% CPU, mic taken for every process), so the
parent restarts a child that sent nothing for 6 s (level heartbeat is
0.25 s) or did not get ready in 60 s; at most 3 restarts in 2 minutes.

## D24. Spoken text: the LLM writes for the ear, pymorphy3 is the safety net
Cartesia reads symbols literally («11°» → «одиннадцать градус»). The prompt
asks for live first-person phrases, declined names and units in words;
every spoken text then passes normalize_for_speech, which spells numbers
with units in the case the preceding preposition needs and agrees the unit
(pymorphy3, MIT, offline dictionaries). Only numbers next to units are
spelled: years, times and bare numbers stay for the synthesizer. Spoken
tool confirmations are written as speech, recipients declined via to_whom.

## D25. Voice messages are recorded by Jarvis, not by clicking Telegram Desktop
Telegram Desktop is custom-drawn Qt: no accessibility tree, and a "hold the
mic button" automation would depend on window coordinates. Jarvis already
owns the microphone (listener child), so it records the voice message there
(long capture: 3 s pause, 3 min max), encodes OGG/Opus with soundfile and
sends it through Telethon as a real voice note (duration + waveform); the
transcript goes into the HIGH-risk confirmation. Video messages and calls
are not automated: the chat is opened and the user is told what to press.
A refused (tool, arguments) is blocked in the agent until the user asks
again in words, because models retry refused sends.

## D26. Web apps are driven in Jarvis Chrome over CDP, not through their APIs
Spotify's Web API now needs a Premium owner and an approved app; ChatGPT
has no free API for the user's own account. Both are driven as pages in
the separate Jarvis Chrome profile over the DevTools protocol (webdrive.py):
real mouse events (Input.dispatchMouseEvent) and Input.insertText, so the
sites see normal input. Logins are always done by the user in that window;
password fields are refused. Selectors carry fallbacks and are checked
live; the chain «ChatGPT → copy → folder → Claude Code» ends in an
interactive `claude` started in Git Bash with the prompt from a temp file
(no keystrokes into terminal windows).

## D27. Reminders, vision and power stay local-first
Reminders live in a JSON file with a scheduler thread inside the GUI
process (no Windows Task Scheduler entries to clean up); missed ones fire
late up to 12 h. The screen is sent to a cloud vision model (Groq Qwen,
then NVIDIA Nemotron VL, free tiers) only on a direct question, as a
MEDIUM-risk tool. Power actions are graded: lock/screen off LOW, sleep
MEDIUM, shutdown/restart HIGH with a cancellable delay. Windows 10 Focus
Assist has no public API, so «не беспокоить» is Jarvis's own flag.

## D28. Home and Chat are separate pages over one shared state
The landing page is a dashboard (scene, model, quotas, language/voice,
quick actions, appearance) and never shows the conversation; Chat has its
own layout. Both live in one QStackedWidget, so switching never rebuilds a
page, cancels a request or stops the voice loop. Cross-page state (model
choice, accent, scene, activity) goes through one UiState object instead
of pages calling each other. The accent is one application stylesheet, so
typography and color cannot drift between pages. Only real scenes are
offered (Сфера, Без сцены); a mode appears in the selector once it is built.

## D29. The interface is a local web page inside the Qt window
The owner asked for a white, black and accent design with a shader sphere,
anime.js/Motion animation and fonts that change everywhere. QtWebEngine
gives that; Qt widgets do not. The old Qt pages stay as hidden controllers
and as the fallback without WebEngine, so voice, chat and login logic is
not duplicated. Cost: about 150 MB of wheels and Chromium child processes.
The page is untrusted by design: files come only from ui_web/static through
a private scheme, CSP forbids the network, and the bridge exposes only
methods marked @page_method. Permission prompts stay native, plain text,
with "Отклонить" as the default button, so model output rendered in the
page can never approve an action.
Pixel fonts lack good Cyrillic, so "Jarvis Pixel" and "Jarvis Matrix" are
composites (unicode-range) of OFL fonts. Usage is counted in its own table:
deleting a conversation must not rewrite the chart.

## D30. Styles share one page
A style («Пиксель», «Классика») is a data-style attribute plus its
own CSS file and figure, not a separate page, so the chat and every section
keep one implementation. Colors, font and lights are stored per style. A base
color carries its counter-color and accent in ui_web/theme.py; tones are mixed
from the two, and a test holds text contrast at 7:1.
The Win+Alt figure is a second small WebEngine window sharing the profile:
transparent, click-through, never focused. The bridge fans events out to
api.pages. The picture is premultiplied with alpha >= max(rgb), otherwise the
glow turns into false colors over a bright desktop.

## D31. A page changes in one move
The owner saw the interface twitch twice. Measured frame by frame, the causes
were: pages shown before their data came, a shifted page that made a scrollbar
appear and go (11 px), three WebGL figures drawn on «Оформление», the old
picture of a reopened window, and 0.6 s of restyling hidden Qt widgets.
Rules since then: J.go waits for page.ready() (350 ms at most) and only then
swaps; a page is never translated or scaled, only faded; a box is rebuilt only
when its data changed (J.same); with the web page shown, only native dialogs
and the tray menu get the style sheet; closing waits until the page has drawn
the picture that the next opening starts with.
## D32. The network never blocks the agent
«Стоп» used to wait for the model: nothing created a cancellation token. Every
request now has one; model calls run on worker threads (AgentCore._race), so a
cancel returns in milliseconds and closes the connection. The same mechanism
asks a second model when the first is silent for 6 s and takes the first
answer. Rejected: streaming only for the sake of cancelling (tool calls would
need a second parser per provider).
## D33. Small prompt, fast model first
Measured 2026-12-23: «какая погода?» took 19 s and three rounds; the ultra
model did not answer in 35 s, gpt-oss-120b on Groq answered in 0.3 s. Groq's
free tier is 8000 tokens a minute and 100 requests a day per model, so the
prompt was cut in half: rules travel with their tools, groups are chosen by
topic, more_tools covers the misses. Same weather question now: about 4 s cold.
Key health is kept per model: one hanging model no longer disables the rest.
## D34. Companion apps are driven through their own interfaces
ShareX by command line, PowerToys by its named events and CLIs, LocalSend by
its open protocol, Sweech by its HTTP API. No key presses, no clicks. Sending
to a device and publishing a picture always ask; nothing listens on the
network; only private addresses are contacted; no delete on the phone.
## D35. Russian text is the translation key
tr("...") looks the Russian text up in locales/<lang>.json. No invented ids, and
a missing translation shows Russian instead of a key. Prompts and tool
descriptions are translated as well: a model told in Russian to answer in
Spanish mixes the two. Prompt rules about style are adapted, not translated
word for word. A test walks the syntax tree and fails on any untranslated text.
Changing the language reloads the page: rebuilding every open page in place
would need a second code path in each of them.
## D36. Style packs instead of private branches
A style may contain material that cannot be published. Such a style is a
folder in data/styles (not in git) and plugs into theme.py, the page and the
chart through a small interface (docs/STYLE_PACKS.md). One commit serves every
copy of the program; there is no private branch to keep in step.
## D38. The screen is read as text, a picture is the exception
UI Automation gives names and exact places of controls in 20-300 ms. A text
model then needs 0.5 s and ~400 tokens; a picture costs ~2000 of the 7000 free
tokens a minute. Models cannot point at pixels (measured: off by a third of the
window), so without controls Jarvis only advises and never clicks. The model
picks a step; the program decides what needs a «да» (names of buttons, Enter,
text nobody dictated), and a "done" before any action is not believed: the
model claimed it. reasoning_effort medium: 9 of 9 right advices against 6 of 9.
Certain phrases skip the model that would choose the tool, and the answer of
the tool is spoken as it is.
## D37. The entrance is drawn by the same figure
The opening of a built-in style is not a video: the figure itself flies over an
empty window and hands its state (turn, time, colors) to the one on Home, on the
same grid of lines, so nothing jumps. Each frame waits for the graphics card
(gl.finish): otherwise Qt sometimes took the page before the figure was on it,
an empty frame in about every third opening. The shader of the other style is
compiled in the background after the start, it takes over a second.
## D39. The phrase is shown by two recognizers
Vosk is already loaded for the wake word, so it types the words at once; Whisper
corrects them at every pause of 0.3 s, at most 12 times a minute (20 are free).
The last correction is usually the whole phrase, so showing the text made the
answer faster: nothing is left to recognize when the phrase ends. A click on the
text takes the phrase back only before the first action; after it a second
sending could do the same thing twice. Windows has no window that is
click-through only in places: the cursor is compared with two places every
30 ms and the flags of the window follow it.
## D40. A greeting is made of recorded parts and never waited for
Each part («Добрый вечер, сэр.», «Чем могу быть полезен?») is synthesized once
per voice and kept in data/cache/greetings, so 14 recordings give dozens of
greetings, sound at once and do not spend the free quota. Without a recording
Jarvis just listens. Full greeting once in a part of the day or after two
hours, otherwise one or two words; «Джарвис, <request>» gets none.
## D41. Nothing moves with the cursor
Icons leaned to the cursor and were drawn anew on hover. Measured in frames of
the own window: 35 of 110 had changes far from the cursor, now none. Hover
changes color only.
