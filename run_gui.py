#!/usr/bin/env python3
"""
Jarvis - точка входа.

Режимы запуска:
    python run.py                     # окно приложения (PySide6)
    python run.py --mode text         # текстовый режим для отладки
    python run.py --voice             # голосовой цикл в консоли (отладка)
    python run.py --once "сколько сейчас времени?"
    python run.py --transcribe file.wav   # проверка распознавания без микрофона

Ключи API читаются только из ~/.config/jarvis/secrets.env
(NVIDIA_API_KEY_1, GROQ_API_KEY_1, CARTESIA_API_KEY_1, OPENROUTER_API_KEY_1 ...).
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))


def _force_utf8_console() -> None:
    """Make stdout/stderr UTF-8 so Russian text prints correctly on Windows."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


from assistant.agent.core import AgentCore  # noqa: E402

try:
    from assistant.voice import SpeechConfig, create_voice_channel  # noqa: E402

    VOICE_AVAILABLE = True
except Exception:  # pragma: no cover - depends on the environment
    SpeechConfig = None  # type: ignore[assignment,misc]
    create_voice_channel = None  # type: ignore[assignment]
    VOICE_AVAILABLE = False

_APP = None  # the App built by create_agent (voice mode reuses its key pools)


def _print_chain(app) -> None:  # type: ignore[no-untyped-def]
    for entry in app.providers.chain:
        mark = "+" if entry.status == "ready" else "!"
        detail = f" - {entry.detail}" if entry.detail and entry.status != "ready" else ""
        print(f"[{mark}] {entry.ref}: {entry.status}{detail}")
    for name, pool in app.providers.pools.items():
        print(f"    {name.upper()}: ключей {len(pool.snapshot())}")


def create_agent(
    model: str | None = None,
    num_ctx: int | None = None,
    use_memory: bool = True,
    use_system_tools: bool = True,
    lang: str = "ru",
    prefer: str = "",
) -> AgentCore:
    """Build the assistant through :func:`assistant.app.build_app`.

    ``model``/``num_ctx`` override the local Ollama fallback model.
    ``use_memory`` is kept for CLI compatibility: memory is part of the
    session and cannot be disabled without losing task state.
    """
    global _APP
    from assistant.app import build_app
    from assistant.config.providers import load_config

    config = load_config()
    model = model or os.environ.get("OLLAMA_MODEL") or None
    if num_ctx is None and os.environ.get("OLLAMA_NUM_CTX", "").isdigit():
        num_ctx = int(os.environ["OLLAMA_NUM_CTX"])
    if model or num_ctx:
        chain = config.chain
        local = next((ref for ref in chain if ref.startswith("ollama:")), "ollama:qwen3:4b")
        name = model or local.partition(":")[2]
        models = config.raw.setdefault("providers", {}).setdefault("ollama", {}).setdefault("models", {})
        section = models.setdefault(name, {"tools": True})
        if num_ctx:
            section["context_window"] = section["max_input_tokens"] = int(num_ctx)
        config.raw.setdefault("llm", {})["chain"] = [r for r in chain if not r.startswith("ollama:")] + [
            f"ollama:{name}"]

    def _on_switch(provider_name: str, reason: str) -> None:
        print(f"[!] {provider_name}: {reason}. Переключаюсь на резервную модель...")

    _APP = build_app(lang=lang or "ru", system_tools=use_system_tools, prefer=prefer or "",
                     config=config, on_switch=_on_switch)
    _print_chain(_APP)
    if not _APP.providers.llm_providers:
        print("\n[!] Нет доступных LLM. Добавьте ключи в ~/.config/jarvis/secrets.env "
              "или запустите Ollama (ollama serve).")
        sys.exit(1)
    print(f"[*] Ассистент готов. Цепочка: {' -> '.join(p.name for p in _APP.providers.llm_providers)}")
    return _APP.agent


