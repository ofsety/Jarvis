# Roadmap (blocks from ARCHITECTURE.md s38)
## Block 1 - Foundation [DONE]
- [x] Git repo, .gitignore, src-layout, entry point
- [x] Layered config: defaults -> config.toml -> env/.env
- [x] Structured logging (JSON files + console) with secret redaction
- [x] Unit tests for settings and logging
- [x] Docs: README, DEVELOPMENT, DECISIONS, TODO
- [x] Tooling: pytest, ruff, mypy
## Block 2 - LLM abstraction
- [ ] Provider interface (generate/stream/generate_with_tools)
- [ ] Capability flags (supports_tools / supports_streaming)
- [ ] Normalized message and tool-call types
- [ ] One cloud provider + Ollama local provider
- [ ] Router interface with trivial config-based default
- [ ] Usage stats in responses (cost control groundwork)
- [ ] Cancellation tokens in long-op contracts
## Block 3 - Agent Core
- [ ] Conversation loop and context assembly
- [ ] Minimal Tool protocol + stub registry (one builtin tool)
- [ ] Tool calling inside the agent loop
## Block 4 - Tool system
- [ ] Full tool interface: validation, timeout, cancellation
- [ ] Permission levels SAFE/LOW/MEDIUM/HIGH + confirmation flow
## Block 5 - Filesystem
- [ ] Search, read, controlled writes with confirmations
## Block 6 - Internet
- [ ] Search, fetch pages, source handling, prompt-injection care
## Block 7 - Memory
- [ ] SQLite persistence, long-term memory, retrieval, deletion
- [ ] Decide vector store for semantic memory before starting
## Block 8 - Voice
- [ ] STT, TTS, audio management, interruption; channel abstractions
## Block 9 - Hybrid routing
- [ ] Local/cloud rules, fallback chains, privacy pre-router, budget
## Block 10 - Computer interaction / 11 UI / 12 Hardening
- [ ] Apps, controlled ops, optional screenshots; UI; hardening pass
