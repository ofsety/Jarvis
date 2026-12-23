# AI Desktop Assistant — Architecture & Project Specification

> **Current implementation (v0.3, 2026-12):** providers are NVIDIA, Groq, Cartesia and OpenRouter (free models only), plus local Ollama. Keys live in `~/.config/jarvis/secrets.env`; memory has four layers with checkpoints and cross-model handoff; the GUI is a PySide6 window with a local web page inside (QtWebEngine, `ui_web/`); hands-free voice uses a local openWakeWord "Hey Jarvis" with Silero VAD; desktop tools (apps/windows, Chrome via DevTools, Git Bash, VS Code, developer tools, Claude Code CLI, Telegram via Telethon, system monitor) classify risk per call. See [docs/PROVIDERS_AND_MEMORY.md](docs/PROVIDERS_AND_MEMORY.md) and [docs/TOOLS_AND_VOICE.md](docs/TOOLS_AND_VOICE.md). The sections below are the original specification; where they name other vendors, the implemented set above applies.

## 1. Project Overview

This project is a personal desktop AI assistant written primarily in Python.

The final product should behave less like a command-based automation script and more like a conversational AI assistant that is permanently available on the user's computer.

The user should be able to speak naturally to the assistant, receive a natural spoken response, ask general questions, search the Internet, search and work with local files, and ask the assistant to perform actions on the computer.

The assistant must not depend on a fixed list of hard-coded commands. It should use an LLM as a reasoning layer that decides when to answer directly and when to use tools.

The architecture must be modular and model-agnostic so that local and cloud LLMs can be exchanged without rewriting the rest of the application.

---

## 2. Core Goals

The final system should provide:

1. Natural voice conversation.
2. Speech-to-text input.
3. Text-to-speech output.
4. Natural-language understanding rather than rigid commands.
5. General conversational ability.
6. Internet access through tools.
7. Local file search and file operations.
8. Computer/application interaction through controlled tools.
9. Persistent memory.
10. Short-term conversation context.
11. Long-term user memory.
12. A hybrid LLM architecture.
13. Local LLMs for lightweight/private tasks.
14. Cloud LLMs for difficult reasoning and complex tasks.
15. An LLM router capable of selecting an appropriate model.
16. Model/provider replacement without redesigning the application.
17. Multiple cloud providers where practical.
18. Tool calling.
19. Permission and safety controls.
20. Logging and debugging.
21. Tests.
22. A clean modular architecture that can be extended for years.

The system should be designed as a serious software project rather than as a single Python script.

---

# 3. Important Architectural Principle

The LLM is NOT the entire assistant.

The application around the LLM is the assistant.

The LLM is the reasoning component that can decide:

- what the user means;
- whether it can answer directly;
- whether information must be retrieved;
- whether a tool should be called;
- which tool should be called;
- whether confirmation is required;
- how to formulate the final response.

The application is responsible for:

- permissions;
- tool execution;
- memory;
- model routing;
- conversation state;
- voice;
- security;
- configuration;
- persistence;
- logging;
- error handling.

The LLM must never receive unrestricted operating-system access directly.

All potentially dangerous actions must go through controlled application tools.

---

# 4. High-Level Architecture

The intended architecture is approximately:

User
  |
  v
Voice Input / Text Input
  |
  v
Speech-to-Text
  |
  v
Conversation Manager
  |
  v
Agent Core
  |
  +--------------------+
  |                    |
  v                    v
Memory System       LLM Router
                       |
          +------------+------------+
          |            |            |
          v            v            v
      Local LLM     Cloud LLM A   Cloud LLM B
          |            |            |
          +------------+------------+
                       |
                       v
                  Tool Selection
                       |
        +--------------+----------------+
        |              |                |
        v              v                v
   Web Search      File System      Computer Tools
        |              |                |
        +--------------+----------------+
                       |
                       v
                  Tool Results
                       |
                       v
                  Agent Core
                       |
                       v
                 Final Response
                       |
                       v
                  Text-to-Speech
                       |
                       v
                     User

The architecture must keep these components separated.

---

# 5. Suggested Project Structure

The exact structure may be adjusted by the coding agent if there is a strong architectural reason, but the project should remain modular.