def _describe(result) -> None:
    """Печатает метаданные ответа агента."""
    if getattr(result, "had_tool_calls", False):
        print(f"   [инструментов: {len(result.tool_calls)}]")
    if getattr(result, "model_used", ""):
        print(f"   [модель: {result.model_used}]")
    # AgentCore перехватывает исключения и возвращает success=False, поэтому
    # текст ответа бесполезен: показываем настоящую причину сбоя.
    if not getattr(result, "success", True) and getattr(result, "error", None):
        print(f"   [причина: {_friendly_error(result.error)}]")


def _friendly_error(error: str) -> str:
    """Переводит типичные ошибки провайдеров на русский."""
    lowered = error.lower()
    # The specific upstream cases are checked first: a plain "429" test would
    # otherwise swallow them and report an exhausted key instead of a busy pool.
    if "rate-limited" in lowered or "rate limited" in lowered or "temporarily" in lowered:
        return (
            "модель перегружена на стороне провайдера (общий бесплатный пул "
            "лимитирован). Попробуйте позже или выберите другую модель"
        )
    if "402" in lowered or "insufficient balance" in lowered:
        return (
            "на балансе провайдера закончились деньги (HTTP 402). "
            "Пополните счёт или используйте --prefer local"
        )
    if "credit_balance_exhausted" in lowered:
        return "закончились кредиты у провайдера (HTTP 429). Пополните баланс"
    if "429" in lowered:
        return "превышен лимит запросов к провайдеру (HTTP 429)"
    if "401" in lowered or "unauthorized" in lowered:
        return "неверный API-ключ (HTTP 401)"
    if "499" in lowered:
        return "модель не успела загрузиться и запрос был прерван (HTTP 499)"
    if "connection" in lowered or "unreachable" in lowered:
        return "нет связи с сервером провайдера"
    return error


def run_once(agent: AgentCore, message: str) -> int:
    """Выполняет один запрос и печатает ответ."""
    try:
        result = agent.process_message(message)
    except Exception as exc:
        print(f"\n[ОШИБКА] {_friendly_error(str(exc))}")
        return 1

    print(f"\nАссистент: {result.response}")
    _describe(result)
    print()
    return 0 if result.success else 1


def _remember(agent: AgentCore, fact: str) -> bool:
    """Сохраняет факт в долговременную память. False — если память отключена."""
    if not fact:
        print("[!] Пустой факт не сохранён")
        return False
    return agent.remember(fact) is not None


def _print_memory(agent: AgentCore) -> None:
    """Показывает записи долговременной памяти."""
    memory = agent.memory
    if memory is None:
        print("[!] Память отключена\n")
        return

    entries = memory.search(limit=20)
    if not entries:
        print("[*] Память пуста. Запомните что-нибудь: /remember <факт>\n")
        return

    print(f"\n[?] Записей в памяти: {len(memory)} (показаны последние {len(entries)}):")
    for entry in entries:
        print(f"    [{entry.memory_type.value}] {entry.content}")
        print(f"        id={entry.entry_id}")
    print()


