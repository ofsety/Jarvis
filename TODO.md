# Roadmap (blocks from ARCHITECTURE.md s38)
## Block 1 - Foundation [DONE]
- [x] Git repo, .gitignore, src-layout, entry point
- [x] Layered config: defaults -> config.toml -> env/.env
- [x] Structured logging (JSON files + console) with secret redaction
- [x] Unit tests for settings and logging
- [x] Docs: README, DEVELOPMENT, DECISIONS, TODO
- [x] Tooling: pytest, ruff, mypy
## Block 2 - LLM abstraction [DONE]
- [x] Provider interface (generate/stream/generate_with_tools)
- [x] Capability flags (supports_tools / supports_streaming)
- [x] Normalized message and tool-call types
- [x] One cloud provider + Ollama local provider
- [x] Router interface with trivial config-based default
- [x] Usage stats in responses (cost control groundwork)
- [x] Cancellation tokens in long-op contracts
- [x] Unit tests for all LLM subsystem components
## Block 3 - Agent Core [DONE]
- [x] Conversation loop and context assembly
- [x] Minimal Tool protocol + stub registry (one builtin tool)
- [x] Tool calling inside the agent loop
- [x] Tool system: Tool base class, ToolResult, ToolStatus, ToolPermission
- [x] Tool Registry with register/get/execute/get_specs
- [x] Built-in tools: TimeTool, CalculatorTool, IdentityTool
- [x] Conversation state management (Conversation, ConversationTurn)
- [x] AgentCore with tool calling loop
- [x] Unit tests for all components
## Block 4 - Tool system [DONE]
- [x] Full tool interface: validation, timeout, cancellation
- [x] Permission levels SAFE/LOW/MEDIUM/HIGH + confirmation flow
- [x] PermissionManager with confirmation callbacks
- [x] PermissionPolicy for configurable auto-execute rules
- [x] Tool.execute_with_timeout() with thread-based timeout
- [x] Cancellation support via threading.Event
- [x] ToolRegistry.execute_with_permission() integration
- [x] AgentCore integration with permission system
- [x] Unit tests for permissions and tool execution
## Block 5 - Filesystem [DONE]
- [x] Search, read, controlled writes with confirmations
- [x] PathSecurity with allowed_roots and blocked_paths
- [x] ListDirectoryTool - list directory contents (SAFE)
- [x] ReadFileTool - read text files (SAFE)
- [x] SearchFilesTool - search by glob pattern (SAFE)
- [x] WriteFileTool - create/write files (LOW)
- [x] MoveFileTool - move/rename files (MEDIUM)
- [x] CopyFileTool - copy files (LOW)
- [x] DeleteFileTool - delete files (HIGH)
- [x] register_filesystem_tools() helper
- [x] Unit tests for all filesystem tools
## Block 6 - Internet [DONE]
- [x] Search, fetch pages, source handling, prompt-injection care
- [x] URLSecurity with scheme/host/private IP blocking
- [x] FetchPageTool - fetch and extract text from web pages (SAFE)
- [x] WebSearchTool - search via DuckDuckGo (SAFE)
- [x] HTML to text extraction with script/style removal
- [x] Prompt injection detection in web content
- [x] Source attribution for fetched content
- [x] register_internet_tools() helper
- [x] Unit tests with mocked HTTP responses
## Block 7 - Memory [DONE]
- [x] SQLite persistence, long-term memory, retrieval, deletion
- [x] MemoryEntry model with types (FACT, PREFERENCE, CONVERSATION, TASK, NOTE)
- [x] MemoryImportance levels (LOW, MEDIUM, HIGH, CRITICAL)
- [x] Database layer with schema and migrations
- [x] MemoryManager with CRUD, search, and context retrieval
- [x] Context formatting for LLM integration
- [x] Unit tests for all memory components
- Note: Vector store for semantic memory deferred - can be added later
## Block 8 - Voice [DONE]
- [x] STT, TTS, audio management, interruption; channel abstractions
- [x] AudioConfig and SpeechConfig dataclasses
- [x] VoiceStyle enum (NEUTRAL, FORMAL, CASUAL, FRIENDLY, PROFESSIONAL)
- [x] STTProvider abstract base class
- [x] TTSProvider abstract base class
- [x] STTResult and TTSResult dataclasses
- [x] AudioManager with recording, playback, interruption
- [x] AudioState enum (IDLE, RECORDING, PLAYING, PAUSED, STOPPED)
- [x] VoiceChannel for high-level voice interaction
- [x] Unit tests for all voice components
- Note: Actual audio I/O requires PyAudio and STT/TTS provider implementations
## Block 9 - Hybrid routing [DONE]
- [x] Local/cloud rules, fallback chains, privacy pre-router, budget
- [x] PrivacyRouter with pattern matching for sensitive content
- [x] PrivacyLevel enum (PUBLIC, INTERNAL, SENSITIVE)
- [x] BudgetManager with daily/monthly/per-request limits
- [x] BudgetConfig for budget configuration
- [x] HybridRouter extending DefaultRouter with privacy and budget
- [x] UsageRecord for tracking LLM usage
- [x] RoutingConfig for extended routing settings
- [x] create_hybrid_router() factory function
- [x] Unit tests for all routing components
## Block 11 - UI [DONE]
- [x] Console UI for terminal interaction
- [x] BaseUI abstract class for extensibility
- [x] DisplayMessage with roles (USER, ASSISTANT, SYSTEM, TOOL, ERROR)
- [x] UIConfig for configuration
- [x] Command handling (/help, /quit, /clear, etc.)
- [x] Colored output with ANSI codes
- [x] Message history management
- [x] Unit tests for UI components
## Block 12 - Provider migration (2026-12) [DONE]
- [x] Removed OpenAI, DeepSeek, ElevenLabs, old OpenRouter, SpeechRecognition/Google STT
- [x] Keys from ~/.config/jarvis/secrets.env, any number per provider, masked everywhere
- [x] KeyPool: rotation, cooldown, exponential backoff, Retry-After, Groq rate-limit headers
- [x] NVIDIA / Groq / OpenRouter(:free only) / Ollama chain from providers.toml; paid blocked
- [x] STT Groq -> Cartesia (-> NVIDIA Riva, off: no working function id); TTS Cartesia -> pyttsx3
- [x] Mock tests (tests/unit) + live tests (tests/live, JARVIS_LIVE=1)
## Block 13 - Memory layers & cross-LLM handoff (2026-12) [DONE]
- [x] Conversation store (full history + structured summary), long-term memory with permanence/TTL
- [x] Projects/notes, tasks/steps, execution journal, contacts; DB schema v2 migration
- [x] Context builder: per-model budget, compaction at 75 %, safe cut, extractive fallback
- [x] Checkpoints + handoff block; journal guard (already_done / verify unknown / confirm repeat)
- [x] Task restore after restart; memory tools for the model
## Block 14 - PySide6 GUI (2026-12) [DONE]
- [x] Chat, Voice (push-to-talk, F9), AI Providers, Tools, Memory, Activity, Settings, Logs
- [x] Background workers, event bridge, cross-thread permission dialog; old Tkinter GUI removed
## Block 15 - Hands-free voice (2026-12) [DONE]
- [x] openWakeWord "hey_jarvis" (ONNX, local) in a child process; Silero VAD end-of-speech
- [x] Continuation window, barge-in on wake word while speaking, stop phrases
- [x] Voice page: toggle, level meter, continuation/threshold, autostart
## Block 16 - Desktop tools (2026-12) [DONE]
- [x] Per-call risk: Tool.permission_for / risk_note / blocked_reason / side_effects_for
- [x] Git Bash (classified commands, blocked catastrophic patterns, sanitized env), open terminal
- [x] App Manager (Start Menu, aliases, graceful/force close, windows), System Monitor (psutil, nvidia-smi)
- [x] Chrome: user Chrome for URLs/search; dedicated DevTools window (tabs, navigate, read)
- [x] VS Code CLI (open/goto/diff/extensions/install), dev overview, code search, git info, run tests
- [x] Relevance-based tool selection (core always; groups by topic)
- [x] Fix: tool argument "name" collided with execute_with_permission(name=...)
## Block 17 - Telegram & Claude Code (2026-12) [DONE]
- [x] Telethon service (own asyncio thread), GUI login with 2FA, session in ~/.config/jarvis
- [x] Recipient resolution without guessing; HIGH confirmation with recipient and text; tg:// fallback
- [x] Claude Code: list project sessions, `claude -p --resume/--continue`, plan/edit modes
## Block 18 - «Джарвис», hotkeys, fewer confirmations (2026-12) [DONE]
- [x] Russian wake word «Джарвис» via offline Vosk (keyword in the phrase, stripped from the request)
- [x] Tray icon, hide-to-tray, single instance, Desktop/Start Menu shortcuts (`--install-shortcut`)
- [x] Global hotkeys: Win+Alt = listen without the window, Win+Alt+Ctrl = open + listen; sound cues
- [x] `[permissions] confirm = "high"`: only irreversible actions ask; overwrite is HIGH per call
- [x] Voice confirmation «да»/«нет» inside a voice turn (tool-specific question)
- [x] Claude Code: the model writes a full task prompt itself
- [x] ripgrep (winget) for code search; secrets and skipped dirs excluded for rg too
## Block 19 - Reply style & autostart (2026-12) [DONE]
- [x] `[style]`: length (chat / voice), tone, ты/вы, custom rules; Settings group; `reply_style` tool
- [x] Voice turns marked (Session.channel) → spoken-answer rules
- [x] Autostart with Windows (Startup shortcut, `--background`), checkbox + `--autostart on|off`
- [x] Choose and save the Cartesia voice («Сделать голосом Jarvis»)
## Block 20 - Barge-in (2026-12) [DONE]
- [x] Playback through the listener child, synthesis of the next sentence while one plays
- [x] WebRTC AEC3 echo cancellation + GCC-PHAT delay tracking + barge-in detector (VAD, echo floor)
- [x] Modes auto / headphones / wake; voice page selector; Sergei as the default voice
## Block 21 - Listener robustness (2026-12) [DONE]
- [x] Thread-safe, non-blocking commands to the mic child (sender thread + queue)
- [x] Watchdog: restart a hung child (sleep/resume), ready timeout, restart limit
- [x] Voice activation starts with the app (`[voice] autostart = true` in the user config)
## Block 22 - Natural speech (2026-12) [DONE]
- [x] Live-language rule in the prompt (first person, declined names, number agreement)
- [x] Speech normalizer before TTS: units in words with case agreement, abbreviations (pymorphy3)
- [x] Spoken confirmations as speech; Telegram recipient in the dative
## Block 23 - Telegram: names, composed messages, voice messages (2026-12) [DONE]
- [x] «Этого человека зовут Андрей» / «напиши Андрею, ник X» → contact_save; lemma matching («Андрею»), nominative names, aliases, contact_forget, `id:` for chats without @username
- [x] Saved name used everywhere (confirmation «Отправляем Андрею», dialog «Андрей — Andy K (@andy_k)»), `save_hint` after sending to an unnamed person
- [x] Messages composed from the request («спроси у мамы, как дела» → «Привет! Как дела?»)
- [x] Voice messages (гс/гска/войс): recorded by the listener (3 s pause ends, up to 3 min), OGG/Opus + waveform, transcript in the confirmation, sent via Telethon
- [x] Кружок / звонок: telegram_open_chat opens the chat and says what to press; «Избранное»/«себе» as a recipient
- [x] A refused action is not asked again until the user asks in words
## Block 24 - Telegram playback, music, chains, everyday tools (2026-12) [DONE]
- [x] telegram_unread / read (retold in own words) / send with reply_to / play (voice without windows, video in the player)
- [x] Recipients by the name shown in Telegram (translit + fuzzy), not only @username
- [x] 8 s of silence ends the conversation (`continuation_s = 8`)
- [x] Spotify web player in Jarvis Chrome: play, like, add to playlist; media keys and volume (pycaw)
- [x] Clipboard: text and files; web_chat (ChatGPT/Claude.ai/Gemini): open, send, read, copy code
- [x] claude_code_terminal: Git Bash + interactive claude with the prompt (from the clipboard)
- [x] Reminders/timers (scheduler, voice + tray), Open-Meteo weather, file_find (Windows Search), screen_look (vision), system_power, do_not_disturb
## Block 25 - Home dashboard, separate Chat, taskbar icon (2026-12) [DONE]
- [x] «Главная» landing page: greeting + «Сфера» scene, model + selector, API quotas, language and voice, quick actions, sections, appearance
- [x] «Чат» page with its own header: title, state, model, mic, stop (generation + speech), tool results ✔/✖ with file links
- [x] Shared UiState: model selector in sync, accent for the whole app (saved), activity to both pages
- [x] Taskbar: own AppUserModelID (no Python icon), new orb icon, same ID stamped on the shortcuts
## Block 26 - White interface in QtWebEngine (2026-12) [DONE]
- [x] White/black/accent design, black-and-white sphere with rotating rims and state lights
- [x] Usage chart: day, week, month, all (`usage_log`, schema v3)
- [x] «Оформление» page: accent, 9 font sets, lights, pattern, animation
- [x] Icons react to the cursor; one icon for desktop, taskbar, tray and window
- [x] Readable native confirmation dialog, plain text, «Отклонить» by default
## Block 27 - Styles and the Win+Alt figure (2026-12) [DONE]
- [x] Styles «Пиксель» and «Классика»: button on Home, own figure, font, motion and chart
- [x] 10 base colors for both styles with automatic counter-color and accent
- [x] Win+Alt: the figure appears over the desktop, shows what is heard and done, and leaves
## Block 28 - Speed, «Стоп», memory, companion apps (2026-12) [DONE]
- [x] «Стоп» returns at once in every stage (model, tool, speech, voice turn)
- [x] Fast models first for everyday questions, a second model after 6 s of silence, half-size prompt
- [x] Facts always in the prompt, search by meaning, no duplicate facts, weather knows the city
- [x] ShareX, PowerToys, LocalSend, Sweech, brightness and dark mode
- [ ] Not run live: a real capture and recording in ShareX, a real phone with LocalSend / Sweech
## Block 29 - Spanish, style packs (2026-12) [DONE]
- [x] Spanish interface, prompts, tools, spoken commands, numbers in speech, wake word and voice
- [x] Language switch on Home changes everything at once
- [x] Styles as folders in data/styles
- [x] «Пиксель» and «Классика» come in with their own figure when the window opens or the style is chosen
- [ ] Not run live: Spanish pages of Spotify and the web chats, a real Spanish speaker at the microphone
## Next [OPEN]
- [ ] English interface (answers and voice already work)
- [ ] Permanent desktop figure (the Win+Alt figure is temporary)
- [x] Verified live 2026-12-22 (logged in): Spotify search/play/now/pause, playlist submenu + search; ChatGPT send/reply/copy code; folder → claude_code_terminal from the clipboard (trust prompt answered by the user once per new folder)
- [ ] Spotify like / add-to-playlist: final click not run live (would change a real library)
- [ ] Phone connection : files and text done with LocalSend/Sweech; control from the phone is open. Options: Telegram bot as a remote (text/voice from the phone to Jarvis), KDE Connect (notifications, SMS, clipboard), LAN/Tailscale web page
- [ ] Telegram video messages (кружки) recorded by Jarvis: webcam + mic, H.264 square, send as video_note
- [ ] Telegram calls: Telethon cannot call; only UI automation of Telegram Desktop (fragile) — decide
- [ ] Voice message: «прослушать перед отправкой» option
- [ ] Barge-in: confirm on real voices; tune `barge_in_min_ms` if «угу» interrupts
- [ ] Barge-in: resume the answer when the interruption was only a backchannel («угу», «ага»)
- [ ] Check «Джарвис» on real voices / noise; tune `wake_phrases`
- [ ] Custom phrase reactions (documented as future only)
- [ ] Telegram: proactive incoming-message notifications (summary on request already works: telegram_unread)
- [ ] Claude Code: stream progress (`--output-format stream-json`) into the Activity page
- [x] «Помоги мне с этим» / «сделай сам»: the open window read through UI Automation, frame around the button, steps with confirmations (D38)
- [x] Text of the phrase under the Win+Alt figure, editable before sending; a click on the figure stops Jarvis (D39)
- [x] Size of the Win+Alt figure: a slider in the settings, the figure follows it live
- [x] Fish Audio voices (free model, streamed), a style can bring its own voice
- [x] «Стоп» failed with an error while Jarvis spoke: fixed
- [x] Greetings at the call: put together from parts, own ones, off; «сэр»; a formal manner in the classic style (D40)
- [x] Nothing in the page moves with the cursor any more (it read as trembling)
- [x] Lists could not be used with the mouse (the press closed them); pages and dialogs change without fading or springing
- [x] Contacts named in the talk are put into the prompt; `memory_search` shows a small memory whole, contacts included
- [x] First start: a guide connects Groq, Cartesia, NVIDIA, OpenRouter and Telegram (link, file in Notepad, check of the key); a saved keys file is used without a restart
- [x] Ollama as the last reserve: the guide reads the hardware, downloads a fitting model; offers on Home (Telegram, Ollama) can be put off
- [ ] The installation of Ollama itself from the guide was not run live (it was already installed here)
- [ ] The guide has not been tried by a new user on a clean computer
- [x] One voice for the whole answer, foreign words too; phrases Whisper invents out of noise are dropped
