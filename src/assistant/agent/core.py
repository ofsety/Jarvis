"""Agent Core: central orchestration layer.

The Agent Core manages the conversation loop, selects LLMs via
the router, executes tools, and produces final responses.
"""
from __future__ import annotations

import json
import logging
import queue
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Sequence

if TYPE_CHECKING:  # pragma: no cover
    from assistant.agent.session import Session

from assistant.agent.conversation import Conversation, ConversationTurn
from assistant.agent.context import ContextBuilder
from assistant.i18n import language, tr
from assistant.llm.base import (
    CancellationToken,
    LLMProvider,
    LLMResponse,
    Message,
    NoKeysAvailable,
    OperationCancelled,
    ProviderError,
    ToolCall,
    ToolSpec,
)
from assistant.llm.router import LLMRouter
from assistant.memory.manager import MemoryManager
from assistant.memory.models import MemoryEntry, MemoryImportance, MemoryType
from assistant.tools.base import ToolResult, ToolStatus
from assistant.tools.permissions import PermissionManager
from assistant.tools.registry import ToolRegistry, get_default_registry
from assistant.tools.selection import HEAVY_GROUPS, select_groups

logger = logging.getLogger(__name__)

#: What a model on this computer gets instead of the long prompt: it reads slowly and follows few rules.
LOCAL_PROMPT = (
    "Ты — Jarvis, ассистент на компьютере пользователя (Windows). Отвечай по-русски, коротко и по делу. "
    "На вопрос дай ответ из своих знаний, не повторяй сам вопрос. "
    "Если просят что-то сделать (поставить таймер, напомнить, открыть программу), обязательно вызови инструмент. "
    "Никогда не выдумывай результат действия; если не знаешь или не можешь, так и скажи."
)
#: These are always offered (the unchanged beginning of a prompt is read only once); a few on the topic follow.
LOCAL_TOOLS = ("reminder", "app_open", "weather", "memory_remember")
LOCAL_TOPIC_MAX = 4


def local_prompt() -> str:
    return tr(LOCAL_PROMPT) + (" Answer in the language the user writes in." if language() == "en" else "")


def _is_local(provider: LLMProvider) -> bool:
    return provider.name.startswith("ollama:")


#: A longer request (a pasted text, a detailed task) goes to the strong model first.
HEAVY_REQUEST_CHARS = 700

# Words that carry no retrieval signal; skipped when searching memory so the
# LIKE query stays selective.
_STOP_WORDS = frozenset(
    """
    the a an and or of to in is are was were be been it this that these those
    do does did can could would should will shall may might must i you he she we
    they me my your our their what which who whom how when where why not no yes
    please tell about for with from have has had but if then than so as at by
    on off all any some more most much many very just also there here am
    меня мой моя мои ты твой ваш вы он она они его её их и или но а то что
    как почему зачем где когда кто который которая которые пожалуйста скажи
    расскажи знаешь помнишь привет здравствуй
    el la los las un una unos unas de del al en con por para que como cuando donde quien cual es son está están
    era hay mi mis tu tus su sus me te se lo le les yo él ella pero más muy sí también favor dime cuéntame hola
    """.split()
)


def _keywords(text: str, min_length: int = 3) -> list[str]:
    """Split text into searchable words, keeping original order."""
    words: list[str] = []
    for raw in text.split():
        word = "".join(ch for ch in raw if ch.isalnum())
        if len(word) < min_length:
            continue
        if word.lower() in _STOP_WORDS:
            continue
        if word not in words:
            words.append(word)
    return words


@dataclass
class AgentConfig:
    """Configuration for the Agent Core."""
    max_tool_rounds: int = 5
    system_prompt: str = (
        "You are a helpful AI assistant running on the user's desktop. "
        "You have access to tools to help answer questions and perform tasks. "
        "Use tools when needed, but prefer direct answers for simple questions."
    )
    # Long-term memory injection limits. Small local models have a tight
    # context window, so the injected block stays modest on purpose.
    memory_max_entries: int = 5
    memory_max_length: int = 600
    # Context compaction (used when a Session is attached).
    compaction_threshold: float = 0.75
    keep_recent_messages: int = 8
    # Offer only the tool groups the conversation is about (tools/selection.py).
    tool_selection: bool = True
    # Models tried first for everyday questions while the model is chosen
    # automatically; work on code and long requests keep the chain order.
    fast_chain: tuple[str, ...] = ()
    # Ask the next cloud model as well when the current one has been silent
    # this long; the first answer wins (0 = wait for a failure).
    hedge_after_s: float = 0.0


@dataclass
class AgentResult:
    """Result from processing a user message."""
    response: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    model_used: str = ""
    success: bool = True
    error: str | None = None

    @property
    def had_tool_calls(self) -> bool:
        return len(self.tool_calls) > 0