Suggested structure:

```text
AI_Assistant/
│
├── README.md
├── ARCHITECTURE.md
├── DEVELOPMENT.md
├── DECISIONS.md
├── TODO.md
├── .env.example
├── .gitignore
├── pyproject.toml
├── requirements.txt
│
├── src/
│   └── assistant/
│       │
│       ├── main.py
│       ├── config/
│       │   ├── settings.py
│       │   └── logging.py
│       │
│       ├── agent/
│       │   ├── agent.py
│       │   ├── conversation.py
│       │   ├── planner.py
│       │   └── tool_loop.py
│       │
│       ├── llm/
│       │   ├── base.py
│       │   ├── router.py
│       │   ├── registry.py
│       │   ├── local/
│       │   └── cloud/
│       │
│       ├── memory/
│       │   ├── manager.py
│       │   ├── short_term.py
│       │   ├── long_term.py
│       │   └── storage.py
│       │
│       ├── tools/
│       │   ├── base.py
│       │   ├── registry.py
│       │   ├── web/
│       │   ├── filesystem/
│       │   ├── system/
│       │   └── applications/
│       │
│       ├── voice/
│       │   ├── stt.py
│       │   ├── tts.py
│       │   └── audio.py
│       │
│       ├── permissions/
│       │   ├── manager.py
│       │   └── policies.py
│       │
│       ├── ui/
│       │   └── ...
│       │
│       ├── database/
│       │   ├── models.py
│       │   └── database.py
│       │
│       └── utils/
│
├── tests/
│   ├── unit/
│   ├── integration/
│   └── e2e/
│
├── data/
│   ├── database/
│   ├── memory/
│   ├── logs/
│   └── cache/
│
└── scripts/
```

The coding agent may improve this structure, but it must document important deviations in `DECISIONS.md`.

---

# 6. Agent Core

The Agent Core is the central orchestration layer.

Its responsibilities:

- receive a user message;
- maintain the current conversation;
- retrieve relevant memory;
- determine what context is needed;
- choose or request an LLM;
- provide available tools to the model;
- execute the tool loop;
- process tool results;
- produce the final answer;
- store appropriate memory;
- return the response.

The Agent Core should support an iterative loop:

```text
User input
    ↓
Understand
    ↓
Retrieve context
    ↓
Ask LLM
    ↓
Does the LLM request a tool?
    ├── No → final response
    └── Yes
          ↓
      Permission check
          ↓
      Execute tool
          ↓
      Return result to LLM
          ↓
      Continue reasoning
```

The system must support multiple tool calls during a single user request.

Example:

User:

"Find my photos from my trip to Madrid and show me the ones from the Prado."

The agent may:

1. Search the filesystem.
2. Identify relevant folders/files.
3. Search image metadata.
4. Filter results.
5. Present the result.

No rigid `if user == "find photos"` command should be required.

---

# 7. LLM Abstraction

The rest of the application must NOT depend directly on one specific LLM provider.

Create an abstraction/interface similar in concept to:

```python
class LLMProvider:
    async def generate(...):
        ...

    async def stream(...):
        ...

    async def generate_with_tools(...):
        ...
```

The exact interface is up to the developer, but all providers should expose a consistent internal API.

Possible providers:

- local models through Ollama;
- NVIDIA (build.nvidia.com, OpenAI-compatible API);
- Groq (OpenAI-compatible API);
- OpenRouter, free `:free` models only, as the last cloud fallback.

Provider-specific code must stay inside the `llm/` package.

The Agent Core should not contain provider-specific API calls.

---

# 8. LLM Router

The LLM Router decides which model should handle a request.

The router should consider factors such as:

- task complexity;
- latency requirements;
- privacy;
- whether Internet access is required;
- whether tools are needed;
- context size;
- model availability;
- current provider limits;
- cost;
- user preference.

Example policy:

### Local model

Use for:

- greetings;
- simple conversation;
- basic transformations;
- lightweight classification;
- private information;
- simple local tasks.

### Cloud model

Use for:

- difficult reasoning;
- complicated coding;
- complex planning;
- large-context analysis;
- difficult research;
- tasks where local model quality is insufficient.

The router must be configurable.

Do not hard-code one provider as permanently mandatory.

