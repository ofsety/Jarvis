# Development Guide
Requirements: Python 3.12+, Git, Windows PowerShell.
## One-time setup
    python -m venv .venv
    .venv\Scripts\activate
    python -m pip install --upgrade pip
    python -m pip install -e ".[dev,voice,wake,desktop]"
## Daily commands
    python run.py             # GUI (PySide6)
    python run.py --mode text # console debug mode
    pytest                    # mock tests (no network)
    set JARVIS_LIVE=1 && pytest tests/live   # live API checks
    ruff check .              # lint (add --fix to autofix)
    mypy src                  # type check
## Layout
    src/assistant/            package code (src-layout)
      config/settings.py      layered settings loader
      config/logging.py       JSON logging + secret redaction
      ui_qt/                  window, tray, hotkeys, dialogs, Qt pages (controllers + fallback)
      ui_web/                 the interface: host.py (scheme, bridge), api.py (methods), theme.py (styles, colors), overlay.py (Win+Alt figure), static/ (page), packs.py (style packs)
      i18n.py, locales/       translations
    tests/unit/               unit tests
    data/                     runtime data (gitignored)
Docs: ARCHITECTURE.md (spec), DECISIONS.md (why), TODO.md (plan).
## Configuration
Priority: defaults -> config.toml -> environment.
.env only fills gaps; real env vars always win.
Unknown keys and unknown ASSISTANT_* vars are logged as warnings.
API keys: ~/.config/jarvis/secrets.env only (see .env.example); never in the repo.
Log files mask patterns like sk-..., KEY=value, Bearer ...
