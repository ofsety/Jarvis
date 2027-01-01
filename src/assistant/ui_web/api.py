"""What the page may do: a whitelist of methods over the existing controllers.

The page never touches the assistant directly. ``WebApi.call`` accepts only
methods marked with :func:`page_method`; slow ones run in the thread pool.
Voice and chat logic stays in the Qt controllers (VoicePage, ChatPage), so
both interfaces behave the same.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from assistant.config.logging import redact
from assistant.config.providers import LLM_PROVIDERS, save_user_overrides
from assistant.core.events import KINDS
from assistant.i18n import tr
from assistant.memory.models import MemoryEntry, MemoryType, Permanence
from assistant.memory.projects import NOTE_KINDS
from assistant.ui_qt.bridge import run_bg
from assistant.ui_web import packs, stats, theme

if TYPE_CHECKING:  # pragma: no cover
    from assistant.ui_qt.window import MainWindow

logger = logging.getLogger(__name__)


class ApiError(Exception):
    """Shown to the user as is."""

    plain = True


def page_method(name: str, *, slow: bool = False) -> Callable[[Callable], Callable]:
    def mark(fn: Callable) -> Callable:
        fn.page_name, fn.page_slow = name, slow  # type: ignore[attr-defined]
        return fn
    return mark


#: Quick actions on the main screen: (icon, label, prompt sent to the chat).
QUICK_ACTIONS = (
    ("mail", "Что пришло в Telegram", "Что пришло в Telegram? Перескажи коротко."),
    ("weather", "Погода", "Какая погода сегодня и завтра?"),
    ("bell", "Мои напоминания", "Какие у меня напоминания и таймеры?"),
    ("screen", "Что на экране", "Что у меня сейчас на экране?"),
    ("music", "Что играет", "Что сейчас играет в Spotify?"),
    ("cpu", "Состояние компьютера", "Как себя чувствует компьютер: процессор, память, диск, батарея?"),
)

#: What Jarvis is doing while a tool runs (shown next to the sphere).
TOOL_TEXT = {
    "app_list": "смотрю список программ", "app_open": "открываю программу", "app_close": "закрываю программу",
    "window_control": "управляю окном", "browser_open": "открываю браузер", "browser_tabs": "смотрю вкладки",
    "calculate": "считаю", "claude_code": "работаю с Claude Code", "claude_sessions": "смотрю сессии Claude Code",
    "claude_code_terminal": "запускаю Claude Code в терминале", "clipboard": "работаю с буфером обмена",
    "vscode": "открываю VS Code", "dev_overview": "смотрю проект", "code_search": "ищу в коде",
    "git_info": "смотрю git", "run_tests": "запускаю тесты", "file_find": "ищу файл",
    "list_directory": "смотрю папку", "read_file": "читаю файл", "search_files": "ищу в файлах",
    "write_file": "пишу файл", "move_file": "переношу файл", "copy_file": "копирую файл",
    "delete_file": "удаляю файл", "create_directory": "создаю папку", "fetch_page": "читаю страницу",
    "web_search": "ищу в интернете", "media_control": "управляю звуком", "spotify": "работаю со Spotify",
    "memory_remember": "запоминаю", "memory_search": "вспоминаю", "memory_forget": "забываю",
    "project_update": "обновляю проект", "project_info": "смотрю проект", "task_plan": "составляю план",
    "contact_save": "сохраняю контакт", "contact_find": "ищу контакт", "contact_forget": "удаляю контакт",
    "conversation_search": "ищу в разговорах", "telegram_send": "пишу в Telegram",
    "telegram_chats": "смотрю чаты Telegram", "telegram_read": "читаю Telegram",
    "telegram_unread": "смотрю новые сообщения", "telegram_play": "включаю голосовое",
    "telegram_voice_record": "записываю голосовое", "telegram_send_voice": "отправляю голосовое",
    "telegram_open_chat": "открываю чат", "system_status": "проверяю компьютер", "reminder": "смотрю напоминания",
    "screen_look": "смотрю на экран", "screen_do": "нажимаю за вас", "reply_style": "меняю стиль ответов", "system_power": "управляю питанием",
    "do_not_disturb": "меняю режим «Не беспокоить»", "bash_run": "выполняю команду",
    "open_terminal": "открываю терминал", "weather": "смотрю погоду", "web_chat": "спрашиваю ChatGPT",
    "get_time": "смотрю на часы", "assistant_info": "проверяю себя",
}

#: Descriptions written for the model in English, retold for the page.
TOOL_NOTES = {
    "get_time": "Точное время и дата.",
    "calculate": "Арифметика: сложение, вычитание, умножение, деление.",
    "assistant_info": "Что умеет Jarvis и какая у него версия.",
    "list_directory": "Файлы и папки по указанному пути.",
    "read_file": "Содержимое текстового файла.",
    "search_files": "Поиск файлов и папок по имени.",
    "write_file": "Записать текст в файл.",
    "move_file": "Перенести или переименовать файл или папку.",
    "copy_file": "Скопировать файл или папку.",
    "delete_file": "Удалить файл или пустую папку.",
    "create_directory": "Создать папку, если нужно, вместе с вложенными.",
    "fetch_page": "Открыть страницу по ссылке и взять из неё текст.",
    "web_search": "Поиск в интернете через DuckDuckGo.",
}

GROUP_TEXT = {
    "core": "Основные", "apps": "Приложения", "browser": "Браузер", "terminal": "Терминал", "dev": "Разработка",
    "messaging": "Telegram", "monitor": "Монитор системы", "media": "Музыка и звук", "clipboard": "Буфер обмена",
    "screen": "Экран", "system": "Питание и уведомления", "webchat": "ChatGPT в браузере",
}
MEMORY_TYPES = {"preference": "предпочтение", "instruction": "инструкция", "style": "стиль общения", "fact": "факт",
                "interest": "интерес", "note": "заметка", "task": "задача"}
#: What can be chosen by hand (tasks have a list of their own).
MEMORY_CHOICE = ("fact", "preference", "instruction", "interest", "style", "note")
NOTE_TITLES = {
    "decision": "решение", "milestone_done": "выполнено", "milestone_todo": "осталось",
    "error_solution": "ошибка и решение", "next_action": "следующий шаг", "tech": "технология", "note": "заметка",
}
TASK_STATUS = {"active": "выполняется", "interrupted": "прервана", "completed": "завершена",
               "failed": "не удалась", "cancelled": "отменена"}
KEY_STATUS = {"ok": "работает", "cooling": "на паузе", "invalid": "неверный", "exhausted": "исчерпан",
              "ready": "готова", "no_keys": "нет ключей", "disabled": "отключена",
              "blocked_paid": "платная, запрещена", "error": "ошибка"}
CHECKPOINT_REASON = {"provider_switch": "смена модели", "compaction": "сжатие истории"}


def scene_state(voice: str, busy: bool, tool: str) -> str:
    """One of wait / listen / think / do / speak / error for the sphere."""
    if voice in ("recording", "continuation", "confirming"):
        return "listen"
    if voice == "speaking":
        return "speak"
    if tool:
        return "do"
    if busy or voice in ("thinking", "transcribing"):
        return "think"
    return "error" if voice == "error" else "wait"


def state_text(scene: str, voice: str, tool: str) -> str:
    if scene == "listen":
        return {"continuation": tr("Слушаю дальше"), "confirming": tr("Жду «да» или «нет»")}.get(voice, tr("Слушаю"))
    if scene == "do":
        doing = tr(TOOL_TEXT.get(tool, "работаю"))
        return doing[:1].upper() + doing[1:]
    if scene == "think":
        return tr("Разбираю, что вы сказали") if voice == "transcribing" else tr("Думаю")
    if scene == "speak":
        return tr("Говорю")
    if scene == "error":
        return tr("Голос не работает")
    if voice == "armed":
        return tr("Жду. Скажите «Джарвис»")
    if voice == "starting":
        return tr("Включаю микрофон")
    return tr("Жду. Нажмите Win + Alt и говорите")


_PATH_RE = re.compile(r"(?<![\w/])([A-Za-z]:\\[^\"'<>|*?\n]+?\.[A-Za-z0-9]{1,6})(?=[\"',\s}\]]|$)")


def tool_view(name: str, content: str) -> dict[str, Any]:
    """A tool result for the chat: ok, short preview, files."""
    ok, preview = True, content or ""
    try:
        data = json.loads(content)
        if isinstance(data, dict):
            ok = not (data.get("status") == "error" or data.get("error"))
            preview = json.dumps(data.get("data", data), ensure_ascii=False) if ok else str(
                data.get("error") or data)
    except (ValueError, TypeError):
        pass
    files: list[str] = []
    for m in _PATH_RE.finditer((content or "").replace("\\\\", "\\")):
        if m.group(1) not in files:
            files.append(m.group(1))
    label = tr(TOOL_TEXT.get(name, name))
    return {"role": "tool", "tool": name, "label": label[:1].upper() + label[1:], "ok": ok,
            "text": preview[:1200], "files": files[:5]}


class WebApi:
    def __init__(self, window: MainWindow) -> None:
        self.w = window
        self.app = window.app
        #: Every open page (main window, listening overlay) gets the events.
        self.pages: list[Callable[[str, Any], None]] = []
        self.tool = ""
        self._acted = False  # something was done for the phrase in view: it cannot be taken back
        self._probes: dict[str, str] = {}
        self._voices: dict[str, list[dict[str, Any]]] = {}
        self._pull: dict[str, Any] = {"on": False, "percent": 0, "error": "", "stop": threading.Event()}
        self._checked: dict[str, str] = {}  # fingerprint of a key -> what its service said
        self._methods = {fn.page_name: getattr(self, attr) for attr, fn in vars(type(self)).items()
                         if hasattr(fn, "page_name")}

    def push(self, kind: str, data: Any) -> None:
        for send in list(self.pages):
            send(kind, data)

    @property
    def methods(self) -> tuple[str, ...]:
        return tuple(sorted(self._methods))

    def call(self, name: str, args: list[Any], done: Callable[[Any], None],
             failed: Callable[[str], None]) -> None:
        fn = self._methods.get(name)
        if fn is None:
            raise ApiError(tr("Неизвестное действие: {0}", name[:60]))
        if fn.page_slow:
            run_bg(lambda: fn(*args), done, failed)
        else:
            done(fn(*args))

    # --- state -------------------------------------------------------------

    @page_method("state")
    def state(self) -> dict[str, Any]:
        voice, busy = self.w.ui.state, self.w.chat.busy
        scene = scene_state(voice, busy, self.tool)
        greeting = getattr(self.w.voice.hf, "greeting", "") if voice == "speaking" else ""
        return {"scene": scene, "text": greeting or state_text(scene, voice, self.tool), "voice": voice, "busy": busy,
                "tool": self.tool, "wake": bool(self.w.voice.wake_on)}

    def push_state(self) -> None:
        state = self.state()
        if state["voice"] in ("recording", "continuation") and not self.tool:
            self._acted = False  # a new phrase (not a question or a recording in the middle of a tool)
        self.push("state", state)

    # --- the text over the desktop (Win+Alt) ---------------------------------

    @page_method("draft.edit")
    def draft_edit(self) -> bool:
        """The text was clicked: it waits for the user instead of being sent."""
        hf = self.w.voice.hf
        if hf is None or self._acted:
            return False
        ok = bool(hf.edit())
        if ok and self.w.overlay is not None:
            self.w.overlay.take_focus()
        return ok

    @page_method("draft.send")
    def draft_send(self, text: str) -> None:
        if self.w.voice.hf is not None:
            self.w.voice.hf.submit(str(text)[:8000])
        self._draft_done()

    @page_method("draft.cancel")
    def draft_cancel(self) -> None:
        if self.w.voice.hf is not None:
            self.w.voice.hf.discard()
        self._draft_done()

    def _draft_done(self) -> None:
        if self.w.overlay is not None:
            self.w.overlay.give_focus_back()

    @page_method("overlay.scale")
    def overlay_scale(self) -> float:
        from assistant.ui_web.overlay import clean_scale

        return clean_scale(self.app.config.raw.get("ui", {}).get("overlay_scale", 1))

    @page_method("overlay.preview")
    def overlay_preview(self, scale: float) -> None:
        """The slider moves: the figure appears over the desktop and follows it."""
        self.w._make_overlay()
        if self.w.overlay is not None:
            self.w.overlay.preview(scale)

    @page_method("overlay.resize")
    def overlay_resize(self, scale: float) -> None:
        """The slider was released: this is the size from now on."""
        from assistant.ui_web.overlay import clean_scale

        value = clean_scale(scale)
        self.app.config.raw.setdefault("ui", {})["overlay_scale"] = value
        save_user_overrides({"ui": {"overlay_scale": value}})
        self.overlay_preview(value)

    @page_method("overlay.spots")
    def overlay_spots(self, text: list[float] | None = None, ball: list[float] | None = None) -> None:
        """Where the overlay can be clicked; everywhere else the mouse goes through it."""
        if self.w.overlay is not None:
            self.w.overlay.set_spots(text, ball)

    def on_event(self, ev: Any) -> None:
        """Assistant events (GUI thread)."""
        if ev.kind == "tool_call":
            self.tool = str(ev.data.get("tool") or ev.message)
            self._acted = True
            self.push_state()
        elif ev.kind == "tool_done":
            self.tool = ""
            self.push_state()
        if ev.kind in KINDS:
            self.push("activity", self._event(ev))

    def request_finished(self) -> None:
        self.tool = ""
        self.push_state()
        self.push("chat", {})

    # --- main screen ---------------------------------------------------------

    @page_method("home")
    def home(self) -> dict[str, Any]:
        from assistant.ui_qt.pages.home import greeting, quota_rows

        app = self.app
        midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        since = midnight.astimezone(timezone.utc).isoformat(timespec="seconds")
        actions = app.db.execute("SELECT COUNT(*) FROM actions WHERE created_at >= ?", (since,)).fetchone()[0]
        requests = app.db.execute("SELECT COUNT(*) FROM usage_log WHERE created_at >= ?", (since,)).fetchone()[0]
        return {
            "state": self.state(), "needs_key": app.needs_key, "greeting": greeting(), "requests_today": int(requests),
            "actions_today": int(actions), "agenda": self._agenda(), "models": self._model_choice(),
            "lang": app.lang, "voice": app.voice_for(), "quotas": quota_rows(app),
            "last_model": app.session.last_provider,
            "actions": [{"icon": i, "label": tr(label), "prompt": tr(p)} for i, label, p in QUICK_ACTIONS],
        }

    def _agenda(self) -> dict[str, Any] | None:
        store = getattr(self.app.registry.get("reminder"), "store", None)
        items = store.list() if store is not None else []
        if not items:
            return None
        from assistant.tools.reminders import spoken_due

        return {"text": items[0].text, "when": spoken_due(items[0].due_dt, store.now()), "count": len(items)}

    def _model_choice(self) -> dict[str, Any]:
        return {"current": self.app.model_choice, "options": self.app.model_options()}

    @page_method("stats")
    def stats(self, period: str = "week") -> dict[str, Any]:
        return stats.usage(self.app.db, str(period))

    @page_method("model.set")
    def set_model(self, ref: str) -> dict[str, Any]:
        self.w.ui.set_model(str(ref))
        return self._model_choice()

    @page_method("lang.set")
    def set_lang(self, code: str) -> dict[str, Any]:
        before = self.app.lang
        self.app.set_language(str(code))
        if self.app.lang != before:
            self.w.language_changed()
        return {"lang": self.app.lang, "voice": self.app.voice_for()}

    @page_method("voices", slow=True)
    def voices(self, lang: str = "") -> list[dict[str, Any]]:
        lang = str(lang or self.app.lang)
        if not self._voices.get(lang):
            found = self.app.voice_channel().tts.get_voices(lang)
            self._voices[lang] = [{"id": v["id"], "name": v["name"], "language": v.get("language", lang)}
                                  for v in found]
        return self._voices[lang]

    @page_method("voice.choose")
    def choose_voice(self, voice_id: str, lang: str = "") -> str:
        self.app.set_voice(str(voice_id), str(lang or self.app.lang))
        return self.app.voice_for(str(lang) or None)

    @page_method("listen")
    def listen(self) -> None:
        self.w.voice.activate_listening("button")

    @page_method("wake")
    def wake(self) -> None:
        self.w.voice.toggle_hands_free()
        self.push_state()

    @page_method("stop")
    def stop(self) -> None:
        try:
            self.w.voice.stop_all()
        finally:  # whatever goes wrong with the one, the other must stop
            self.w.chat.stop()

    # --- chat ----------------------------------------------------------------

    @page_method("chat.list")
    def chat_list(self, query: str = "") -> list[dict[str, Any]]:
        s = self.app.session
        return [{"id": c.id, "title": (c.title or tr("Без названия")).strip().replace("\n", " "),
                 "updated": c.updated_at, "count": c.message_count, "current": c.id == s.conversation_id}
                for c in s.conversations.list(limit=200, query=str(query).strip())]

    @page_method("chat")
    def chat(self) -> dict[str, Any]:
        s = self.app.session
        info = s.conversations.get(s.conversation_id) if s.conversation_id else None
        out: list[dict[str, Any]] = []
        stored = s.conversations.messages(s.conversation_id) if s.conversation_id else []
        for m in stored:
            if m.role == "tool":
                out.append({"seq": m.seq, "at": m.created_at, **tool_view(m.name or "", m.content or "")})
            elif m.role in ("user", "assistant") and (m.content or "").strip():
                out.append({"seq": m.seq, "role": m.role, "text": m.content, "model": m.model,
                            "at": m.created_at})
        pending = self.w.chat.pending if self.w.chat.busy else ""
        users = [m.content for m in stored if m.role == "user"]
        if pending and not (users and users[-1].strip() == pending):
            out.append({"seq": 0, "role": "user", "text": pending, "model": "", "at": ""})
        return {
            "id": s.conversation_id, "title": ((info.title if info else "") or "").strip().replace("\n", " "),
            "messages": out, "compacted": info.summary_upto if info else 0, "busy": self.w.chat.busy,
            "error": self.w.chat.last_error, "speak": self.w.chat.speak_box.isChecked(),
            "models": self._model_choice(), "interrupted": self._interrupted(),
        }

    def _interrupted(self) -> dict[str, Any] | None:
        tasks = [t for t in self.app.session.tasks.open_tasks() if t.status == "interrupted"]
        if not tasks:
            return None
        t = tasks[0]
        return {"id": t.id, "title": t.title, "next": t.next_action, "done": len(t.done_steps),
                "total": len(t.steps), "more": len(tasks) - 1}

    def _idle(self) -> None:
        if self.w.chat.busy:
            raise ApiError(tr("Jarvis ещё отвечает. Подождите или нажмите «Стоп»."))

    @page_method("chat.send")
    def chat_send(self, text: str) -> None:
        self._idle()
        if str(text).strip():
            self.w.chat.send(str(text))

    @page_method("chat.new")
    def chat_new(self) -> None:
        self._idle()
        self.w.chat.new_conversation()

    @page_method("chat.open")
    def chat_open(self, cid: str) -> None:
        self._idle()
        self.w.chat.open_conversation(str(cid))

    @page_method("chat.rename")
    def chat_rename(self, cid: str, title: str) -> None:
        if str(title).strip():
            self.app.session.conversations.rename(str(cid), str(title).strip()[:120])

    @page_method("chat.delete")
    def chat_delete(self, cid: str) -> None:
        self._idle()
        self.app.session.conversations.delete(str(cid))
        if cid == self.app.session.conversation_id:
            self.app.agent.new_conversation()
        self.w.chat.refresh_list()
        self.w.chat.render()

    @page_method("chat.speak")
    def chat_speak(self, on: bool) -> None:
        self.w.chat.speak_box.setChecked(bool(on))

    @page_method("task.resume")
    def task_resume(self, task_id: str) -> None:
        self._idle()
        task = self.app.session.tasks.get(str(task_id))
        if task is None or task.status not in ("interrupted", "active", "failed"):
            raise ApiError(tr("Эту задачу продолжить нельзя."))
        if task.conversation_id:
            self.app.agent.open_conversation(task.conversation_id)
        self.w.chat.resume_task(task.id)

    @page_method("task.cancel")
    def task_cancel(self, task_id: str) -> None:
        self.app.session.tasks.set_status(str(task_id), "cancelled")

    @page_method("file.show")
    def file_show(self, path: str) -> None:
        """Show a file from a tool result in Explorer (selects it, never opens it)."""
        target = str(path)
        if not re.match(r"^[A-Za-z]:\\", target) or '"' in target or not Path(target).exists():
            raise ApiError(tr("Файл не найден."))
        import subprocess

        subprocess.Popen(f'explorer /select,"{target}"')  # noqa: S603

    @page_method("copy")
    def copy(self, text: str) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(str(text))

    # --- voice -----------------------------------------------------------------

    @page_method("voice")
    def voice(self) -> dict[str, Any]:
        v = self.w.voice
        cfg = self.app.config
        return {
            "wake": bool(v.wake_on), "state": self.state(), "continuation": v.continuation.value(),
            "threshold": round(v.threshold.value(), 2), "autostart": v.autostart.isChecked(),
            "barge": v.barge.currentData(), "input_lang": v.lang.currentData(),
            "max_len": v.max_len.value(), "to_agent": v.to_agent.isChecked(),
            "live_text": v.live_text.isChecked(),
            "speak_reply": v.speak_reply.isChecked(), "heard": v.heard.text(), "lang": self.app.lang,
            "voice": self.app.voice_for(), "ptt": v.state,
            "phrases": [p.capitalize() for p in self.app.wake_phrases()],
            "stt": list(cfg.stt.get("order", [])), "tts": list(cfg.tts.get("order", [])),
        }

    @page_method("voice.set")
    def voice_set(self, key: str, value: Any) -> None:
        v = self.w.voice
        if key == "continuation":
            v.continuation.setValue(int(value))
        elif key == "threshold":
            v.threshold.setValue(float(value))
            save_user_overrides({"voice": {"wake_threshold": round(v.threshold.value(), 2)}})
        elif key == "max_len":
            v.max_len.setValue(int(value))
        elif key in ("autostart", "to_agent", "speak_reply", "live_text"):
            getattr(v, key).setChecked(bool(value))
        elif key in ("barge", "input_lang"):
            box = v.barge if key == "barge" else v.lang
            index = box.findData(str(value))
            if index >= 0:
                box.setCurrentIndex(index)
        else:
            raise ApiError(tr("Такой настройки нет."))

    @page_method("voice.ptt")
    def voice_ptt(self, down: bool) -> None:
        if down:
            self.w.voice.start_recording()
        else:
            self.w.voice.stop_recording()

    @page_method("voice.say")
    def voice_say(self, text: str, voice_id: str = "") -> None:
        if str(text).strip():
            self.w.voice._speak(str(text).strip()[:1000], str(voice_id) or None)

    @page_method("voice.mics", slow=True)
    def voice_mics(self) -> list[dict[str, Any]]:
        from assistant.voice.audio import list_input_devices_isolated

        devices, error = list_input_devices_isolated()
        if error and not devices:
            raise ApiError(error)
        return [{"index": d["index"], "name": d["name"]} for d in devices]

    @page_method("voice.mic")
    def voice_mic(self, index: int | None = None) -> None:
        from assistant.voice.config import AudioConfig

        self.app._voice = None
        self.app.voice_channel(AudioConfig(input_device=int(index)) if index is not None else None)

    # --- models ----------------------------------------------------------------

    @page_method("models")
    def models(self) -> dict[str, Any]:
        ps = self.app.providers
        chain = []
        for entry in ps.chain:
            p = entry.provider
            caps = getattr(p, "capabilities", None)
            status = str(entry.status)
            available = False
            if p is not None:
                try:
                    available = bool(p.is_available())
                except Exception:
                    available = False
            chain.append({
                "ref": entry.ref,
                "status": tr(KEY_STATUS.get(status, status) if available or status != "ready" else "недоступна"),
                "good": status == "ready" and available,
                "detail": tr("Добавьте {0}_API_KEY_1 в secrets.env", entry.ref.split(':')[0].upper()) if status == "no_keys"
                else redact(str((getattr(p, "last_error", "") if p is not None else "") or entry.detail or "")),
                "tools": bool(caps is not None and caps.supports_tools),
                "budget": getattr(caps, "input_budget", None) if caps is not None else None,
                "probe": self._probes.get(entry.ref, ""), "available": available,
            })
        keys = []
        for name, pool in ps.pools.items():
            keys.append({"provider": name, "keys": [
                {"label": k["label"], "fingerprint": k["fingerprint"],
                 "status": tr(KEY_STATUS.get(str(k["status"]), str(k["status"]))), "good": k["status"] == "ok",
                 "cooldown": k["cooldown_s"], "ok": k["successes"], "failed": k["failures"],
                 "requests": k["remaining_requests"], "tokens": k["remaining_tokens"],
                 "error": redact(str(k["last_error"] or ""))} for k in pool.snapshot()]})
        errors = self.app.events.history(limit=12, kinds=("api_error", "key_status", "stt_fallback",
                                                          "tts_fallback", "provider_switch"))
        return {"chain": chain, "keys": keys, "active": self.app.session.last_provider,
                "choice": self._model_choice(), "speech": self._speech(),
                "errors": [self._event(e) for e in reversed(errors)]}

    def _speech(self) -> list[dict[str, Any]]:
        cfg, channel = self.app.config, self.app._voice
        rows = []
        for kind, order in (("stt", cfg.stt.get("order", [])), ("tts", cfg.tts.get("order", []))):
            router = getattr(channel, kind, None) if channel is not None else None
            errors = getattr(router, "last_errors", {}) or {}
            for name in order:
                pool = self.app.providers.pools.get(name)
                good = pool.has_usable_key() if pool is not None else name == "pyttsx3"
                rows.append({"kind": kind, "name": name, "good": bool(good), "error": redact(errors.get(name, ""))})
        return rows

    @page_method("models.probe", slow=True)
    def models_probe(self) -> dict[str, str]:
        for entry in list(self.app.providers.chain):
            fn = getattr(entry.provider, "probe", None)
            if fn is None:
                continue
            try:
                ok, detail = fn()
                self._probes[entry.ref] = tr("отвечает") if ok else redact(str(detail))[:120]
            except Exception as exc:
                self._probes[entry.ref] = tr("ошибка {0}", type(exc).__name__)
        return dict(self._probes)

    @page_method("models.reset")
    def models_reset(self) -> None:
        self.w.providers._reset()

    # --- tools -------------------------------------------------------------------

    @page_method("tools")
    def tools(self) -> list[dict[str, Any]]:
        from assistant.tools.base import Tool, ToolPermission

        asks = {ToolPermission.SAFE: "", ToolPermission.LOW: "", ToolPermission.MEDIUM: "ask",
                ToolPermission.HIGH: "ask", ToolPermission.RESTRICTED: "off"}
        seen: set[int] = set()
        groups: dict[str, list[dict[str, Any]]] = {}
        for tool in sorted(self.app.registry.list_tools(), key=lambda t: t.name):
            if id(tool) in seen:
                continue
            seen.add(id(tool))
            mode = asks.get(tool.permission, "ask")
            if mode != "off" and type(tool).permission_for is not Tool.permission_for:
                mode = "depends"
            label = tr(TOOL_TEXT.get(tool.name, tool.name))
            groups.setdefault(tool.group, []).append({
                "name": tool.name, "label": label[:1].upper() + label[1:], "mode": mode,
                "description": tr(TOOL_NOTES.get(tool.name, tool.description))})
        return [{"group": g, "title": tr(GROUP_TEXT.get(g, g)), "tools": items} for g, items in groups.items()]

    # --- Telegram login (code and password go straight to Telethon, never logged) ---

    def _telegram(self) -> Any:
        service = self.app.telegram()
        if service is None:
            raise ApiError(tr("Telegram не подключён."))
        return service

    @page_method("telegram", slow=True)
    def telegram(self) -> dict[str, Any]:
        from assistant.ui_qt.pages.telegram_panel import STATUS_TEXT

        if self.app.telegram() is None:
            return {"status": "none", "text": tr("Telegram не подключён.")}
        service = self._telegram()
        status = service.status()
        me = str(service.me()) if status == "ready" else ""
        return {"status": status, "text": tr(STATUS_TEXT.get(status, status)), "me": me}

    @page_method("telegram.code", slow=True)
    def telegram_code(self, phone: str) -> None:
        self._telegram().request_code(str(phone).strip())

    @page_method("telegram.login", slow=True)
    def telegram_login(self, code: str) -> str:
        return str(self._telegram().submit_code(str(code).strip()) or "")

    @page_method("telegram.password", slow=True)
    def telegram_password(self, password: str) -> None:
        self._telegram().submit_password(str(password))

    @page_method("telegram.logout", slow=True)
    def telegram_logout(self) -> None:
        self._telegram().logout()

    # --- memory --------------------------------------------------------------------

    @page_method("memory")
    def memory(self, tab: str, query: str = "") -> dict[str, Any]:
        s, query = self.app.session, str(query).strip()
        if tab == "facts":
            rows = [{"id": e.entry_id, "type": e.memory_type.value, "content": e.content, "source": e.source,
                     "temporary": e.permanence is Permanence.TEMPORARY, "created": e.created_at.isoformat(),
                     "expires": e.expires_at.isoformat() if e.expires_at else "",
                     "type_text": tr(MEMORY_TYPES.get(e.memory_type.value, e.memory_type.value))}
                    for e in s.memory.search(query=query, limit=500)]
            types = [[t, tr(MEMORY_TYPES[t]).capitalize()] for t in MEMORY_CHOICE]
            return {"rows": rows, "types": types}
        if tab == "contacts":
            return {"rows": [{"id": c.id, "name": c.name, "app": c.app, "username": c.username, "note": c.note,
                              "source": c.source} for c in s.contacts.list()
                             if query.lower() in f"{c.name} {c.username} {c.note}".lower()]}
        if tab == "projects":
            return {"kinds": [[k, tr(NOTE_TITLES.get(k, k))] for k in NOTE_KINDS], "rows": [{
                "id": p.id, "name": p.name, "path": p.path, "description": p.description,
                "tech": ", ".join(p.technologies), "aliases": ", ".join(p.aliases), "updated": p.updated_at,
                "notes": [{"id": n.id, "kind": tr(NOTE_TITLES.get(n.kind, n.kind)), "content": n.content,
                           "done": n.status == "done"} for n in s.projects.notes(p.id)],
            } for p in s.projects.list() if query.lower() in f"{p.name} {p.description}".lower()]}
        if tab == "tasks":
            return {"rows": [{"id": t.id, "title": t.title, "status": t.status,
                              "status_text": tr(TASK_STATUS.get(t.status, t.status)), "next": t.next_action,
                              "done": len(t.done_steps), "total": len(t.steps), "updated": t.updated_at}
                             for t in s.tasks.list(limit=200) if query.lower() in t.title.lower()]}
        if tab == "checkpoints":
            return {"rows": [{"id": c.id, "created": c.created_at, "model": c.provider, "task": c.task_title,
                              "reason": tr(CHECKPOINT_REASON.get(c.reason, c.reason)),
                              "text": redact((tr("Сводка:\n") + c.summary + "\n\n" if c.summary else "")
                                             + c.render_handoff())}
                             for c in s.checkpoints.list(limit=60)]}
        raise ApiError(tr("Такого раздела нет."))

    @page_method("memory.task")
    def memory_task(self, task_id: str) -> dict[str, Any]:
        s = self.app.session
        t = s.tasks.get(str(task_id))
        if t is None:
            raise ApiError(tr("Задача не найдена."))
        return {"id": t.id, "title": t.title, "request": t.request[:1500], "status": t.status,
                "status_text": tr(TASK_STATUS.get(t.status, t.status)),
                "steps": [{"text": x.text, "status": x.status} for x in t.steps],
                "actions": [redact(a.short()) for a in s.journal.for_task(t.id)[-30:]]}

    @page_method("memory.save")
    def memory_save(self, tab: str, item: dict[str, Any]) -> None:
        s = self.app.session

        def text(key: str) -> str:
            return str(item.get(key) or "").strip()

        def many(key: str) -> list[str]:
            return [x.strip() for x in text(key).split(",") if x.strip()]

        ref = text("id")
        if tab == "facts":
            if not text("content"):
                raise ApiError(tr("Напишите, что запомнить."))
            temporary = bool(item.get("temporary"))
            days = min(365, max(1, int(item.get("days") or 7)))
            fields = {"memory_type": MemoryType(text("type") or "fact"),
                      "permanence": Permanence.TEMPORARY if temporary else Permanence.PERMANENT,
                      "expires_at": datetime.now(timezone.utc) + timedelta(days=days) if temporary else None}
            if ref:
                s.memory.update(ref, content=text("content"), **fields)
            else:
                s.memory.store(MemoryEntry(text("content"), fields.pop("memory_type"), source="user", **fields))
        elif tab == "contacts":
            if not text("name") or not text("username"):
                raise ApiError(tr("Нужны имя и ник."))
            if ref:
                s.contacts.update(ref, name=text("name"), app=text("app") or "telegram",
                                  username=text("username"), note=text("note"))
            else:
                s.contacts.add(text("name"), text("app") or "telegram", text("username"), text("note"))
        elif tab == "projects":
            if not text("name"):
                raise ApiError(tr("Нужно название проекта."))
            fields = {"path": text("path"), "description": text("description"), "technologies": many("tech"),
                      "aliases": many("aliases")}
            if ref:
                s.projects.update(ref, name=text("name"), **fields)
            else:
                s.projects.upsert(text("name"), **fields)
        elif tab == "note":
            if ref:
                s.projects.update_note(ref, status="done" if item.get("done") else "open")
            elif text("content"):
                kind = text("kind") if text("kind") in NOTE_KINDS else "note"
                s.projects.add_note(text("project"), kind, text("content"))
        else:
            raise ApiError(tr("Такого раздела нет."))

    @page_method("memory.delete")
    def memory_delete(self, tab: str, ref: str) -> None:
        s = self.app.session
        stores = {"facts": s.memory.delete, "contacts": s.contacts.delete, "projects": s.projects.delete,
                  "note": s.projects.delete_note, "tasks": s.tasks.delete}
        if tab not in stores:
            raise ApiError(tr("Такого раздела нет."))
        stores[tab](str(ref))

    # --- activity and logs -----------------------------------------------------------

    @staticmethod
    def _event(ev: Any) -> dict[str, Any]:
        message = str(ev.message)
        if ev.kind == "tool_call":
            label = tr(TOOL_TEXT.get(message, message))
            message = label[:1].upper() + label[1:]
        return {"kind": ev.kind, "title": ev.title, "message": redact(message), "at": ev.created_at}

    @page_method("activity")
    def activity(self, kind: str = "") -> dict[str, Any]:
        kinds = (str(kind),) if kind in KINDS else ()
        events = self.app.events.history(limit=300, kinds=kinds)
        task = self.app.session.current_task()
        return {"kinds": [[k, tr(v)] for k, v in KINDS.items()], "rows": [self._event(e) for e in reversed(events)],
                "task": {"title": task.title, "status": tr(TASK_STATUS.get(task.status, task.status)),
                         "next": task.next_action, "done": len(task.done_steps), "total": len(task.steps)}
                if task else None}

    @page_method("logs")
    def logs(self) -> dict[str, Any]:
        from assistant.ui_qt.pages.logs import tail

        return {"path": str(self.w.logs.path), "text": redact(tail(self.w.logs.path))}

    # --- settings ----------------------------------------------------------------------

    @page_method("settings")
    def settings(self) -> dict[str, Any]:
        from assistant.agent.style import ADDRESS, CUSTOM_LIMIT, LENGTHS, TONES
        from assistant.ui_qt.tray import autostart_enabled
        from assistant.voice.greetings import CUSTOM_CHARS, CUSTOM_MAX

        cfg, style = self.app.config, self.app.style
        known = list(cfg.chain)
        for provider in LLM_PROVIDERS:
            for model in cfg.provider(provider).get("models", {}):
                if f"{provider}:{model}" not in known:
                    known.append(f"{provider}:{model}")
        store = self.app.providers.secrets
        counts = store.summary()
        return {
            "chain": [{"ref": r, "on": r in cfg.chain} for r in known],
            "threshold": cfg.compaction_threshold, "keep": cfg.keep_recent_messages,
            "max_out": cfg.max_output_tokens,
            "confirm": str(cfg.raw.get("permissions", {}).get("confirm", "high")),
            "style": style.to_dict(), "custom_limit": CUSTOM_LIMIT,
            "greetings": {**self.app.greetings.to_dict(), "max": CUSTOM_MAX, "chars": CUSTOM_CHARS},
            "options": {"length": [[k, tr(v[0])] for k, v in LENGTHS.items()],
                        "tone": [[k, tr(v[0])] for k, v in TONES.items()],
                        "address": [[k, tr(v[0])] for k, v in ADDRESS.items()]},
            "autostart": autostart_enabled(),
            "overlay_scale": self.overlay_scale(), "live_text": self.w.voice.live_text.isChecked(),
            "keys": {"path": str(store.path), "found": store.file_exists,
                     "counts": [[n, counts.get(n.upper(), 0)] for n in ("NVIDIA", "Groq", "Cartesia", "Fish", "OpenRouter")]},
        }

    @page_method("settings.save")
    def settings_save(self, data: dict[str, Any]) -> None:
        from assistant.agent.style import CUSTOM_LIMIT, ReplyStyle
        from assistant.tools.permissions import policy_for

        known = {c["ref"] for c in self.settings()["chain"]}
        chain = [str(r) for r in data.get("chain", []) if r in known]
        if not chain:
            raise ApiError(tr("Оставьте включённой хотя бы одну модель."))
        confirm = "medium" if data.get("confirm") == "medium" else "high"
        save_user_overrides({
            "llm": {"chain": chain,
                    "compaction_threshold": round(min(0.9, max(0.5, float(data["threshold"]))), 2),
                    "keep_recent_messages": min(40, max(2, int(data["keep"]))),
                    "max_output_tokens": min(8192, max(256, int(data["max_out"])))},
            "permissions": {"confirm": confirm},
        })
        self.app.agent.permission_manager.policy = policy_for(confirm)
        self.app.config.raw.setdefault("permissions", {})["confirm"] = confirm
        style = {k: str(v) for k, v in dict(data.get("style") or {}).items()}
        style["custom"] = style.get("custom", "")[:CUSTOM_LIMIT]
        self.app.set_style(ReplyStyle.from_config(style))
        if isinstance(data.get("greetings"), dict):
            self.app.set_greetings(data["greetings"])

    @page_method("settings.greet", slow=True)
    def settings_greet(self) -> str:
        """Say one of the saved greetings now."""
        channel = self.app.voice_channel()
        if channel.is_speaking:
            channel.stop_speaking()
        made = self.app.greeter().sample()
        if made is None:
            raise ApiError(tr("Нет приветствия или голоса для него. Проверьте список и ключи."))
        channel.play_wav(made[1], block=False)
        return made[0]

    @page_method("settings.autostart")
    def settings_autostart(self, on: bool) -> bool:
        from assistant.ui_qt.tray import autostart_enabled, set_autostart

        set_autostart(bool(on))
        return autostart_enabled()

    @page_method("settings.keys")
    def settings_keys(self) -> None:
        folder = self.app.providers.secrets.path.parent
        if not folder.is_dir():
            raise ApiError(tr("Папки {0} нет. Создайте её и файл secrets.env.", folder))
        os.startfile(str(folder))  # type: ignore[attr-defined]  # Windows only

    # --- the guided connection (config/setup.py) -------------------------------------------

    @page_method("setup")
    def setup(self) -> dict[str, Any]:
        """What is connected and what is wrong in the keys file. Never a value."""
        from assistant.config import setup

        self.w.watch_keys()
        path = self.app.providers.secrets.path
        hints = setup.hints(path)
        services, filled = [], []
        for s in setup.SERVICES:
            said = [self._checked.get(st.key.fingerprint, "new") for st in self.app.providers.pool(s.id).states]
            state = next((x for x in ("ok", "limit", "new", "offline", "bad") if x in said), "empty")
            services.append({"id": s.id, "name": s.name, "site": s.site, "state": state, "hint": hints.get(s.id, "")})
            if said:
                filled.append(setup.line_name(s.id))
        filled += [n for n in setup.TELEGRAM if self.app.providers.secrets.get(n).strip()]
        seen = bool(self.app.config.raw.get("ui", {}).get("setup_seen"))
        return {"first": self.app.needs_key and not seen, "needs_key": self.app.needs_key, "services": services,
                "lines": list(setup.NAMES), "filled": filled, "file_hint": hints.get("file", ""),
                "telegram": {"site": setup.TELEGRAM_SITE, "hint": hints.get("telegram", ""),
                             "filled": setup.telegram_filled(path)}}

    @page_method("setup.file")
    def setup_file(self) -> None:
        """The keys file in Notepad, with a line ready for every key."""
        import subprocess

        from assistant.config import setup

        path = self.app.providers.secrets.path
        setup.prepare_file(path)
        subprocess.Popen(["notepad.exe", str(path)])  # noqa: S603, S607

    @page_method("setup.check", slow=True)
    def setup_check(self, service: str) -> None:
        from assistant.config import setup

        if service not in {s.id for s in setup.SERVICES}:
            raise ApiError(tr("Неизвестный сервис."))
        for state in self.app.providers.pool(service).states:
            if self._checked.get(state.key.fingerprint) != "ok":
                self._checked[state.key.fingerprint] = setup.check_key(service, state, self.app.providers)

    # --- the spare model on this computer (config/local_model.py) ---------------------------

    def _ollama_url(self) -> str:
        return str(self.app.config.provider("ollama").get("base_url", "http://127.0.0.1:11434")).rstrip("/")

    def _local_ref(self) -> str:
        """The model of Ollama in the chain, "" if the user switched it off."""
        return next((r.partition(":")[2] for r in self.app.config.chain if r.startswith("ollama:")), "")

    @page_method("local", slow=True)
    def local(self) -> dict[str, Any]:
        """weak | absent | stopped | empty | pulling | ready, and what fits this computer."""
        from assistant.config import local_model as lm

        pc = lm.computer()
        have, used = lm.models(self._ollama_url()), self._local_ref()
        best = lm.recommend(pc)
        if self._pull["on"]:
            state = "pulling"
        elif have and used.lower() in have:
            state = "ready"
        elif best is None:
            state = "weak"
        elif have is None:
            state = "absent" if lm.program() is None else "stopped"
        else:
            state = "empty"
        return {"state": state, "model": used if state == "ready" else best.id if best else "",
                "size": best.size if best else 0, "ram": round(pc.ram), "vram": round(pc.vram), "site": lm.SITE,
                "room": best is None or pc.free > best.size + (5 if state == "absent" else 1),
                "percent": self._pull["percent"], "error": self._pull["error"]}

    @page_method("local.start", slow=True)
    def local_start(self) -> None:
        from assistant.config import local_model as lm

        if not lm.start(self._ollama_url()):
            raise ApiError(tr("Ollama не запустилась. Откройте её из меню «Пуск»."))

    @page_method("local.install", slow=True)
    def local_install(self) -> None:
        """Download the model that fits and put it at the end of the chain."""
        from assistant.config import local_model as lm

        best = lm.recommend(lm.computer())
        if best is None or self._pull["on"]:
            return
        stop = threading.Event()
        self._pull.update(on=True, percent=0, error="", stop=stop)
        try:
            if best.id in (lm.models(self._ollama_url()) or []) or lm.pull(
                    self._ollama_url(), best, lambda p: self._pull.update(percent=p), stop):
                self.app.use_local_model(best.id)
        except Exception as exc:
            logger.warning("model download failed: %s", exc)
            self._pull["error"] = tr("Загрузка прервалась. Проверьте интернет и нажмите ещё раз: она продолжится с того же места.")
        finally:
            self._pull["on"] = False

    @page_method("local.stop")
    def local_stop(self) -> None:
        self._pull["stop"].set()

    # --- what is offered on Home, never urgent ------------------------------------------

    @page_method("offers", slow=True)
    def offers(self) -> list[str]:
        """"telegram" and "local" while they are not connected and not put off."""
        if self.app.needs_key:
            return []  # the key comes first
        later = list(self.app.config.raw.get("ui", {}).get("later", []))
        out = []
        service = self.app.telegram()
        if "telegram" not in later and service is not None and service.signed_out():
            out.append("telegram")
        if "local" not in later and self.local()["state"] not in ("ready", "weak"):
            out.append("local")
        return out

    @page_method("offers.later")
    def offers_later(self, name: str) -> None:
        ui = self.app.config.raw.setdefault("ui", {})
        later = sorted({*ui.get("later", []), str(name)} & {"telegram", "local"})
        ui["later"] = later
        save_user_overrides({"ui": {"later": later}})

    @page_method("setup.done")
    def setup_done(self) -> None:
        self.app.config.raw.setdefault("ui", {})["setup_seen"] = True
        save_user_overrides({"ui": {"setup_seen": True}})

    # --- appearance --------------------------------------------------------------------

    @page_method("window.away")
    def window_away(self) -> None:
        """The page has drawn what must stay in the closed window."""
        self.w.page_is_away()

    @page_method("look")
    def look(self) -> dict[str, Any]:
        look = self.w.ui.look
        return {**look.to_page(),
                "styles": [[k, theme.label(s.name), theme.label(s.note),
                            {"image": s.image, "font": s.font, "paper": theme.BASES[s.base].paper,
                             "ink": theme.BASES[s.base].ink}] for k, s in theme.STYLES.items()],
                "bases": [[k, theme.label(theme.BASES[k].name), *theme.BASES[k][1:]] for k in theme.STYLES[look.style].bases],
                "accents": [[tr(n), c] for n, c in theme.ACCENTS.items()],
                "fonts": [[k, tr(n), tr(note)] for k, (n, note) in theme.FONT_SETS.items()],
                "patterns": [[k, tr(n)] for k, n in theme.PATTERNS.items()],
                "light_names": [[k, tr(n)] for k, (n, _c) in theme.LIGHTS.items()],
                "files": packs.page_files()}

    @page_method("look.set")
    def look_set(self, patch: dict[str, Any]) -> dict[str, Any]:
        self.w.ui.set_look(dict(patch or {}))
        return self.look()

    @page_method("look.reset")
    def look_reset(self) -> dict[str, Any]:
        self.w.ui.reset_look()
        return self.look()