---

# 9. Model Fallback

If a selected provider is unavailable, the router should be able to select another suitable model.

Example:

```text
Primary: NVIDIA (Nemotron Ultra)
       ↓ unavailable / rate limited
Fallback: Groq (gpt-oss-120b, qwen3.8-27b)
       ↓ unavailable
Fallback: OpenRouter (:free models)
       ↓ unavailable
Fallback: Local model (Ollama)
```

However, fallback must respect task requirements.

A small local model should not automatically be used for a task requiring advanced reasoning if that would produce an unacceptable result.

The system should distinguish between:

- model unavailable;
- quota/rate limit;
- network failure;
- timeout;
- invalid response;
- tool incompatibility;
- context limit;
- authentication failure.

Fallback decisions should be logged.

---

# 10. Context Management

The system must distinguish between:

### Short-term context

The current conversation.

### Long-term memory

Information intentionally stored for future conversations.

### Project/system context

Architecture, configuration, available tools, system instructions, etc.

### Retrieved context

Information fetched from files, Internet searches, databases, etc.

Do not blindly send the entire conversation or entire memory database to every model.

Context should be selected intelligently.

---

# 11. Memory System

Memory should be separate from the LLM.

The assistant should have at least:

### Working memory

Current task state.

### Conversation memory

Recent messages.

### Long-term memory

Useful persistent facts and preferences.

### Semantic memory

Potentially searchable information from previous interactions.

Memory must support:

- storing;
- retrieving;
- updating;
- deleting;
- deduplicating;
- relevance scoring;
- user inspection.

The user should eventually be able to ask:

> "What do you remember about me?"

and:

> "Forget that."

Memory must not silently store everything forever.

Sensitive information should be handled conservatively.

---

# 12. Web Access

The assistant must be capable of answering current factual questions by using Internet tools.

Example:

User:

"What is the current price of the RTX 5070 in Spain?"

The agent should recognize that current information is required.

Possible flow:

```text
User
 ↓
LLM
 ↓
Need current information
 ↓
Web search tool
 ↓
Search results
 ↓
LLM analysis
 ↓
Answer
```

The LLM itself does not need direct unrestricted Internet access.

Internet access should be provided through controlled tools.

The system should support:

- search;
- fetching pages;
- extracting relevant content;
- optionally opening links;
- source attribution.

The final response should distinguish between model knowledge and information retrieved from the Internet.

---

# 13. File System Tools

The assistant should eventually be able to interact with the user's files.

Examples:

> "Find my photos from Madrid."

> "Find the PDF I downloaded yesterday."

> "Read this document and summarize it."

> "Rename these files."

> "Organize these photos."

The filesystem tool layer should support:

- search;
- metadata inspection;
- reading files;
- creating files;
- moving files;
- copying files;
- renaming;
- deletion only with explicit permission;
- opening files where appropriate.

Dangerous operations must require confirmation.

The LLM should never receive unrestricted raw OS access.

---

# 14. Computer Control

A future tool layer may allow controlled interaction with applications and the desktop.

Potential capabilities:

- open an application;
- close an application;
- inspect application state;
- interact with supported applications;
- execute predefined system actions;
- optionally use screenshots/computer vision.

This should be implemented incrementally.

Do not implement unrestricted autonomous computer control before a robust permission system exists.

---

# 15. Tool Architecture

All tools should implement a common abstraction.

Conceptually:

```python
class Tool:
    name: str
    description: str
    parameters: dict

    async def execute(self, arguments):
        ...
```

Tools should be registered in a central registry.

The LLM receives structured descriptions of available tools.

The tool system should support:

- discovery;
- validation;
- execution;
- permission checking;
- timeout;
- cancellation;
- logging;
- error handling.

Tools should return structured results whenever possible.

---

# 16. Permission System

This is a critical component.

Every tool should have a risk level.

Example:

### SAFE

- read current time;
- calculator;
- search public web;
- read a user-selected file.

### LOW RISK

- create a file;
- modify a project file;
- open an application.

### MEDIUM RISK

- move many files;
- install packages;
- execute arbitrary shell commands.

### HIGH RISK

- delete files;
- execute privileged commands;
- modify system settings;
- interact with sensitive accounts.

