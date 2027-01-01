"""Context assembly, compaction and cross-model handoff.

The prompt for every request is rebuilt from the memory layers instead of
re-sending a raw transcript, so any model (NVIDIA, Groq, OpenRouter, local)
receives the same facts:

1. system prompt (persona + rules),
2. memory block: relevant long-term memories, project state, structured
   summary of older history, current task state (done / remaining steps,
   executed actions that must not be repeated, unknown outcomes),
   handoff note when the model changed,
3. the recent messages verbatim (tool call groups never split).

Compaction starts when the estimate reaches ``threshold`` (default 75 %) of
the target model's input budget - before the limit is hit. The older part
is summarised into :class:`ConversationSummary` (facts, instructions,
decisions, constraints, open tasks, next actions, tool results) and merged
with the previous summary; original messages stay in the database.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Callable, Sequence

from assistant.agent.guides import guides_for, now_line
from assistant.i18n import tr
from assistant.llm.base import LLMProvider, Message, ToolSpec
from assistant.memory.conversations import ConversationSummary, StoredMessage

logger = logging.getLogger(__name__)

#: Fallback budget when a provider does not declare one.
DEFAULT_BUDGET = 8000
#: Tool results longer than this are trimmed in the prompt (DB keeps all).
MAX_TOOL_RESULT_CHARS = 4000

Summarizer = Callable[[str], str]


def estimate_tokens(text: str) -> int:
    """Conservative estimate: ~3 chars per token (Cyrillic is denser)."""
    return len(text) // 3 + 1


def estimate_messages(messages: Sequence[Message], tools: Sequence[ToolSpec] = ()) -> int:
    total = 0
    for m in messages:
        total += 4 + estimate_tokens(m.content or "")
        for tc in m.tool_calls:
            total += 8 + estimate_tokens(tc.name + tc.arguments_json)
    for t in tools:
        total += estimate_tokens(json.dumps({"n": t.name, "d": t.description, "p": t.parameters},
                                            ensure_ascii=False))
    return total


def input_budget(provider: LLMProvider) -> int:
    caps = getattr(provider, "capabilities", None)
    budget = getattr(caps, "input_budget", 0) if caps is not None else 0
    return int(budget) or DEFAULT_BUDGET


def safe_cut_index(messages: Sequence[StoredMessage], keep_recent: int) -> int:
    """Index where the verbatim tail starts.

    The tail starts at a ``user`` message when possible, and never at a
    ``tool`` message (its assistant ``tool_calls`` would be cut off and the
    API would reject the orphaned result).
    """
    n = len(messages)
    if n <= keep_recent:
        return 0
    cut = n - keep_recent
    # Walk back to the start of a turn.
    probe = cut
    while probe > 0 and messages[probe].role != "user":
        probe -= 1
    if messages[probe].role == "user" and n - probe <= keep_recent * 3:
        return probe
    while cut > 0 and messages[cut].role == "tool":
        cut -= 1
    return cut


SUMMARY_PROMPT = """Сожми фрагмент диалога пользователя с ассистентом Jarvis в JSON.
Не теряй важные факты, постоянные инструкции пользователя, принятые решения,
ограничения, результаты инструментов, незавершённые задачи и следующие шаги.
Не добавляй ничего, чего нет в тексте. Не пересказывай рассуждения моделей.
Ответь ТОЛЬКО JSON-объектом с ключами:
topic (строка), narrative (2-4 предложения), facts, instructions, decisions,
constraints, open_tasks, next_actions, tool_results (каждый - массив коротких строк).

Предыдущая сводка (дополни, не теряя её содержимого):
{previous}

