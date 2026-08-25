# Development Guide
Requirements: Python 3.12+, Git, Windows PowerShell.
## One-time setup
    python -m venv .venv
    .venv\Scripts\activate
    python -m pip install --upgrade pip
    python -m pip install -e ".[dev]"
## Daily commands
    python -m assistant       # run app (status banner for now)
    pytest                    # all tests
    ruff check .              # lint (add --fix to autofix)
    mypy src                  # type check
## Layout
    src/assistant/            package code (src-layout)
      config/settings.py      layered settings loader
      config/logging.py       JSON logging + secret redaction
    tests/unit/               unit tests
    data/                     runtime data (gitignored)
Docs: ARCHITECTURE.md (spec), DECISIONS.md (why), TODO.md (plan).
## Configuration
Priority: defaults -> config.toml -> environment.
.env only fills gaps; real env vars always win.
Unknown keys and unknown ASSISTANT_* vars are logged as warnings.
Secrets: keep them in .env only (see .env.example); never commit.
Log files mask patterns like sk-..., KEY=value, Bearer ...
## Known environment note
Project lives inside a OneDrive-synced folder; consider excluding
data/ and .venv/ from sync or moving the repo elsewhere.