High-risk actions must require explicit confirmation.

The permission system should be independent from the LLM.

The model can request an action, but the application decides whether it is allowed.

---

# 17. Voice Input

The assistant should support natural speech.

Pipeline:

```text
Microphone
   ↓
Audio capture
   ↓
Speech-to-text
   ↓
Text
   ↓
Agent
```

Speech-to-text must not be based on a list of predefined commands.

It should understand natural language.

Examples:

> "Find the pictures from my last trip."

and:

> "Can you look for photos I took on my last trip?"

should be interpreted as the same general intent.

STT should support multilingual speech where practical.

The user may speak naturally rather than following a command syntax.

---

# 18. Voice Output

Pipeline:

```text
Agent response
   ↓
Text
   ↓
TTS
   ↓
Audio
   ↓
Speaker
```

The TTS layer should be replaceable.

The assistant should eventually support:

- different voices;
- different speaking styles;
- speaking speed;
- language selection;
- optional emotional/style presets.

Voice configuration should not require changes to the Agent Core.

---

# 19. Personality and Style

Personality should be configurable.

The user should eventually be able to choose:

- formal;
- casual;
- concise;
- detailed;
- humorous;
- neutral;
- custom personality.

Personality should affect response style, not tool permissions.

The assistant should not become more dangerous simply because the user selects a different personality.

---

# 20. Database

The initial implementation may use SQLite.

The database layer should be abstracted enough that another database can be introduced later if necessary.

Potential stored data:

- conversations;
- messages;
- memory records;
- settings;
- tool history;
- permissions;
- model usage;
- task state.

Avoid storing unnecessary sensitive data.

Database migrations should be used once the schema becomes non-trivial.

---

# 21. Configuration

Use environment variables and configuration files.

Never hard-code:

- API keys;
- passwords;
- tokens;
- secrets.

Provide:

```text
.env.example
```

with placeholders.

Example:

```text
# ~/.config/jarvis/secrets.env (outside the repository)
NVIDIA_API_KEY_1=
GROQ_API_KEY_1=
CARTESIA_API_KEY_1=
OPENROUTER_API_KEY_1=
```

Actual `.env`/secrets files must be ignored by Git; API keys are never stored in the project.

---

# 22. Logging

The application must have structured logging.

Logs should help diagnose:

- model requests;
- model failures;
- tool calls;
- tool failures;
- routing decisions;
- latency;
- memory retrieval;
- voice failures;
- permission decisions.

Do not log sensitive user data unnecessarily.

Secrets and API keys must never appear in logs.

---

# 23. Error Handling

Every external component can fail.

The application must handle:

- network errors;
- model API errors;
- rate limits;
- quota exhaustion;
- timeouts;
- invalid tool arguments;
- malformed model responses;
- unavailable local models;
- microphone failures;
- TTS failures;
- filesystem permission errors;
- subprocess failures.

Errors should be converted into useful internal error types where appropriate.

The assistant should not crash because one provider failed.

---

# 24. Testing

Tests are mandatory.

At minimum:

### Unit tests

For:

- routing;
- memory;
- tools;
- permissions;
- configuration;
- parsing.

### Integration tests

For:

- Agent + LLM;
- Agent + tools;
- Agent + memory;
- STT + Agent;
- Agent + TTS.

### End-to-end tests

For important user scenarios.

Example:

```text
User asks:
"Find my Madrid photos."

Expected:
STT → Agent → filesystem search → result → spoken response
```

External APIs should be mocked in unit tests.

---

# 25. Security Principles

Security is important because the assistant will eventually have access to:

- files;
- Internet;
- terminal;
- applications;
- potentially personal information.

Never assume the LLM is trustworthy.

Treat LLM output as untrusted instructions.

Important rules:

1. Never expose unrestricted shell access by default.
2. Never expose API keys to the model.
3. Never allow arbitrary destructive actions without policy checks.
4. Validate tool arguments.
5. Use allowlists where practical.
6. Require confirmation for dangerous operations.
7. Separate private/local data from cloud requests where possible.
8. Detect and mitigate prompt injection from web pages and local documents.
9. Log security-relevant events.
10. Make permissions understandable to the user.

---

