"""Application bootstrap shared by every front end (GUI, run.py modes).

Builds, in order: settings/logging -> database -> event bus -> session
(memory layers) -> provider chain (NVIDIA, Groq, OpenRouter free, Ollama)
-> tool registry -> AgentCore. Secrets are read from
``~/.config/jarvis/secrets.env`` by :mod:`assistant.config.secrets`; this
module never sees key values.
"""
from __future__ import annotations

import importlib
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from assistant.agent.core import AgentConfig, AgentCore
from assistant.agent.session import Session
from assistant.agent.style import MANNERS, ReplyStyle
from assistant.config.providers import JarvisConfig, deep_merge, load_config, save_user_overrides
from assistant.config.settings import load_settings
from assistant.core.events import EventBus
from assistant.i18n import LANGUAGES, set_language, tr
from assistant.llm.base import Message
from assistant.llm.factory import ProviderSet, build_providers
from assistant.memory.database import Database
from assistant.tools.registry import ToolRegistry

if TYPE_CHECKING:  # the voice package is loaded when it is needed
    from assistant.voice.greetings import Greeter, Greetings, Manner

logger = logging.getLogger(__name__)

PERSONA = (
    "Ты — Jarvis, голосовой и текстовый ассистент на компьютере пользователя (Windows). "
    "Работаешь через инструменты; не выдумывай результаты действий — если инструмент не вызывался "
    "или вернул ошибку, так и скажи."
)

MEMORY_POLICY = (
    "ПАМЯТЬ. Сохраняй через memory_remember только устойчивое: предпочтения, постоянные инструкции "
    "(«всегда отвечай кратко»), интересы, стиль общения, важные факты о пользователе. "
    "Не сохраняй обычные реплики, разовые вопросы и секреты (пароли, ключи, коды). "
    "Временное (на день-неделю) сохраняй с permanence='temporary'. "
    "Если деталей из ранней части разговора не хватает — conversation_search."
)

SAFETY_POLICY = (
    "БЕЗОПАСНОСТЬ. Удаление, перезапись, отправка сообщений, установка программ, git push, "
    "закрытие приложений с несохранёнными данными выполняются только через инструменты, "
    "которые запрашивают подтверждение у пользователя. Не повторяй действие, которое уже выполнено "
    "(см. журнал/состояние задачи). Не отправляй содержимое личных файлов без необходимости."
)


DESKTOP_POLICY = (
    "КОМПЬЮТЕР. Управляешь этим компьютером: приложения и окна, Chrome, файлы, Git Bash, VS Code, проекты, "
    "Claude Code, Telegram, музыка, система. В запросе перечислены только инструменты по его теме: если нужного нет, "
    "вызови more_tools с подходящей группой, а не говори, что не умеешь. Цепочки действий выполняй сам по шагам, не "
    "переспрашивая каждый. «Напомни через 10 минут …», «поставь таймер», «разбуди в 7» — reminder; погода — "
    "weather (город пользователя подставится сам). Не спрашивай то, что уже есть в памяти или в разговоре."
)


_KNOWN_FOLDERS = {  # Windows known-folder ids
    "Рабочий стол": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "Документы": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "Загрузки": "{374DE290-123F-4565-9164-39C4925E467B}",
}


def known_folders() -> dict[str, str]:
    """{"Рабочий стол": "C:\\Users\\…\\OneDrive\\Рабочий стол"}: the real paths (OneDrive moves them)."""
    import sys

    if sys.platform != "win32":
        return {}
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        out = {}
        for name, guid in _KNOWN_FOLDERS.items():
            raw = uuid.UUID(guid).bytes_le
            path = ctypes.c_wchar_p()
            fid = (ctypes.c_byte * 16).from_buffer_copy(raw)
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, wintypes.HANDLE(0),
                                                          ctypes.byref(path)) == 0:
                out[name] = str(path.value)
                ctypes.windll.ole32.CoTaskMemFree(path)
        return out
    except Exception:
        return {}


