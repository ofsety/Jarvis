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
## Note: OneDrive-synced working directory
Risks: slow venv/git, sync conflicts on data/ files. Recommend
excluding data/ and .venv/ from sync or relocating the project.