# 26. Privacy

The hybrid architecture should allow private operations to remain local.

Example:

```text
"What's the weather?"
        ↓
Cloud model + web

"Find my private photos."
        ↓
Local model + local filesystem
```

Before sending local/private content to a cloud model, the application should determine whether this is permitted.

The system should eventually provide a privacy policy/configuration such as:

- Always local.
- Ask before cloud.
- Allow cloud for non-sensitive content.
- User-defined rules.

---

# 27. Streaming

The system should support streaming where possible.

For text:

```text
LLM → token stream → UI
```

For voice, eventually:

```text
LLM stream
   ↓
sentence/chunk
   ↓
TTS
   ↓
audio playback
```

This reduces perceived latency.

The assistant should not always wait for an entire long response before beginning to speak.

---

# 28. Cancellation

The user must eventually be able to interrupt the assistant.

Example:

Assistant is performing a long task.

User:

> "Stop."

The application should:

1. stop generation if possible;
2. cancel active tool operations;
3. stop TTS;
4. return control to the user.

Cancellation must be implemented at the application level.

---

# 29. Task Management

Long-running operations should eventually be represented as tasks.

Example:

> "Organize all my photos from 2024."

This should not necessarily block the entire application.

The task system may support:

- task ID;
- status;
- progress;
- cancellation;
- errors;
- result;
- logs.

---

# 30. GUI / User Interface

The first version may use a simple interface.

The final application should eventually provide:

- text input;
- microphone button or hotkey;
- conversation history;
- current task status;
- tool activity;
- permission prompts;
- settings;
- model selection;
- voice selection;
- memory controls.

The UI should not contain business logic.

---

# 31. Hotkey / Wake Word

A future version may support:

- global keyboard shortcut;
- push-to-talk;
- optional wake word.

Example:

User presses a hotkey and says:

> "Find the document I edited yesterday."

Wake-word functionality should be optional because continuous microphone listening has privacy implications.

---

# 32. Model Selection

The user should eventually be able to configure:

### Default local model

For fast/simple tasks.

### Default cloud model

For difficult tasks.

### Fallback model

If the primary model is unavailable.

### Privacy model

For tasks that must remain local.

The UI/configuration should make this understandable.

---

# 33. Cost Control

The system should track model usage where APIs expose usage information.

Possible metrics:

- requests;
- input tokens;
- output tokens;
- estimated cost;
- latency;
- failures.

The router may use these metrics to avoid unnecessary expensive calls.

The user should eventually be able to configure a maximum cloud budget if practical.

---

# 34. Context Compression

Long conversations must not grow indefinitely.

Implement strategies such as:

- recent-message window;
- summaries;
- task summaries;
- memory extraction;
- retrieval of relevant old messages.

A model switch should not require sending an unnecessarily enormous transcript if a compact summary and relevant context are sufficient.

---

# 35. Development Workflow

The coding agent should follow this workflow:

```text
1. Read ARCHITECTURE.md.
2. Inspect current repository.
3. Understand the requested task.
4. Identify affected components.
5. Propose a plan for significant changes.
6. Implement changes.
7. Run relevant tests.
8. Analyze failures.
9. Fix failures.
10. Run tests again.
11. Review the diff.
12. Update documentation if architecture changed.
13. Report what changed.
```

Do not blindly rewrite working components.

Prefer incremental, testable changes.

---

# 36. Coding Agent Rules

The coding agent is allowed to:

- create files;
- modify files;
- run tests;
- run formatters;
- run linters;
- run safe development commands;
- inspect the repository.

The coding agent should ask before:

- deleting significant data;
- destructive Git operations;
- modifying system-level settings;
- installing suspicious/unnecessary software;
- exposing secrets;
- performing irreversible operations.

The coding agent must not invent dependencies without justification.

When adding a dependency, explain:

- why it is needed;
- what problem it solves;
- whether the standard library could do it;
- whether it is maintained.

---

# 37. Documentation

Important architectural decisions must be documented.

Use:

```text
DECISIONS.md
```

Example:

```text
Decision:
Use SQLite for the initial persistence layer.

Reason:
The application is primarily local and SQLite reduces operational complexity.

Alternatives:
PostgreSQL.

Why rejected:
Unnecessary infrastructure for the initial target.
```