def user_folders() -> str:
    """The line about the user's folders for the prompt."""
    out = [f"{tr(name)} = {path}" for name, path in known_folders().items()]
    return (tr("ПАПКИ ПОЛЬЗОВАТЕЛЯ: ") + "; ".join(out) + ".") if out else ""


def reply_style(raw: dict[str, Any] | None, interface: str = "") -> ReplyStyle:
    """The saved style; an interface style with a manner of its own has its own tone and address."""
    raw = dict(raw or {})
    if interface in MANNERS:
        raw.update(MANNERS[interface])
        raw.update(dict(raw.get("by_style") or {}).get(interface) or {})
    return ReplyStyle.from_config(raw)


def system_prompt(lang: str = "ru", style: ReplyStyle | None = None) -> str:
    base = " ".join(filter(None, (tr(PERSONA), tr(MEMORY_POLICY), tr(SAFETY_POLICY), tr(DESKTOP_POLICY),
                                  (style or ReplyStyle()).prompt())))
    if (lang or "ru").lower().startswith("ru"):
        return (
            base
            + tr(" ЯЗЫК ОТВЕТА: отвечай на русском, даже если результаты инструментов на другом языке. "
               "Имена собственные и аббревиатуры (Windows, Git, VS Code) оставляй как есть.")
        )
    if lang.lower().startswith("es"):
        return (
            base
            + " IDIOMA DE LA RESPUESTA: responde en español de España, aunque los resultados de las herramientas o la "
            "memoria estén en otro idioma; si el usuario escribe en otro idioma, contéstale en el suyo. Lo que guardes "
            "en la memoria, escríbelo en español. Deja como están los nombres propios y las siglas (Windows, Git, VS Code)."
        )
    return base + " Always answer in the language the user writes in."