_RETRY_WORDS = re.compile(r"ещ[её] раз|повтор|снова|вс[её]-?таки|попробуй|отправ|пиши|давай|можно|\bда\b|otra vez|de nuevo|repite|vuelve a|inténtalo|envía|manda|\bs[ií]\b|\bvale\b",
                          re.IGNORECASE)


def _refusal_key(name: str, arguments: dict[str, Any]) -> tuple[str, str]:
    return name, json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)


class AgentCore:
    """Central orchestration layer for the assistant."""

    def __init__(
        self,
        router: LLMRouter,
        registry: ToolRegistry | None = None,
        config: AgentConfig | None = None,
        permission_manager: PermissionManager | None = None,
        memory: MemoryManager | None = None,
        on_provider_switch: Callable[[str, str], None] | None = None,
        session: "Session | None" = None,
    ) -> None:
        self._router = router
        # ToolRegistry defines __len__, so an empty registry passed by a caller
        # is falsy. An explicit None check is required, otherwise the tools
        # silently end up in the global registry instead of the caller's one.
        self._registry = registry if registry is not None else get_default_registry()
        self._config = config or AgentConfig()
        self._conversation = Conversation()
        self._cancellation: CancellationToken | None = None
        self._outer_token: CancellationToken | None = None
        #: False when the user picked a model by hand: it stays first.
        self.auto_route = True
        #: provider -> time until which it goes last (it kept us waiting).
        self._slow_until: dict[str, float] = {}
        self._heavy = False
        self._cancel_event = threading.Event()
        self._permission_manager = permission_manager or PermissionManager()
        self._permission_requests: list[Any] = []
        self._session = session
        self._memory = memory if memory is not None or session is None else session.memory
        self._on_provider_switch = on_provider_switch
        self._context: ContextBuilder | None = None
        self._current_request = ""
        #: Request -> (tool, arguments) when its meaning is certain without a model.
        self.shortcut: Callable[[str], tuple[str, dict[str, Any]] | None] | None = None
        #: (tool, arguments) the user refused -> (time, request it was refused in)
        self._refused: dict[tuple[str, str], tuple[float, str]] = {}
        if session is not None:
            if not session.system_prompt:
                session.system_prompt = self._config.system_prompt
            self._context = ContextBuilder(
                session,
                threshold=self._config.compaction_threshold,
                keep_recent=self._config.keep_recent_messages,
            )
            self._context.summarizer = self._summarize

    @property
    def conversation(self) -> Conversation:
        return self._conversation

    @property
    def config(self) -> AgentConfig:
        return self._config

    @property
    def current_request(self) -> str:
        """The user's own words that are being answered."""
        return self._current_request

    @property
    def session(self) -> "Session | None":
        return self._session

    @property
    def router(self) -> LLMRouter:
        return self._router

    @property
    def registry(self) -> ToolRegistry:
        return self._registry

    def set_channel(self, channel: str) -> None:
        """"voice" while a spoken request is handled (answers follow the voice style)."""
        if self._session is not None:
            self._session.channel = "voice" if channel == "voice" else "text"

    def cancel(self) -> None:
        """Stop the running request at once: the model's answer and active tools.

        Nobody waits for the network here: the connection is dropped and
        :meth:`process_message` returns within milliseconds.
        """
        self._cancel_event.set()
        token = self._cancellation
        if token is not None:
            token.cancel()

    def new_conversation(self) -> str | None:
        self._conversation.clear()
        if self._session is None:
            return None
        return self._session.new_conversation()

    def open_conversation(self, conversation_id: str) -> bool:
        """Continue a stored conversation (context restored from memory)."""
        if self._session is None or not self._session.open_conversation(conversation_id):
            return False
        self._conversation.clear()
        for msg in self._session.message_history():
            self._conversation._messages.append(msg)
        return True

    def resume_task(self, task_id: str) -> AgentResult:
        """Continue an interrupted task from its last checkpoint."""
        if self._session is None:
            return AgentResult(response=tr("Память отключена"), success=False, error="no session")
        task = self._session.restore_task(task_id)
        if task is None:
            return AgentResult(response=tr("Задача не найдена"), success=False, error="unknown task")
        self.open_conversation(task.conversation_id or self._session.conversation_id)
        self._session.task_id = task.id
        return self.process_message(
            tr("Продолжи выполнение незавершённой задачи «{0}» с того места, где работа остановилась. "
               "Уже выполненные действия не повторяй; если результат действия неизвестен — сначала "
               "проверь фактическое состояние.",
               task.title),
            _resume=True,
        )

    @property
    def memory(self) -> MemoryManager | None:
        """Long-term memory store, or None when memory is disabled."""
        return self._memory

    def remember(
        self,
        content: str,
        *,
        memory_type: MemoryType = MemoryType.FACT,
        importance: MemoryImportance = MemoryImportance.MEDIUM,
        tags: list[str] | None = None,
        source: str = "conversation",
    ) -> str | None:
        """Persist a fact about the user so later sessions can use it.

        Returns the new entry id, or None when memory is disabled.
        """
        if self._memory is None:
            return None
        entry = MemoryEntry(
            content=content,
            memory_type=memory_type,
            importance=importance,
            source=source,
            tags=list(tags or ()),
        )
        return self._memory.store(entry)

    def forget(self, entry_id: str) -> bool:
        """Delete a memory entry. Returns False when memory is disabled."""
        if self._memory is None:
            return False
        return self._memory.delete(entry_id)

    def set_cancellation_token(self, token: CancellationToken | None) -> None:
        """An outside token that also cancels the requests started after this call."""
        self._outer_token = token
        if token is None:
            self._cancel_event.clear()

    @property
    def permission_requests(self) -> list[Any]:
        """Get pending permission requests."""
        return list(self._permission_requests)

    @property
    def permission_manager(self) -> PermissionManager:
        """Get the permission manager."""
        return self._permission_manager

    def _build_system_prompt(self, user_message: str) -> str:
        """Build the system prompt, appending relevant long-term memories.

        Memory is looked up per keyword: ``get_relevant_context`` matches the
        whole query with a SQL LIKE, which never matches a full question.
        When no keyword matches, the most important entries are used instead so
        the model is not unaware of stored facts. The block is capped by
        ``AgentConfig.memory_max_length`` because a small local model has a
        tight context window.
        """
        base = self._config.system_prompt
        if self._memory is None:
            return base

        try:
            context = self._collect_memory_context(user_message)
        except Exception:
            # A memory failure must never break the conversation.
            logger.warning("Memory lookup failed", exc_info=True)
            return base

        if not context:
            return base

        return (
            base
            + tr("\n\nИз долговременной памяти пользователя (используй, если уместно):\n")
            + context
        )

    def _collect_memory_context(self, user_message: str) -> str:
        """Gather memory entries relevant to the message as prompt text."""
        limit = self._config.memory_max_entries
        budget = self._config.memory_max_length

        found: list[str] = []
        seen: set[str] = set()

        for word in _keywords(user_message):
            if len(found) >= limit:
                break
            for entry in self._memory.search(query=word, limit=limit):
                if entry.entry_id in seen:
                    continue
                seen.add(entry.entry_id)
                found.append(f"[{entry.memory_type.value}] {entry.content}")
                if len(found) >= limit:
                    break

        if not found:
            for entry in self._memory.search(limit=limit):
                found.append(f"[{entry.memory_type.value}] {entry.content}")

        lines: list[str] = []
        used = 0
        for line in found:
            if used + len(line) > budget:
                break
            lines.append(line)
            used += len(line)
        return "\n".join(lines)

    def process_message(self, user_message: str, *, _resume: bool = False) -> AgentResult:
        """Process a user message and return the response."""
        session = self._session
        self._cancel_event.clear()
        self._cancellation = CancellationToken(self._outer_token)
        self._current_request = user_message
        self._heavy = _resume or len(user_message) > HEAVY_REQUEST_CHARS
        more = self._registry.get("more_tools")
        if more is not None:
            more.enabled.clear()
        self._conversation.add_user_message(user_message)

        if self._conversation.message_count <= 1 and session is None:
            self._conversation.add_system_message(
                self._build_system_prompt(user_message)
            )
        if session is not None:
            session.ensure_conversation()
            session.record(Message(role="user", content=user_message))
            session.resolve_project(user_message)

        tool_calls_made: list[dict[str, Any]] = []
        model_used = ""

        try:
            provider = self._router.select_provider(
                self._conversation.get_messages(),
                requires_tools=len(self._registry) > 0,
            )
            model_used = provider.name
            logger.info("Selected provider: %s", model_used)

            response, model_used = self._tool_loop(provider, tool_calls_made)
            if model_used != provider.name:
                logger.info("Answered by fallback provider: %s", model_used)

            self._conversation.add_assistant_message(response, ())
            if session is not None:
                session.record(Message(role="assistant", content=response), model=model_used)
                if session.task_id:
                    session.finish_task("completed", response)
                    session.checkpoint("final", provider=model_used)

            turn = ConversationTurn(
                user_message=user_message,
                assistant_response=response,
                tool_calls=tool_calls_made,
            )
            self._conversation.record_turn(turn)

            return AgentResult(
                response=response,
                tool_calls=tool_calls_made,
                model_used=model_used,
                success=True,
            )

        except OperationCancelled:
            if session is not None:
                # The next request must not look like a continuation of this one.
                session.record(Message(role="assistant", content=tr("Остановлено.")))
                session.checkpoint("cancelled", provider=model_used)
                session.finish_task("cancelled")
            self._conversation.add_assistant_message(tr("Остановлено."), ())
            return AgentResult(
                response=tr("Остановлено."),
                tool_calls=tool_calls_made,
                model_used=model_used,
                success=False,
                error="cancelled",
            )
        except Exception as exc:
            logger.error("Agent error: %s", exc, exc_info=True)
            if session is not None:
                # Keep the task open: it can be resumed when a provider is back.
                if session.task_id:
                    session.tasks.set_status(session.task_id, "interrupted")
                session.checkpoint("all_providers_failed", provider=model_used)
            return AgentResult(
                response=(
                    tr("Не удалось получить ответ: все LLM-провайдеры недоступны. "
                       "Состояние задачи сохранено, её можно продолжить позже.")
                ),
                tool_calls=tool_calls_made,
                model_used=model_used,
                success=False,
                error=str(exc),
            )

    def _messages_for(self, provider: LLMProvider, tool_specs: Sequence[ToolSpec]) -> list[Message]:
        """Prompt for ``provider``: rebuilt from memory when a session exists."""
        if self._context is None:
            return self._conversation.get_messages()
        if _is_local(provider):
            return self._context.build_small(provider, tool_specs, system_prompt=local_prompt(),
                                             query=self._current_request).messages
        built = self._context.build(provider, tool_specs, query=self._current_request, window=not self._heavy)
        return built.messages

    def _local_specs(self, specs: Sequence[ToolSpec]) -> list[ToolSpec]:
        """A few tools for a small model: the everyday ones, then what the request is about."""
        usual = self._build_tool_specs([self._registry.get(n).to_spec() for n in LOCAL_TOOLS if n in self._registry])
        names = {s.name for s in usual}
        topic = [s for s in specs if s.name not in names
                 and getattr(self._registry.get(s.name), "group", "core") != "core"]
        return [*usual, *topic[:LOCAL_TOPIC_MAX]]

    def _tool_specs(self) -> list[dict[str, Any]]:
        """Specs for this request: core tools plus the groups recent turns are about."""
        if not self._config.tool_selection:
            return self._registry.get_specs()
        recent: list[str] = []
        users = 0
        for msg in reversed(self._conversation.get_messages()):
            if msg.role == "user":
                recent.append(msg.content or "")
                users += 1
                if users >= 3:
                    break
            elif msg.role == "tool" and msg.name:
                recent.append(msg.name.replace("_", " "))  # keep a group the task already uses
            for call in msg.tool_calls or ():
                recent.append(call.name.replace("_", " "))
        context = " ".join(recent)
        more = self._registry.get("more_tools")
        extra = set(more.enabled) if more is not None else set()
        if HEAVY_GROUPS & (select_groups(context) | extra):
            self._heavy = True
        return self._registry.get_specs(context=context, extra=extra)

    def _tool_loop(
        self,
        provider: LLMProvider,
        tool_calls_log: list[dict[str, Any]],
    ) -> tuple[str, str]:
        """Execute the tool calling loop.

        Returns the assistant text and the name of the provider that actually
        produced it, which may differ from the one that was selected if a
        failover happened. The successful provider is kept at the front of the
        chain so later rounds go straight to it.
        """
        session = self._session
        available_tools = self._tool_specs()
        chain = self._router.provider_chain(
            self._conversation.get_messages(),
            requires_tools=len(self._registry) > 0,
        )
        # Keep the provider the caller picked at the front of the chain.
        if provider in chain:
            chain.remove(provider)
            chain.insert(0, provider)
        if not chain:
            chain = [provider]
        if self.auto_route:
            self._order_for_speed(chain)
            provider = chain[0]

        quick = self.shortcut(self._current_request) if self.shortcut is not None else None
        response = None
        for round_num in range(self._config.max_tool_rounds):
            if self._cancellation:
                self._cancellation.check()

            if round_num:  # a tool may have turned on another group (more_tools)
                available_tools = self._tool_specs()
            tool_specs = self._build_tool_specs(available_tools)

            if quick is not None and quick[0] in self._registry:
                # The request can only mean this tool: no model has to choose it.
                response = LLMResponse(Message(role="assistant", content="", tool_calls=(ToolCall(
                    id=f"quick_{uuid.uuid4().hex[:8]}", name=quick[0],
                    arguments_json=json.dumps(quick[1], ensure_ascii=False)),)))
            else:
                response, provider = self._generate_with_fallback(chain, provider, tool_specs)
                if session is not None:
                    session.note_provider_used(provider.name)
            quick = None

            if not response.message.tool_calls:
                logger.debug("LLM produced final response after %d rounds", round_num + 1)
                return response.message.content, provider.name

            logger.info(
                "LLM requested %d tool call(s): %s",
                len(response.message.tool_calls),
                [tc.name for tc in response.message.tool_calls],
            )

            self._conversation._messages.append(response.message)
            if session is not None:
                if not session.task_id:
                    session.start_task(self._current_request[:80] or tr("Задача"), self._current_request)
                session.record(response.message, model=provider.name)

            direct = ""
            for tool_call in response.message.tool_calls:
                if self._cancel_event.is_set():
                    # Every call needs a result, or the next request is rejected.
                    result = ToolResult(status=ToolStatus.CANCELLED, error=tr("Остановлено пользователем"),
                                        tool_name=tool_call.name)
                else:
                    result = self._execute_tool(tool_call.name, tool_call.arguments_json,
                                                provider_name=provider.name)

                tool_calls_log.append({
                    "name": tool_call.name,
                    "arguments": tool_call.arguments_json,
                    "result": result.data if result.is_success else result.error,
                    "success": result.is_success,
                })

                if result.is_success:
                    result_content = json.dumps(result.data, ensure_ascii=False, default=str)
                else:
                    result_content = tr("ОШИБКА ({0}): {1}", result.status.value, result.error)
                self._conversation.add_tool_result(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    content=result_content,
                )
                if session is not None:
                    session.record(Message(role="tool", content=result_content,
                                           tool_call_id=tool_call.id, name=tool_call.name))
                if len(response.message.tool_calls) == 1 and result.is_success:
                    direct = self._direct_answer(tool_call)(result)
                    short = getattr(self._registry.get(tool_call.name), "short_answer", None)
                    if not direct and _is_local(provider) and short is not None and isinstance(result.data, dict):
                        direct = short(result)
            if session is not None:
                session.checkpoint("tool_round", provider=provider.name)
            if direct and not self._cancel_event.is_set():
                return direct, provider.name

        logger.warning("Max tool rounds (%d) reached", self._config.max_tool_rounds)
        if session is not None and session.task_id:
            task = session.current_task()
            if task is not None:
                task.status = "interrupted"
                task.next_action = task.next_action or tr("продолжить с последнего шага (достигнут лимит раундов)")
                session.tasks.save(task)
        content = response.message.content if response is not None else ""
        return content or tr("Задача не завершена за отведённое число шагов; состояние сохранено."), provider.name

    def _direct_answer(self, tool_call: ToolCall) -> Callable[[ToolResult], str]:
        """Some tools return a finished answer: another model would only repeat it a second later."""
        tool = self._registry.get(tool_call.name)
        ready = getattr(tool, "direct_answer", None)
        if not callable(ready):
            return lambda _result: ""
        try:
            arguments = json.loads(tool_call.arguments_json or "{}")
        except ValueError:
            arguments = {}
        return lambda result: ready(arguments, result) if isinstance(result.data, dict) else ""

    @staticmethod
    def _short_reason(exc: Exception) -> str:
        """Condense an exception into a few words for the console.

        Provider errors carry the full API response, which is hundreds of
        characters of JSON and drowns the conversation. The complete text still
        goes to the log file at DEBUG level.
        """
        text = str(exc)
        lowered = text.lower()
        if "rate limit" in lowered or "429" in lowered:
            return tr("лимит запросов")
        if "402" in lowered or "insufficient balance" in lowered:
            return tr("нет средств на балансе")
        if "401" in lowered or "unauthorized" in lowered:
            return tr("неверный ключ")
        if isinstance(exc, TimeoutError):
            return tr("превышено время ожидания")
        if isinstance(exc, OSError):
            return tr("нет связи с сервером")
        first_line = text.strip().splitlines()[0] if text.strip() else type(exc).__name__
        return first_line[:60]

    def _generate_with_fallback(
        self,
        chain: list[LLMProvider],
        current: LLMProvider,
        tool_specs: Sequence[ToolSpec],
    ) -> tuple[Any, LLMProvider]:
        """Generate, moving to the next provider when one fails at runtime.

        Rate limits, exhausted credits and network failures only show up when a
        request is actually made, so the availability probe cannot rule them
        out. Each retriable failure advances to the next provider; the winner is
        moved to the front so later rounds go straight to it. With a session,
        each provider gets a prompt rebuilt for its own context budget plus a
        handoff block describing where the previous model stopped.
        """
        if current in chain:
            chain.remove(current)
            chain.insert(0, current)

        def request(provider: LLMProvider) -> tuple[Sequence[Message], Sequence[ToolSpec]]:
            if _is_local(provider):
                few = self._local_specs(tool_specs) if provider.capabilities.supports_tools else []
                return self._messages_for(provider, few), few
            return (self._messages_for(provider, tool_specs),
                    tool_specs if provider.capabilities.supports_tools else ())

        def fits(provider: LLMProvider) -> bool:
            return self._context is None or self._context.fits(provider, tool_specs, query=self._current_request)

        response, provider = self._race(chain, request, fits=fits, on_failure=self._notify_switch)
        if provider is not chain[0]:
            chain.remove(provider)
            chain.insert(0, provider)
            logger.info("Switched to provider %s", provider.name)
        self._log_usage(provider.name, response)
        return response, provider

    #: How long a model that kept the user waiting goes last.
    SLOW_PENALTY_S = 900.0

    def _order_for_speed(self, chain: list[LLMProvider]) -> None:
        """Automatic mode: fast models first for everyday questions, slow ones last."""
        now = time.monotonic()
        fast = {name: i for i, name in enumerate(self._config.fast_chain)} if not self._heavy else {}
        order = {id(p): i for i, p in enumerate(chain)}
        chain.sort(key=lambda p: (
            p.name.startswith("ollama:"),  # the local model is the last resort
            self._slow_until.get(p.name, 0.0) > now,
            fast.get(p.name, len(fast)),
            order[id(p)]))

    def _race(
        self,
        chain: Sequence[LLMProvider],
        request: Callable[[LLMProvider], tuple[Sequence[Message], Sequence[ToolSpec]]],
        *,
        fits: Callable[[LLMProvider], bool] = lambda _p: True,
        on_failure: Callable[[str, Exception], None] | None = None,
    ) -> tuple[Any, LLMProvider]:
        """First answer from ``chain``.

        The next provider is asked when one fails, or - with ``hedge_after_s`` -
        when it stays silent too long; the losers are cancelled. The network
        runs on worker threads, so «Стоп» returns from here immediately.
        """
        token = self._cancellation or CancellationToken()
        token.check()
        inbox: queue.SimpleQueue[tuple[LLMProvider, Any, Exception | None] | None] = queue.SimpleQueue()
        unhook = token.on_cancel(lambda: inbox.put(None))
        waiting = list(chain)
        running: dict[str, tuple[LLMProvider, CancellationToken]] = {}
        last_error: Exception | None = None

        def failed(provider: LLMProvider, exc: Exception) -> None:
            nonlocal last_error
            last_error = exc
            if isinstance(exc, NoKeysAvailable):  # its limit is known: nothing was sent
                logger.info("Provider %s skipped: %s", provider.name, exc)
                return
            # Full text to the log file, a few words to the console.
            logger.debug("Provider %s failed", provider.name, exc_info=exc)
            logger.warning("Provider %s unavailable (%s), trying the next one", provider.name,
                           self._short_reason(exc))
            if on_failure is not None:
                on_failure(provider.name, exc)

        def start(provider: LLMProvider) -> bool:
            if self._session is not None and not provider.is_available():
                return False
            try:
                messages, specs = request(provider)
            except OperationCancelled:
                raise
            except Exception as exc:
                failed(provider, exc)
                return False
            child = CancellationToken(token)

            def work() -> None:
                try:
                    inbox.put((provider, provider.generate(messages=messages, tools=specs, cancel=child), None))
                except Exception as exc:
                    inbox.put((provider, None, exc))

            running[provider.name] = (provider, child)
            threading.Thread(target=work, daemon=True, name=f"llm-{provider.name}").start()
            return True

        def start_next() -> bool:
            while waiting:
                if start(waiting.pop(0)):
                    return True
            return False

        def spare() -> LLMProvider | None:
            """Who can be asked in addition: a cloud model that needs no preparation."""
            if self._config.hedge_after_s <= 0 or len(running) >= 3:
                return None
            for provider in waiting:
                if not provider.name.startswith("ollama:") and provider.is_available() and fits(provider):
                    return provider
            return None

        try:
            if not start_next():
                raise last_error or ProviderError("no provider available")
            while True:
                extra = spare()
                try:
                    item = inbox.get(timeout=self._config.hedge_after_s if extra is not None else None)
                except queue.Empty:
                    logger.info("%s: no answer in %.0f s, asking %s too", ", ".join(running),
                                self._config.hedge_after_s, extra.name)
                    waiting.remove(extra)
                    start(extra)
                    continue
                if item is None or token.cancelled:
                    raise OperationCancelled("cancelled")
                provider, response, error = item
                running.pop(provider.name)[1].detach()
                if error is None:
                    for name in running:
                        self._slow_until[name] = time.monotonic() + self.SLOW_PENALTY_S
                    self._slow_until.pop(provider.name, None)
                    return response, provider
                if isinstance(error, OperationCancelled):
                    raise error  # the user's decision, not a provider fault
                failed(provider, error)
                if not running and not start_next():
                    raise last_error or ProviderError("no provider available")
        finally:
            unhook()
            for _provider, child in running.values():
                child.detach()
                child.cancel()

    def _notify_switch(self, provider_name: str, exc: Exception) -> None:
        """Tell the host application that a provider was dropped."""
        if self._session is not None:
            try:
                self._session.events.publish(
                    "api_error", f"{provider_name}: {self._short_reason(exc)}",
                    {"provider": provider_name, "error": type(exc).__name__,
                     "status": getattr(exc, "status", None)},
                )
                self._session.note_provider_failure(provider_name, self._short_reason(exc))
            except Exception:  # pragma: no cover
                logger.debug("session switch note failed", exc_info=True)
        if self._on_provider_switch is not None:
            try:
                self._on_provider_switch(provider_name, self._short_reason(exc))
            except Exception:  # pragma: no cover - a UI must never break the run
                logger.debug("Provider switch callback failed", exc_info=True)

    def _execute_tool(self, name: str, arguments_json: str, provider_name: str = "") -> ToolResult:
        """Execute a tool call with permission checking, timeout and journal."""
        try:
            arguments = json.loads(arguments_json) if arguments_json else {}
            if not isinstance(arguments, dict):
                raise json.JSONDecodeError("arguments must be an object", arguments_json, 0)
        except json.JSONDecodeError as exc:
            return ToolResult(
                status=ToolStatus.ERROR,
                error=f"Invalid JSON arguments: {exc}",
                tool_name=name,
            )

        session = self._session
        tool = self._registry.get(name)
        force_repeat = bool(arguments.pop("_confirm_repeat", False))
        side_effect = False
        if tool is not None:
            per_call = getattr(tool, "side_effects_for", None)
            side_effect = bool(per_call(arguments) if callable(per_call)
                               else getattr(tool, "side_effects", False))
        refused = self._refused_guard(name, arguments, force_repeat)
        if refused is not None:
            return refused
        record = None
        if session is not None and tool is not None:
            guard = self._journal_guard(tool, name, arguments, side_effect, force_repeat)
            if guard is not None:
                return guard
            record = session.journal.start(
                name, arguments, side_effect=side_effect, task_id=session.task_id,
                conversation_id=session.conversation_id, provider=provider_name,
            )
            session.events.publish("tool_call", f"{name}", {"tool": name, "action_id": record.id,
                                                             "side_effect": side_effect})

        try:
            result, request = self._registry.execute_with_permission(
                name=name,
                permission_manager=self._permission_manager,
                cancel_event=self._cancel_event,
                force_confirmation=force_repeat,
                arguments=arguments,
            )
            if request is not None:
                self._permission_requests.append(request)
                if request.confirmed is False:
                    self._refused[_refusal_key(name, arguments)] = (time.monotonic(), self._current_request)
        except KeyError as exc:
            result = ToolResult(status=ToolStatus.ERROR, error=str(exc), tool_name=name)
        except Exception as exc:
            logger.error("Tool execution error: %s", exc, exc_info=True)
            result = ToolResult(status=ToolStatus.ERROR, error=str(exc), tool_name=name)

        if session is not None and record is not None:
            status = {
                ToolStatus.SUCCESS: "succeeded",
                ToolStatus.PERMISSION_DENIED: "denied",
                # Stopped half-way: whether a side effect happened is not known.
                ToolStatus.CANCELLED: "unknown" if side_effect else "cancelled",
                # A timed-out thread may still finish its side effect.
                ToolStatus.TIMEOUT: "unknown" if side_effect else "failed",
            }.get(result.status, "failed")
            payload = json.dumps(result.data, ensure_ascii=False, default=str) if result.is_success else ""
            session.journal.finish(record.id, status, result=payload, error=result.error or "")
            session.events.signal("tool_done", {"tool": name, "status": status})
        return result

    REFUSAL_TTL_S = 900.0

    def _refused_guard(self, name: str, arguments: dict[str, Any], force_repeat: bool) -> ToolResult | None:
        """Never ask again for what the user just refused (models tend to retry)

        The same call with the same arguments is blocked for the rest of that
        request and in later ones, until the user asks to retry in words
        («ещё раз», «всё-таки отправь») or REFUSAL_TTL_S passes.
        """
        key = _refusal_key(name, arguments)
        hit = self._refused.get(key)
        if hit is None:
            return None
        when, request = hit
        if time.monotonic() - when > self.REFUSAL_TTL_S:
            self._refused.pop(key, None)
            return None
        asks_again = request != self._current_request and _RETRY_WORDS.search(self._current_request or "")
        if asks_again or (force_repeat and request != self._current_request):
            self._refused.pop(key, None)
            return None
        return ToolResult(
            status=ToolStatus.PERMISSION_DENIED,
            error=(tr("Не выполнено: пользователь уже отказался от этого действия ({0}). Не предлагай и "
                      "не повторяй его, пока пользователь сам не попросит снова; просто продолжай "
                      "разговор.",
                      name)),
            tool_name=name,
        )

    def _journal_guard(self, tool: Any, name: str, arguments: dict[str, Any],
                       side_effect: bool, force_repeat: bool) -> ToolResult | None:
        """Refuse to blindly repeat a side effect already done in this task."""
        session = self._session
        if session is None or not side_effect or force_repeat or not session.task_id:
            return None
        prev = session.journal.previous(name, arguments, task_id=session.task_id)
        if prev is None or prev.status in ("failed", "denied", "cancelled"):
            return None
        if prev.status in ("succeeded", "skipped_duplicate"):
            session.events.publish("duplicate_blocked", tr("{0}: уже выполнено, повтор пропущен", name),
                                   {"tool": name, "action_id": prev.id})
            return ToolResult.success(
                data={
                    "already_done": True,
                    "previous_result": prev.result[:1500],
                    "note": tr("Это действие с теми же параметрами уже выполнено в текущей задаче; "
                               "повторно не выполняется. Если пользователь явно просит повторить, "
                               "вызови инструмент с аргументом _confirm_repeat=true."),
                },
                tool_name=name,
            )
        # Unknown outcome (crash/timeout): check the real state first.
        verify = getattr(tool, "verify", None)
        verdict = None
        if callable(verify):
            try:
                verdict = verify(**arguments)
            except Exception:
                logger.debug("verify() failed for %s", name, exc_info=True)
                verdict = None
        if verdict is True:
            session.journal.finish(prev.id, "succeeded", result=prev.result or '{"verified": true}')
            session.events.publish("duplicate_blocked", tr("{0}: проверено, действие уже выполнено", name),
                                   {"tool": name, "action_id": prev.id})
            return ToolResult.success(
                data={"already_done": True, "verified": True,
                      "note": tr("Проверка показала, что действие уже выполнено; повтор не нужен.")},
                tool_name=name,
            )
        if verdict is False:
            session.journal.finish(prev.id, "failed", error="verified: effect not present")
            return None
        return ToolResult(
            status=ToolStatus.ERROR,
            error=(
                tr("Результат предыдущей попытки этого действия неизвестен (процесс был прерван). "
                   "Сначала проверь фактическое состояние другими инструментами или спроси пользователя. "
                   "Повторить можно только с _confirm_repeat=true (потребуется подтверждение).")
            ),
            tool_name=name,
        )

    def _log_usage(self, model: str, response: Any) -> None:
        """Count the request and its tokens for the usage chart (never breaks an answer)."""
        if self._session is not None:
            usage = getattr(response, "usage", None)
            self._session.log_usage(model, getattr(usage, "input_tokens", 0) or 0,
                                    getattr(usage, "output_tokens", 0) or 0)

    def _summarize(self, prompt: str) -> str:
        """Summariser for compaction: largest-budget available model, no tools."""
        chain = self._router.provider_chain([], requires_tools=False)
        now = time.monotonic()
        chain.sort(key=lambda p: (self._slow_until.get(p.name, 0.0) > now,
                                  -getattr(p.capabilities, "input_budget", 0)))
        messages = [Message(role="system", content=tr("Ты точно сжимаешь диалоги в JSON.")),
                    Message(role="user", content=prompt)]
        response, provider = self._race([p for p in chain if p.is_available()], lambda _p: (messages, ()))
        self._log_usage(provider.name, response)
        return response.message.content

    def _build_tool_specs(self, tool_dicts: list[dict[str, Any]]) -> list[ToolSpec]:
        """Convert tool dicts to ToolSpec objects."""
        return [
            ToolSpec(
                name=t["name"],
                description=t.get("description", ""),
                parameters=t.get("parameters", {}),
            )
            for t in tool_dicts
        ]

    def reset(self) -> None:
        """Reset the conversation state."""
        self._conversation.clear()

    def __repr__(self) -> str:
        return (
            f"<AgentCore router={self._router!r} "
            f"tools={len(self._registry)} "
            f"messages={self._conversation.message_count}>"
        )