def run_text_mode(agent: AgentCore) -> int:
    """Текстовый диалог в консоли."""
    print("=" * 60)
    print("  AI Desktop Assistant - текстовый диалог")
    print("=" * 60)
    print()
    print("Команды: /help  /clear  /quit  /remember <факт>  /forget  /memory")
    print("-" * 60)
    print()

    while True:
        try:
            user_input = input("Вы: ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n\nДо свидания!")
            return 0

        if not user_input:
            continue

        command = user_input.lower()
        if command in ("/quit", "/exit", "/q", "выход", "выйти"):
            print("\nДо свидания!")
            return 0
        if command == "/clear":
            agent.reset()
            print("[*] История очищена\n")
            continue
        if command == "/remember":
            print("[!] Использование: /remember <факт, который запомнить>\n")
            continue
        if command == "/forget":
            print("[!] Использование: /forget <id записи>\n")
            continue
        if command == "/memory":
            _print_memory(agent)
            continue
        if command.startswith("/remember "):
            fact = user_input[len("/remember "):].strip()
            if _remember(agent, fact):
                print("[*] Запомнил\n")
            else:
                print("[!] Память отключена\n")
            continue
        if command.startswith("/forget "):
            entry_id = user_input[len("/forget "):].strip()
            if agent.forget(entry_id):
                print("[*] Запись удалена\n")
            else:
                print("[!] Не найдена или память отключена\n")
            continue
        if command in ("/help", "/?", "/помощь"):
            print("\n[?] Команды:")
            print("    /help   - эта помощь")
            print("    /clear  - очистить историю диалога")
            print("    /remember <факт> - запомнить факт о себе")
            print("    /memory - показать, что ассистент помнит")
            print("    /forget <id>    - удалить запись по её id")
            print("    /quit   - выход")
            print()
            print("Примеры запросов:")
            print("    - Какое сейчас время?")
            print("    - Найди все .py файлы в папке src")
            print("    - Что нового в технологиях LLM?")
            print()
            continue

        run_once(agent, user_input)


def _run_mic_diagnostic(args: argparse.Namespace) -> int:
    """List input devices and measure the level, then report."""
    from assistant.voice.audio import AudioManager
    from assistant.voice.config import AudioConfig

    device = _parse_input_device(args.input_device)
    manager = AudioManager(AudioConfig(input_device=device))

    print("=" * 60)
    print("  Микрофоны")
    print("=" * 60)
    for item in manager.list_input_devices():
        mark = "  <-- по умолчанию" if item["is_default"] else ""
        if device is not None and item["index"] == device:
            mark = "  <-- выбран"
        print(f"[{item['index']:>2}] {item['name']}  (каналов: {item['channels']}){mark}")

    chosen = device if device is not None else "по умолчанию"
    print(f"\nПроверяю вход: {chosen}")
    print("Говорите что-нибудь в течение 3 секунд...")
    level = manager.measure_level(duration=3.0)

    print(f"\nЗаписано байт: {level['bytes']}")
    print(f"Уровень: peak={level['peak']} rms={level['rms']}")
    if level["bytes"] == 0:
        print("\n[!] Устройство не отдало ни одного кадра.")
    elif level["silent"]:
        print(
            "\n[!] Микрофон молчит. Проверьте:\n"
            "    - не заглушён ли он в Windows (Параметры -> Конфиденциальность -> Микрофон)\n"
            "    - включено ли разрешение «Микрофон» для классических приложений\n"
            "    - подключена ли гарнитура, если говорите в неё\n"
            "    Выберите другой вход: --input-device ИМЯ или --input-device 21"
        )
    else:
        print("\n[+] Микрофон работает, сигнал есть.")
    return 0


def _run_transcribe_file(args: argparse.Namespace) -> int:
    """Transcribe a WAV file, bypassing the microphone entirely.

    Useful to prove that recognition works independently of the input device:
    record a clip with Windows Sound Recorder or a phone, then run
    ``run.py --transcribe file.wav``.
    """
    import wave

    path = args.transcribe
    if not os.path.exists(path):
        print(f"[!] Файл не найден: {path}")
        return 1

    try:
        with wave.open(path, "rb") as wav:
            frames = wav.readframes(wav.getnframes())
            channels = wav.getnchannels()
    except Exception as exc:
        print(f"[!] Не удалось прочитать WAV: {exc}")
        return 1

    if channels > 1:
        # Downmix to mono: averaging keeps the sample count, so a 16-bit
        # stereo frame of 4 bytes becomes one 2-byte sample.
        sample_bytes = 2
        frame_bytes = sample_bytes * channels
        mono = bytearray()
        for start in range(0, len(frames) - frame_bytes + 1, frame_bytes):
            total = 0
            for ch in range(channels):
                chunk = frames[start + ch * sample_bytes: start + (ch + 1) * sample_bytes]
                total += int.from_bytes(chunk, "little", signed=True)
            average = int(total / channels)
            mono += average.to_bytes(sample_bytes, "little", signed=True)
        frames = bytes(mono)

    provider = _make_stt(args)
    if not provider.is_available():
        print("[!] Нет доступного облачного STT: проверьте ключи GROQ_API_KEY_N / CARTESIA_API_KEY_N "
              "в ~/.config/jarvis/secrets.env")
        return 1

    print(f"[*] Распознаю {os.path.basename(path)} ({len(frames)} байт)...\n")
    result = provider.transcribe(frames, language=args.lang)
    if result.text:
        used = getattr(provider, "last_used", "") or getattr(provider, "name", "")
        print(f"Распознано: {result.text}" + (f"  [{used}]" if used else "") + "\n")
        return 0
    print(f"[!] Не распознано: {result.error or 'речь непонятна'}\n")
    return 1