@dataclass
class App:
    """Everything a front end needs; owned for the process lifetime."""

    agent: AgentCore
    session: Session
    events: EventBus
    providers: ProviderSet
    db: Database
    registry: ToolRegistry
    config: JarvisConfig
    lang: str = "ru"
    style: ReplyStyle = field(default_factory=ReplyStyle)
    _voice: Any = field(default=None, repr=False)
    _greeter: Greeter | None = field(default=None, repr=False)
    #: The style of the interface and the voices it brings (ui_web/packs.py).
    _style_voice: tuple[str, dict[str, str]] = field(default_factory=lambda: ("", {}), repr=False)

    def __post_init__(self) -> None:
        # Telegram voice messages play through the voice channel (built on demand).
        player = self.registry.get("telegram_play")
        if player is not None:
            player.channel_factory = self.voice_channel
        screen = self.registry.get("screen_look")
        if screen is not None:
            screen.vision.providers = self.providers
            vision = self.config.raw.get("vision") or {}
            screen.vision.chain = tuple(vision.get("chain") or screen.vision.chain)
            screen.vision.text_chain = tuple(vision.get("text_chain") or screen.vision.text_chain)
            from assistant.tools.screen import quick_call

            self.agent.shortcut = lambda text: quick_call(text, screen.advice())
        hands = self.registry.get("screen_do")
        if hands is not None:
            hands.vision.providers = self.providers
            hands.request_text = lambda: self.agent.current_request
            hands.confirm = self._confirm_step
        weather = self.registry.get("weather")
        if weather is not None and not weather.default_city:
            weather.default_city = str((self.config.raw.get("weather") or {}).get("city") or "")
        self._scheduler: Any = None
        self._keys_saved = self._keys_stamp()

    def _keys_stamp(self) -> int:
        try:
            return self.providers.secrets.path.stat().st_mtime_ns
        except OSError:
            return 0

    def keys_changed(self) -> bool:
        """Was the keys file saved since the last look? Then its keys are in use from now on."""
        stamp = self._keys_stamp()
        if stamp == self._keys_saved:
            return False
        self._keys_saved = stamp
        return self.reload_keys()

    def _confirm_step(self, tool: str, details: dict[str, Any], question: str) -> bool:
        """A question in the middle of a tool: the same dialog or voice question as before a tool."""
        from assistant.tools.base import ToolPermission
        from assistant.tools.permissions import PermissionRequest

        return self.agent.permission_manager.process_confirmation(PermissionRequest(
            tool, ToolPermission.HIGH, details, question, spoken=question))

    def start_reminders(self, show: Callable[[str], None] | None = None) -> Any:
        """Fire due reminders: spoken (unless «не беспокоить») and shown via ``show`` (tray)."""
        from assistant.tools.reminders import Scheduler, announcement
        from assistant.tools.system import QUIET

        tool = self.registry.get("reminder")
        if tool is None or self._scheduler is not None:
            return self._scheduler

        def notify(reminder: Any, late: bool) -> None:
            text = announcement(reminder, late)
            self.events.publish("reminder", text, {"id": reminder.id})
            if show is not None:
                show(text)
            if not QUIET.on:
                try:
                    from assistant.voice.cues import play_cue

                    play_cue("listen")
                    self.voice_channel().speak(text, block=False)
                except Exception:
                    logger.warning("reminder could not be spoken", exc_info=True)

        self._scheduler = Scheduler(tool.store, notify)
        self._scheduler.start()
        return self._scheduler

    # --- model, language, voice (Home page and Chat header) ------------------

    def model_options(self) -> list[str]:
        """Models of the chain that can answer now, in chain order."""
        return [e.provider.name for e in self.providers.chain if e.provider is not None and e.status == "ready"]

    def reload_keys(self) -> bool:
        """The keys file was saved: use what is in it now, without a restart."""
        if not self.providers.refresh():
            return False
        self._use_chain()
        self._refresh_greetings()
        return True

    def _use_chain(self) -> None:
        self.agent.router.replace_providers(self.providers.llm_providers)
        self.select_model(self.model_choice or str(self.config.raw.get("app", {}).get("model") or ""), save=False)

    def use_local_model(self, model: str) -> None:
        """The model of Ollama that answers when no cloud model can: the last of the chain."""
        before = list(self.config.chain)
        chain = [*(r for r in before if not r.startswith("ollama:")), f"ollama:{model}"]
        if chain != before:
            self.config.raw.setdefault("llm", {})["chain"] = chain
            save_user_overrides({"llm": {"chain": chain}})
        self.providers.rebuild()
        for provider in self.providers.llm_providers:
            if provider.name == f"ollama:{model}":
                provider._avail_cache = None  # type: ignore[attr-defined]  # it was not there a moment ago
        self._use_chain()

    @property
    def needs_key(self) -> bool:
        """No key of a cloud model: Jarvis cannot answer yet."""
        from assistant.config.setup import THINKERS

        pools = self.providers.pools
        return not any(name in pools and pools[name].has_keys for name in THINKERS)

    @property
    def model_choice(self) -> str:
        """The model put first by the user; "" = automatic (chain order)."""
        return getattr(self, "_model_choice", "")

    def select_model(self, ref: str, *, save: bool = True) -> str:
        """Put ``ref`` first in the router (the rest stay as fallback); "" restores the chain order."""
        cfg = getattr(self.agent.router, "_config", None)
        order = [e.provider.name for e in self.providers.chain if e.provider is not None]
        if cfg is None or not order:
            return ""
        ref = ref if ref in order else ""
        first = ref or order[0]
        cfg.primary_provider = first
        cfg.fallback_providers = [n for n in order if n != first]
        self._model_choice = ref
        self.agent.auto_route = not ref  # a model picked by hand always goes first
        self.config.raw.setdefault("app", {})["model"] = ref
        if save:
            save_user_overrides({"app": {"model": ref}})
        self.events.publish("model", tr("Основная модель: {0}", ref or tr("авто (по цепочке)")), {"model": ref})
        return ref

    def set_language(self, lang: str, *, save: bool = True) -> None:
        """Language of the interface, answers, speech and the wake word model."""
        if lang not in dict(LANGUAGES) or lang == self.lang:
            return
        self.lang = lang
        set_language(lang)
        prompt = system_prompt(self.lang, self.style)
        self.session.system_prompt = prompt
        config = getattr(self.agent, "_config", None)
        if config is not None:
            config.system_prompt = prompt
        self.config.raw.setdefault("app", {})["lang"] = lang
        speech = getattr(self._voice, "speech", None)
        if speech is not None:
            speech.language = lang
        search = self.registry.get("web_search")
        if search is not None and hasattr(search, "_language"):
            search._language = lang
        self._refresh_greetings()
        if save:
            save_user_overrides({"app": {"lang": lang}})
        self.events.publish("language", tr("Язык ответов: {0}", lang), {"lang": lang})

    def voice_for(self, lang: str | None = None) -> str:
        """The chosen voice: «fish:<id>» or an id of Cartesia. A style may have a voice of its own."""
        tts, lang = self.config.tts, lang or self.lang
        style, own = self._style_voice
        if own.get(lang):
            chosen = dict(tts.get("by_style", {}) or {}).get(style, {})
            return str(chosen.get(lang) or own[lang])
        voices = dict(tts.get("cartesia", {}).get("voices", {}) or {})
        return str(dict(tts.get("choice", {}) or {}).get(lang) or voices.get(lang) or "")

    def set_voice(self, voice_id: str, lang: str | None = None, *, save: bool = True) -> None:
        """Jarvis' voice for ``lang`` (applies to the next phrase)."""
        lang = lang or self.lang
        if not voice_id:
            return
        if self._style_voice[1].get(lang):  # the other styles keep theirs
            change: dict[str, Any] = {"by_style": {self._style_voice[0]: {lang: voice_id}}}
        elif voice_id.startswith("fish:"):  # the voice of Cartesia stays as the spare one
            change = {"choice": {lang: voice_id}}
        else:
            change = {"choice": {lang: ""}, "cartesia": {"voices": {lang: voice_id}}}
        if save:
            save_user_overrides({"tts": change})
        self.config.raw["tts"] = deep_merge(self.config.raw.get("tts", {}), change)
        self._apply_voices()
        self._refresh_greetings()

    def use_style_voice(self, style: str, voices: dict[str, str]) -> None:
        """The interface changed its style; ``voices``: the ones the style brings, per language."""
        before = self._style_voice[0]
        self._style_voice = (style, dict(voices))
        self._apply_voices()
        if style != before and (style in MANNERS or before in MANNERS):
            self._speak_as(reply_style(self.config.raw.get("style"), style))
        self._refresh_greetings()

    def _apply_voices(self) -> None:
        tts = getattr(self._voice, "tts", None)
        if tts is not None and hasattr(tts, "set_voice"):
            for lang in ("ru", "en", "uk", "es"):
                tts.set_voice(self.voice_for(lang), lang)

    # --- greetings (voice/greetings.py) ----------------------------------------

    @property
    def greetings(self) -> Greetings:
        from assistant.voice.greetings import Greetings

        return Greetings.from_config(self.config.raw.get("greetings"))

    def set_greetings(self, value: dict[str, Any]) -> None:
        from assistant.voice.greetings import Greetings

        new = Greetings.from_config(value)
        if new != self.greetings:
            self.config.raw["greetings"] = new.to_dict()
            save_user_overrides({"greetings": new.to_dict()})
            self._refresh_greetings()

    def greeter(self) -> Greeter:
        if self._greeter is None:
            from assistant.voice.greetings import Greeter
            from assistant.voice.speech_text import normalize_for_speech

            tts = self.voice_channel().tts

            def record(text: str, voice: str, lang: str) -> bytes | None:
                as_voice = getattr(tts, "synthesize_as", None)
                return as_voice(normalize_for_speech(text), voice, lang) if as_voice is not None else None

            self._greeter = Greeter(record, self._manner, lambda: self.greetings,
                                    load_settings().data_dir / "cache" / "greetings")
        return self._greeter

    def _manner(self) -> Manner:
        from assistant.ui_web import packs
        from assistant.voice.greetings import Manner

        style = self._style_voice[0]
        return Manner(self.style.tone, self.style.address, self.style.sir == "yes", style,
                      packs.greetings_of(style, self.lang), self.voice_for(), self.lang)

    def _refresh_greetings(self) -> None:
        if self._greeter is not None:
            self._greeter.refresh()

    def set_style(self, style: ReplyStyle, *, save: bool = True) -> None:
        """New reply style: applies from the next answer, saved to jarvis.toml."""
        self._speak_as(style.normalized())
        change: dict[str, Any] = self.style.to_dict()
        interface = self._style_voice[0]
        if interface in MANNERS:  # this style of the interface has a manner of its own, the others keep theirs
            change["by_style"] = {interface: {k: change.pop(k) for k in MANNERS[interface]}}
        self.config.raw["style"] = deep_merge(dict(self.config.raw.get("style", {}) or {}), change)
        if save:
            save_user_overrides({"style": change})
        self._refresh_greetings()
        self.events.publish("style", tr("Стиль ответов изменён"), self.style.to_dict())

    def _speak_as(self, style: ReplyStyle) -> None:
        self.style = style
        prompt = system_prompt(self.lang, self.style)
        self.session.system_prompt = prompt
        config = getattr(self.agent, "_config", None)
        if config is not None:
            config.system_prompt = prompt

    def voice_channel(self, audio_config: Any = None) -> Any:
        """Lazily build the voice channel (STT/TTS chains share the key pools)."""
        if self._voice is None:
            from assistant.voice import SpeechConfig, create_voice_channel

            self._voice = create_voice_channel(
                providers=self.providers,
                config=SpeechConfig(language=self.lang),
                audio_config=audio_config,
                on_event=self.events.callback(),
            )
            self._apply_voices()
        return self._voice

    def wake_phrases(self) -> tuple[str, ...]:
        """Words for the offline recognizer: it knows only the words of its own language."""
        said = tuple(str(x).lower() for x in self.config.voice.get("wake_phrases", ["джарвис"]))
        if self.lang == "es":
            return tuple(w for w in said if not re.search(r"[а-яё]", w)) or ("jarvis",)
        return said

    def wake_config(self) -> Any:
        """WakeConfig from ``[voice]`` (engines, phrases, thresholds, microphone)."""
        from assistant.voice.wakeword import WakeConfig

        v = self.config.voice
        cfg = getattr(getattr(self._voice, "audio", None), "_config", None) if self._voice else None
        return WakeConfig(
            model=str(v.get("wake_word", "hey_jarvis")),
            threshold=float(v.get("wake_threshold", 0.5)),
            end_silence_ms=int(v.get("end_silence_ms", 900)),
            input_device=getattr(cfg, "input_device", None),
            engines=tuple(v.get("wake_engines", ["vosk", "openwakeword"])),
            phrases=self.wake_phrases(),
            language=self.lang,
            wake_enabled=bool(v.get("wake_enabled", True)),
            barge_in=str(v.get("barge_in", "auto")),
            barge_in_min_ms=int(v.get("barge_in_min_ms", 320)),
            live_text=bool(v.get("live_text", True)),
            # «Джарвис» and then silence: stop listening after the same 4 s.
            start_timeout_s=float(v.get("continuation_s", 4)),
        )

    def hands_free(self, wake_enabled: bool | None = None, **callbacks: Any) -> Any:
        """Voice loop («Джарвис» / "Hey Jarvis" / hotkey) sharing the agent and voice channel."""
        from assistant.voice.hands_free import HandsFreeLoop
        from assistant.voice.wakeword import WakeWordListener

        v = self.config.voice
        channel = self.voice_channel()
        wake = self.wake_config()
        if wake_enabled is not None:
            wake.wake_enabled = wake_enabled
        loop = HandsFreeLoop(self.agent, channel, WakeWordListener(wake),
                             continuation_s=float(v.get("continuation_s", 4)),
                             # Whisper detects the language itself (ru/uk/en/es mixed use).
                             language=None, cues=bool(v.get("cues", True)),
                             wake_phrases=wake.phrases, **callbacks)
        loop.greet = self.greeter().greet
        self.greeter().warm()
        # Voice messages are recorded by the loop's listener (it owns the mic).
        recorder = getattr(self.registry.get("telegram_voice_record"), "recorder", None)
        if recorder is not None:
            recorder.loop = loop
        return loop

    def telegram(self) -> Any:
        """The Telethon service behind the Telegram tools (None if not registered)."""
        tool = self.registry.get("telegram_send")
        resolver = getattr(tool, "resolver", None)
        return getattr(resolver, "service", None)

    def close(self) -> None:
        if self._scheduler is not None:
            try:
                self._scheduler.stop()
            except Exception:
                logger.debug("reminder scheduler stop failed", exc_info=True)
        service = self.telegram()
        if service is not None:
            try:
                service.shutdown()
            except Exception:
                logger.debug("telegram shutdown failed", exc_info=True)
        try:
            self.agent.cancel()
        except Exception:
            pass
        try:
            self.db.close()
        except Exception:
            logger.debug("db close failed", exc_info=True)