Update documentation when architecture changes.

---

# 38. Development Phases

The project is intended to be developed as one long-term project, not as disposable "version 1 / version 2" prototypes.

However, development should still proceed through functional blocks.

Suggested blocks:

### Block 1 — Project foundation

- Python environment;
- package structure;
- configuration;
- logging;
- Git;
- testing framework.

### Block 2 — LLM abstraction

- provider interface;
- local provider;
- cloud provider;
- model configuration.

### Block 3 — Agent Core

- conversation loop;
- context;
- tool calling;
- basic orchestration.

### Block 4 — Tool system

- tool interface;
- registry;
- permissions;
- first tools.

### Block 5 — Filesystem

- file search;
- reading;
- controlled modifications.

### Block 6 — Internet

- search;
- page retrieval;
- source handling.

### Block 7 — Memory

- conversation persistence;
- long-term memory;
- retrieval;
- deletion.

### Block 8 — Voice

- STT;
- TTS;
- audio management;
- interruption.

### Block 9 — Hybrid routing

- local/cloud decision logic;
- fallback;
- privacy-aware routing;
- usage tracking.

### Block 10 — Computer interaction

- applications;
- controlled system operations;
- screenshots/computer vision if appropriate.

### Block 11 — UI

- conversation interface;
- settings;
- permissions;
- model/voice selection.

### Block 12 — Hardening

- security;
- testing;
- performance;
- error recovery;
- documentation.

These blocks are implementation milestones, not separate disposable products.

---

# 39. Non-Goals

Do NOT turn the project into:

- a collection of hard-coded voice commands;
- one giant Python file;
- a chatbot that cannot use tools;
- a system permanently dependent on one LLM provider;
- an unrestricted shell-execution bot;
- an application where memory is only the chat transcript;
- a system that sends all private data to cloud models by default.

---

# 40. Design Philosophy

The assistant should feel like a general-purpose computer companion.

The user should be able to say:

> "Hey, can you find those photos from Madrid?"

instead of:

> "COMMAND: SEARCH_PHOTOS LOCATION=MADRID."

The assistant should interpret natural language and choose the appropriate tools.

Another example:

> "How long do turtles live?"

The assistant should answer conversationally.

If current information is required:

> "How much is a PS5 in Spain right now?"

The assistant should use Internet tools.

If the user asks:

> "Find my photos from Madrid."

The assistant should use local filesystem/search tools.

If the user asks:

> "Open the Python project and run the tests."

The assistant should use controlled computer/system tools.

The distinction between these tasks should be determined by the agent and tool architecture, not by hundreds of manually coded commands.

---

# 41. Long-Term Objective

The final objective is a local-first, hybrid, conversational AI assistant that combines:

- natural voice interaction;
- strong reasoning;
- local/private computation;
- cloud intelligence when useful;
- persistent memory;
- Internet access;
- filesystem access;
- controlled computer interaction;
- replaceable models;
- configurable personality;
- robust permissions;
- reliable software engineering.

The architecture must remain modular enough that a future model/provider can be added without rewriting the entire application.

The project should prioritize:

1. correctness;
2. security;
3. modularity;
4. maintainability;
5. privacy;
6. reliability;
7. user control;
8. extensibility;
9. performance;
10. cost efficiency.

---

# 42. Instructions to the Coding Agent

When working on this repository, treat this document as the high-level architectural specification.

Do not implement the entire project in one uncontrolled operation.

Work block by block.

Before major architectural changes:

1. Explain the proposed design.
2. Explain alternatives if relevant.
3. State which files/components will change.
4. Wait for confirmation when the decision materially affects architecture.

For routine implementation work:

1. Inspect existing code.
2. Implement the smallest coherent change.
3. Run tests.
4. Fix failures.
5. Review the result.
6. Update documentation if necessary.

Do not fabricate completed functionality.

Do not claim that a feature works unless it has been tested or the limitation is explicitly stated.

If the current repository conflicts with this document, inspect the actual implementation first and explain the discrepancy.

Never blindly overwrite the entire project.

The ultimate goal is a maintainable, secure, extensible desktop AI assistant—not merely a demonstration.