def _make_stt(args: argparse.Namespace):  # type: ignore[no-untyped-def]
    """STT chain from configuration (Groq -> Cartesia -> NVIDIA). Tests replace it."""
    from assistant.voice import build_stt
    from assistant.voice.config import AudioConfig, SpeechConfig as _SC

    return build_stt(None, _SC(language=args.lang), AudioConfig())


def _parse_input_device(value: str | None) -> int | str | None:
    """Accept either a device index or a name fragment."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return int(text) if text.isdigit() else text


def _build_voice_channel(args: argparse.Namespace):
    """Создаёт голосовой канал или завершает программу с понятной ошибкой."""
    if not VOICE_AVAILABLE or create_voice_channel is None:
        print(
            "\n[!] Голосовой режим недоступен: не удалось импортировать "
            "assistant.voice.\n"
            "    Установите зависимости: pip install -r requirements.txt\n"
            "    Текстовый режим работает: python run.py"
        )
        sys.exit(1)

    speech_config = SpeechConfig(language=args.lang, speaking_rate=args.rate)
    device = _parse_input_device(args.input_device)
    audio_config = None
    if device is not None:
        from assistant.voice.config import AudioConfig

        audio_config = AudioConfig(input_device=device)

    providers = _APP.providers if _APP is not None else None
    channel = create_voice_channel(
        providers=providers,
        config=speech_config,
        audio_config=audio_config,
        on_event=_APP.events.callback() if _APP is not None else None,
    )

    if device is not None:
        shown = device if isinstance(device, str) else f"индекс {device}"
        print(f"[+] Микрофон: {shown}")

    if not channel.stt.is_available():
        print("\n[!] Нет доступного STT: нужны ключи GROQ_API_KEY_N или CARTESIA_API_KEY_N "
              "в ~/.config/jarvis/secrets.env")
        sys.exit(1)

    print(f"[+] Голос включён: STT={channel.stt.name}, TTS={channel.tts.name}")

    # Fail loudly when the microphone is muted: a silent input and an empty
    # transcript look identical otherwise, and the loop just appears frozen.
    try:
        level = channel.audio.measure_level(duration=1.5)
    except Exception as exc:
        print(f"[!] Не удалось проверить микрофон: {exc}")
        return channel

    if level["bytes"] == 0:
        print("[!] Микрофон не отдаёт звук. Запустите: python run.py --test-mic")
    elif level["silent"]:
        print(
            "[!] Микрофон молчит (возможно, заглушен в Windows).\n"
            "    Диагностика: python run.py --test-mic\n"
            "    Выбор другого микрофона: --input-device ИМЯ или --input-device НОМЕР"
        )
    else:
        print(f"[+] Микрофон работает (уровень {level['rms']})")
    return channel


def _console_key_pressed() -> bool:
    """Return True when a keystroke is waiting in the console input buffer.

    Wrapped in its own function so tests can replace it: ``msvcrt.putwch``
    writes to the output buffer and therefore never makes ``kbhit()`` return
    True, so a real key press cannot be simulated from Python.
    """
    try:
        import msvcrt  # type: ignore[import-not-found]
    except ImportError:  # pragma: no cover - non-Windows
        return False
    try:
        return bool(msvcrt.kbhit())
    except Exception:
        return False


def _console_read_key() -> None:
    """Consume one pending keystroke, ignoring its value."""
    try:
        import msvcrt  # type: ignore[import-not-found]
    except ImportError:  # pragma: no cover - non-Windows
        return
    try:
        msvcrt.getwch()
    except Exception:
        pass


def _watch_key_to_stop(channel, stop_event: threading.Event) -> None:
    """Stop playback when the user presses any key.

    Runs in a daemon thread while the assistant is speaking, because a local
    model plus a long answer would otherwise be an unskippable wait. The
    console buffer is drained first so a stray press from an earlier moment
    does not cut off the answer immediately.
    """
    while _console_key_pressed():
        _console_read_key()

    while not stop_event.is_set():
        if _console_key_pressed():
            _console_read_key()
            channel.stop_speaking()
            return
        time.sleep(0.05)


def _speak_interruptible(channel, text: str):
    """Speak ``text`` and allow the user to cut it off with a keypress."""
    stop_event = threading.Event()
    watcher = threading.Thread(
        target=_watch_key_to_stop,
        args=(channel, stop_event),
        daemon=True,
    )
    watcher.start()
    try:
        return channel.speak(text, block=True)
    finally:
        stop_event.set()
        watcher.join(timeout=0.3)


def run_voice_mode(agent: AgentCore, channel) -> int:
    """Голосовой диалог: слушаем микрофон -> Agent -> озвучка ответа."""
    print("=" * 60)
    print("  AI Desktop Assistant - голосовой режим")
    print("=" * 60)
    print()
    print("Говорите. Пауза завершает фразу.")
    print("Скажите «выход» для завершения.")
    print("Нажмите любую клавишу во время ответа, чтобы прервать озвучку.")
    print("-" * 60)

    try:
        while True:
            print("\n[слушаю...]")
            stt_result = channel.listen_until_silence(timeout=30.0)

            if not stt_result.text:
                error = getattr(stt_result, "error", "") or "речь не распознана"
                print(f"[!] {error}")
                continue

            print(f"Вы: {stt_result.text}")

            lowered = stt_result.text.lower().strip()
            if lowered in ("выход", "выйти", "стоп", "пока", "bye", "exit", "quit"):
                print("\nАссистент: До свидания!")
                return 0

            try:
                result = agent.process_message(stt_result.text)
            except Exception as exc:
                print(f"[ОШИБКА] {exc}")
                continue

            print(f"Ассистент: {result.response}")
            _describe(result)

            if result.response:
                spoken = _speak_interruptible(channel, result.response)
                if not spoken.success and spoken.error:
                    print(f"[!] Озвучка не удалась: {spoken.error}")

    except KeyboardInterrupt:
        channel.stop_speaking()
        print("\n\nДо свидания!")
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="AI Desktop Assistant",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--once",
        metavar="ТЕКСТ",
        help="выполнить один запрос и выйти",
    )
    parser.add_argument(
        "--voice",
        action="store_true",
        help="голосовой режим (микрофон + озвучка)",
    )
    parser.add_argument(
        "--model",
        help="локальная модель Ollama (по умолчанию qwen3:4b)",
    )
    parser.add_argument(
        "--num-ctx",
        type=int,
        help=(
            "размер контекста Ollama в токенах (по умолчанию 2048). "
            "На небольшой видеопамяти (2 ГБ) уменьшите значение, иначе "
            "модель не загрузится"
        ),
    )
    parser.add_argument(
        "--test-mic",
        action="store_true",
        help="показать микрофоны и измерить уровень, затем выйти",
    )
    parser.add_argument(
        "--transcribe",
        metavar="WAV",
        help=(
            "распознать аудиофайл WAV вместо записи с микрофона "
            "(проверка распознавания без оборудования)"
        ),
    )
    parser.add_argument(
        "--input-device",
        help=(
            "микрофон: номер из списка (например 21) или часть имени "
            "(например JBL). По умолчанию — тот, что выбран в Windows"
        ),
    )
    parser.add_argument(
        "--prefer",
        default="",
        help=(
            "какую модель сделать основной: полное имя (groq:openai/gpt-oss-120b) "
            "или провайдер (nvidia, groq, openrouter, ollama). Остальные остаются резервом"
        ),
    )
    parser.add_argument(
        "--no-memory",
        action="store_true",
        help="отключить долговременную память (SQLite)",
    )
    parser.add_argument(
        "--no-system-tools",
        action="store_true",
        help="не регистрировать системные инструменты (run_command, screenshot)",
    )
    parser.add_argument(
        "--stt",
        default="router",
        help="устарело: порядок STT задаётся в [stt] order (providers.toml / jarvis.toml)",
    )
    parser.add_argument(
        "--tts",
        default="router",
        help="устарело: порядок TTS задаётся в [tts] order (providers.toml / jarvis.toml)",
    )
    parser.add_argument(
        "--lang",
        default="",
        help="язык интерфейса и ответов: ru, en, es (по умолчанию — выбранный в окне)",
    )
    parser.add_argument(
        "--rate",
        type=int,
        default=0,
        help="скорость речи: <140 медленно, >190 быстро (по умолчанию - настройка голоса)",
    )
    parser.add_argument(
        "--background",
        action="store_true",
        help="запуск в фоне: только значок в трее, Win+Alt — говорить, Win+Alt+Ctrl — открыть окно",
    )
    parser.add_argument(
        "--install-shortcut",
        action="store_true",
        help="создать ярлык Jarvis на рабочем столе и в меню «Пуск»",
    )
    parser.add_argument(
        "--autostart",
        choices=("on", "off"),
        help="запускать Jarvis вместе с Windows (в трее) или отключить это",
    )
    parser.add_argument(
        "--mode",
        default="gui",
        help="режим: gui (по умолчанию, окно приложения), text (отладка) или voice",
    )
    return parser


def main() -> int:
    _force_utf8_console()
    args = build_parser().parse_args()

    # Diagnostics need no LLM.
    if args.test_mic:
        return _run_mic_diagnostic(args)
    if args.transcribe:
        return _run_transcribe_file(args)

    try:
        from assistant.config.logging import setup_logging
        from assistant.config.settings import load_settings

        setup_logging(load_settings())
    except Exception as exc:
        print(f"[!] Логирование не настроено: {exc}")
        logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")

    if args.autostart:
        from PySide6.QtGui import QGuiApplication

        from assistant.ui_qt.tray import set_autostart

        _qt = QGuiApplication.instance() or QGuiApplication([])
        path = set_autostart(args.autostart == "on")
        print(f"Автозапуск {'включён' if args.autostart == 'on' else 'выключен'}: {path}")
        return 0

    if args.install_shortcut:
        from PySide6.QtGui import QGuiApplication

        from assistant.ui_qt.tray import create_shortcuts

        _qt = QGuiApplication.instance() or QGuiApplication([])  # needed to draw the icon
        for path in create_shortcuts():
            print(f"Ярлык: {path}")
        return 0

    interactive_console = bool(args.once or args.voice or args.mode in ("text", "voice"))
    if not interactive_console:
        from assistant.ui_qt import run_app

        return run_app(lang=args.lang, prefer=args.prefer, system_tools=not args.no_system_tools,
                       background=args.background)

    agent = create_agent(
        model=args.model,
        num_ctx=args.num_ctx,
        use_memory=not args.no_memory,
        use_system_tools=not args.no_system_tools,
        lang=args.lang,
        prefer=args.prefer,
    )
    if args.once:
        return run_once(agent, args.once)
    if args.voice or args.mode == "voice":
        channel = _build_voice_channel(args)
        return run_voice_mode(agent, channel)
    return run_text_mode(agent)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n\nПрервано.")
        sys.exit(130)