def register_tools(registry: ToolRegistry, session: Session, *, lang: str = "ru",
                   system_tools: bool = True) -> None:
    """All tool groups into one registry (a fresh one per App: no global state)."""
    from assistant.tools.builtins import register_builtins
    from assistant.tools.filesystem import register_filesystem_tools
    from assistant.tools.internet import register_internet_tools
    from assistant.tools.memory_tools import register_memory_tools

    register_builtins(registry)
    register_filesystem_tools(registry)
    register_internet_tools(registry, language=lang)
    register_memory_tools(registry, session)
    for module, func in TOOL_GROUPS:
        if not system_tools and module not in SAFE_GROUPS:
            continue
        try:
            loader = getattr(importlib.import_module(module), func)
            loader(registry, session)
        except Exception as exc:  # one broken group must not disable the rest
            logger.warning("tool group %s not registered: %s", module, exc)
    from assistant.tools.more_tools import MoreToolsTool

    registry.register(MoreToolsTool(registry))


#: Desktop tool groups: (module, register function(registry, session)).
TOOL_GROUPS: tuple[tuple[str, str], ...] = (
    ("assistant.tools.monitor", "register_monitor_tools"),
    ("assistant.tools.apps", "register_app_tools"),
    ("assistant.tools.browser", "register_browser_tools"),
    ("assistant.tools.terminal", "register_terminal_tools"),
    ("assistant.tools.dev", "register_dev_tools"),
    ("assistant.tools.messaging", "register_messaging_tools"),
    ("assistant.tools.media", "register_media_tools"),
    ("assistant.tools.clipboard", "register_clipboard_tools"),
    ("assistant.tools.webchat", "register_webchat_tools"),
    ("assistant.tools.reminders", "register_reminder_tools"),
    ("assistant.tools.weather", "register_weather_tools"),
    ("assistant.tools.filefind", "register_filefind_tools"),
    ("assistant.tools.system", "register_system_tools"),
    ("assistant.tools.screen", "register_screen_tools"),
    ("assistant.tools.sharex", "register_sharex_tools"),
    ("assistant.tools.powertoys", "register_powertoys_tools"),
    ("assistant.tools.localsend", "register_localsend_tools"),
    ("assistant.tools.sweech", "register_sweech_tools"),
)
#: Read-only groups that stay on with ``system_tools=False``.
SAFE_GROUPS = {"assistant.tools.monitor", "assistant.tools.reminders", "assistant.tools.weather",
               "assistant.tools.filefind"}


