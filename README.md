# AI Desktop Assistant

Personal desktop AI assistant: conversational interface, voice, file and
web access through controlled tools, hybrid local/cloud LLM routing.
Spec: ARCHITECTURE.md. Decisions: DECISIONS.md. Roadmap: TODO.md.
## Status: Block 1 - foundation done (env, config, logging, tests)
## Quick start (Python 3.12+)
    python -m venv .venv
    .venv\Scripts\activate
    python -m pip install -e ".[dev]"
Run and checks:
    python -m assistant      # status banner
    pytest                   # unit tests
Config priority: defaults -> config.toml -> env vars
(ASSISTANT_LOG_LEVEL, ASSISTANT_DATA_DIR); secrets live only in .env.
Logs: console + rotating JSON Lines under data/logs; secrets redacted.
See DEVELOPMENT.md for details.