Фрагмент:
{transcript}"""


def render_transcript(messages: Sequence[StoredMessage], limit_chars: int = 24000) -> str:
    lines: list[str] = []
    for m in messages:
        if m.role == "tool":
            lines.append(tr("[результат {0}]: {1}", m.name or 'tool', m.content[:1200]))
        elif m.tool_calls:
            calls = ", ".join(f"{c.name}({c.arguments_json[:200]})" for c in m.tool_calls)
            lines.append(tr("[ассистент вызвал]: {0}", calls) + (f" | {m.content[:400]}" if m.content else ""))
        elif m.role in ("user", "assistant"):
            who = tr("Пользователь") if m.role == "user" else tr("Ассистент")
            mark = tr(" [ВАЖНО]") if m.important else ""
            lines.append(f"{who}{mark}: {m.content}")
    text = "\n".join(lines)
    return text[-limit_chars:]


def parse_summary(text: str) -> ConversationSummary | None:
    """Pull the JSON object out of a model answer."""
    if not text:
        return None
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return ConversationSummary.from_json(json.dumps(data, ensure_ascii=False))


def extractive_summary(messages: Sequence[StoredMessage]) -> ConversationSummary:
    """No-LLM fallback: keep user requests, important lines and tool outcomes."""
    summary = ConversationSummary(narrative=tr("Автоматическая сводка без LLM (модели были недоступны)."))
    for m in messages:
        if m.role == "user":
            text = m.content.strip()
            (summary.instructions if m.important else summary.facts).append(tr("Пользователь: {0}", text[:300]))
        elif m.role == "assistant" and m.content and m.important:
            summary.decisions.append(m.content[:300])
        elif m.role == "tool":
            summary.tool_results.append(f"{m.name}: {m.content[:200]}")
    for name in ConversationSummary.LIST_FIELDS:
        setattr(summary, name, getattr(summary, name)[-25:])
    return summary


@dataclass
class BuiltContext:
    messages: list[Message]
    estimated_tokens: int
    budget: int
    compacted: bool = False
    handoff: bool = False
    #: Oldest messages left out of this request (they stay in the database).
    dropped: int = 0


class ContextBuilder:
    """Builds provider-specific prompts from a :class:`Session`."""

    def __init__(self, session: "Session", *, threshold: float = 0.75, keep_recent: int = 8) -> None:  # noqa: F821
        self.session = session
        self.threshold = threshold
        self.keep_recent = keep_recent
        self.summarizer: Summarizer | None = None

    def fits(self, provider: LLMProvider, tools: Sequence[ToolSpec] = (), *, query: str = "") -> bool:
        """Can this model be asked right away, without summarising the history first?"""
        ctx = self._assemble(provider, tools, "", query, self.keep_recent)
        limit = int(input_budget(provider) * self.threshold)
        return ctx.estimated_tokens <= limit or self._windowed(ctx, tools, limit) is not None

    # --- public ------------------------------------------------------------

    def build(self, provider: LLMProvider, tools: Sequence[ToolSpec] = (), *,
              system_prompt: str = "", query: str = "", window: bool = False) -> BuiltContext:
        """``window``: leave out a few old messages instead of summarising them
        (a summary is another model call, too slow for an everyday question)."""
        budget = input_budget(provider)
        limit = int(budget * self.threshold)
        compacted = False
        keep = self.keep_recent
        for attempt in range(4):
            ctx = self._assemble(provider, tools, system_prompt, query, keep)
            if ctx.estimated_tokens <= limit:
                ctx.compacted = compacted
                return ctx
            if window and attempt == 0:
                shorter = self._windowed(ctx, tools, limit)
                if shorter is not None:
                    return shorter
            if attempt == 0 and self._compact(keep, reason=f"{ctx.estimated_tokens}/{budget} tokens for {provider.name}"):
                compacted = True
                continue
            # Still too big for this model (e.g. Groq's small TPM budget):
            # keep fewer verbatim messages; the summary carries the rest.
            if keep > 2:
                new_keep = max(2, keep // 2)
                if self._compact(new_keep, reason=f"shrink to {new_keep} recent for {provider.name}"):
                    compacted = True
                keep = new_keep
                continue
        ctx.compacted = compacted
        if ctx.estimated_tokens > budget:
            logger.warning("Context for %s still ~%d tokens (budget %d)", provider.name,
                           ctx.estimated_tokens, budget)
        return ctx

    def build_small(self, provider: LLMProvider, tools: Sequence[ToolSpec], *, system_prompt: str,
                    query: str) -> BuiltContext:
        """For a model on this computer: as many recent turns as fit, never a summary by another model."""
        ctx = self._assemble(provider, tools, system_prompt, query, self.keep_recent)
        limit = int(ctx.budget * self.threshold)
        system, tail = ctx.messages[0], ctx.messages[1:]
        starts = [i for i, m in enumerate(tail) if m.role == "user"][-3:] or [0]
        for cut in starts:
            messages = [system, *tail[cut:]]
            size = estimate_messages(messages, tools)
            if size <= limit or cut == starts[-1]:
                return BuiltContext(messages, size, ctx.budget, handoff=ctx.handoff, dropped=cut)
        return ctx

    #: A window may leave out this many messages and must keep this many.
    WINDOW_MAX_DROP = 24
    WINDOW_MIN_KEEP = 4

    def _windowed(self, ctx: BuiltContext, tools: Sequence[ToolSpec], limit: int) -> BuiltContext | None:
        """The same prompt without the oldest whole turns, or None if that is not enough."""
        system, tail = ctx.messages[0], ctx.messages[1:]
        for cut in range(1, min(self.WINDOW_MAX_DROP, len(tail) - self.WINDOW_MIN_KEEP) + 1):
            if tail[cut].role != "user":
                continue  # never start in the middle of a turn
            note = (tr('\n\n(Опущено ранних сообщений: {0}. Если нужны их детали — conversation_search.)', cut))
            messages = [Message("system", system.content + note), *tail[cut:]]
            size = estimate_messages(messages, tools)
            if size <= limit:
                return BuiltContext(messages, size, ctx.budget, handoff=ctx.handoff, dropped=cut)
        return None

    # --- internals ---------------------------------------------------------

    def _assemble(self, provider: LLMProvider, tools: Sequence[ToolSpec], system_prompt: str,
                  query: str, keep_recent: int) -> BuiltContext:
        s = self.session
        info = s.conversations.get(s.conversation_id)
        upto = info.summary_upto if info else 0
        tail = s.conversations.messages(s.conversation_id, after_seq=upto)
        # A summary boundary may leave the tail starting mid tool-group.
        while tail and tail[0].role == "tool":
            tail = tail[1:]
        memory_block, handoff = s.memory_block(provider.name, query=query, summary=info.summary if info else None)
        system = system_prompt or s.system_prompt
        if getattr(s, "channel", "text") == "voice":
            from assistant.agent.style import VOICE_TURN_NOTE

            system += "\n\n" + tr(VOICE_TURN_NOTE)
        # What changes from request to request goes last: providers cache the
        # unchanged beginning of a prompt.
        parts = [system, guides_for(t.name for t in tools), memory_block, now_line()]
        messages = [Message("system", "\n\n".join(p for p in parts if p))]
        trimmed_tail = self._trim_tool_results(tail)
        messages.extend(trimmed_tail)
        est = estimate_messages(messages, tools)
        return BuiltContext(messages, est, input_budget(provider), handoff=handoff)

    @staticmethod
    def _trim_tool_results(tail: Sequence[StoredMessage]) -> list[Message]:
        out: list[Message] = []
        last_tool_index = max((i for i, m in enumerate(tail) if m.role == "tool"), default=-1)
        for i, m in enumerate(tail):
            msg = m.to_message()
            if m.role == "tool" and len(m.content) > MAX_TOOL_RESULT_CHARS:
                # The latest result keeps more detail than older ones.
                limit = MAX_TOOL_RESULT_CHARS if i == last_tool_index else MAX_TOOL_RESULT_CHARS // 4
                msg = Message("tool", m.content[:limit] + tr("\n…[обрезано, полный результат в журнале: {0} "
                                                             "символов]",
                                                             len(m.content)),
                              tool_call_id=m.tool_call_id, name=m.name)
            out.append(msg)
        return out

    def _compact(self, keep_recent: int, *, reason: str) -> bool:
        """Summarise everything before the verbatim tail. Returns True if done."""
        s = self.session
        info = s.conversations.get(s.conversation_id)
        if info is None:
            return False
        tail_all = s.conversations.messages(s.conversation_id, after_seq=info.summary_upto)
        cut = safe_cut_index(tail_all, keep_recent)
        if cut <= 0:
            return False
        old = tail_all[:cut]
        upto = old[-1].seq
        new_summary = None
        if self.summarizer is not None:
            prompt = tr(SUMMARY_PROMPT).format(
                previous=info.summary.render() or tr("(нет)"),
                transcript=render_transcript(old),
            )
            try:
                new_summary = parse_summary(self.summarizer(prompt))
            except Exception as exc:
                logger.warning("LLM summarisation failed: %s", exc)
        method = "llm"
        if new_summary is None:
            new_summary = extractive_summary(old)
            method = "extractive"
        # Important messages are copied verbatim so nothing critical is lost.
        for m in old:
            if m.important and m.role == "user":
                line = tr("(дословно) {0}", m.content[:400])
                if line not in new_summary.instructions:
                    new_summary.instructions.append(line)
        merged = info.summary.merge(new_summary) if not info.summary.is_empty else new_summary
        s.conversations.set_summary(s.conversation_id, merged, upto)
        s.events.publish(
            "compaction",
            tr("Сжато {0} сообщений ({1}); {2}", len(old), method, reason),
            {"messages": len(old), "upto_seq": upto, "method": method, "conversation": s.conversation_id},
        )
        s.checkpoint("compaction")
        return True