def migrate_legacy_chats(session: Session, chats_dir: Path) -> int:
    """Import old GUI chats (data/chats/*.json) into the conversation store once.

    The JSON files are left untouched; imported ids are recorded in
    ``.imported`` next to them so the import is idempotent.
    """
    if not chats_dir.is_dir():
        return 0
    marker = chats_dir / ".imported"
    done: set[str] = set()
    if marker.exists():
        done = {line.strip() for line in marker.read_text(encoding="utf-8").splitlines() if line.strip()}
    imported: list[str] = []
    for path in sorted(chats_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        chat_id = str(data.get("chat_id") or path.stem)
        if chat_id in done:
            continue
        messages = [m for m in data.get("messages") or [] if isinstance(m, dict)]
        if messages:
            cid = session.conversations.create(title=str(data.get("title") or "")[:80])
            for m in messages:
                role = "assistant" if str(m.get("role")) in ("assistant", "bot", "jarvis") else "user"
                text = str(m.get("text") or m.get("content") or "")
                if text:
                    session.conversations.append(cid, Message(role=role, content=text))
            _keep_legacy_time(session, cid, str(data.get("created_at") or ""))
        imported.append(chat_id)
    if imported:
        with marker.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(imported) + "\n")
        session.events.publish("info", tr("Импортировано старых чатов: {0}", len(imported)), {"count": len(imported)})
    return len(imported)


def _keep_legacy_time(session: Session, conversation_id: str, created_at: str) -> None:
    """Imported chats keep their original date instead of the import time."""
    if not created_at:
        return
    db = session.db
    db.execute("UPDATE conversations SET created_at=?, updated_at=? WHERE id=?",
               (created_at, created_at, conversation_id))
    db.execute("UPDATE messages SET created_at=? WHERE conversation_id=?", (created_at, conversation_id))
    db.commit()


def build_app(*, lang: str = "ru", system_tools: bool = True, prefer: str = "",
              db_path: Path | str | None = None, config: JarvisConfig | None = None,
              on_switch: Callable[[str, str], None] | None = None,
              migrate_chats: bool = True) -> App:
    """Wire the whole assistant. Cheap: no network calls happen here."""
    set_language(lang)  # before anything builds a text
    settings = load_settings()
    path = Path(db_path) if db_path else settings.database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    db = Database(path)
    events = EventBus(db)
    cfg = config or load_config()
    style = ReplyStyle.from_config(cfg.raw.get("style"))
    session = Session.open(db, events, system_prompt=system_prompt(lang, style))
    providers = build_providers(cfg, on_event=events.callback())
    router = providers.build_router()
    if prefer:
        _prefer(router, prefer)
    registry = ToolRegistry()
    register_tools(registry, session, lang=lang, system_tools=system_tools)
    agent = AgentCore(
        router,
        registry=registry,
        session=session,
        on_provider_switch=on_switch,
        config=AgentConfig(
            max_tool_rounds=8,
            system_prompt=system_prompt(lang, style),
            compaction_threshold=cfg.compaction_threshold,
            keep_recent_messages=cfg.keep_recent_messages,
            fast_chain=tuple(cfg.fast_chain),
            hedge_after_s=cfg.hedge_after_s,
        ),
    )
    from assistant.tools.permissions import policy_for

    agent.permission_manager.policy = policy_for(str(cfg.raw.get("permissions", {}).get("confirm", "high")))
    if migrate_chats:
        try:
            migrate_legacy_chats(session, settings.data_dir / "chats")
        except Exception:
            logger.warning("legacy chat import failed", exc_info=True)
    app = App(agent=agent, session=session, events=events, providers=providers, db=db,
              registry=registry, config=cfg, lang=lang, style=style)
    from assistant.tools.style_tool import ReplyStyleTool

    registry.register(ReplyStyleTool(lambda: app.style, app.set_style))
    chosen = str(cfg.raw.get("app", {}).get("model") or "")
    if chosen and not prefer:
        app.select_model(chosen, save=False)
    return app


def _prefer(router: Any, prefer: str) -> None:
    """Move the first provider matching ``prefer`` (full name or prefix) to the front."""
    cfg = getattr(router, "config", None) or getattr(router, "_config", None)
    if cfg is None:
        return
    names = [cfg.primary_provider, *cfg.fallback_providers]
    chosen = next((n for n in names if n == prefer), None) or next(
        (n for n in names if n.startswith(f"{prefer}:")), None)
    if chosen and chosen != cfg.primary_provider:
        rest = [n for n in names if n != chosen and n]
        cfg.primary_provider = chosen
        cfg.fallback_providers = rest
