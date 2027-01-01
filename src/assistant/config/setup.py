"""The guided connection of services: what the keys file has, what is wrong in it, does a key work.

The file belongs to the user. It is created once from a template; later only
missing lines are added at its end, what is already there is never changed.
Values never leave this module: the page gets states and hints.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from assistant.config.secrets import parse_env_text
from assistant.i18n import tr
from assistant.llm.base import AuthError, ProviderError, QuotaExhausted, RateLimited

if TYPE_CHECKING:  # pragma: no cover
    from assistant.llm.factory import ProviderSet
    from assistant.llm.keypool import KeyState

logger = logging.getLogger(__name__)


class Service(NamedTuple):
    id: str
    name: str
    prefix: str  # how its keys begin
    site: str    # the page where a key is made


SERVICES = (
    Service("groq", "Groq", "gsk_", "https://console.groq.com/keys"),
    Service("cartesia", "Cartesia", "sk_car_", "https://play.cartesia.ai/keys"),
    Service("nvidia", "NVIDIA", "nvapi-", "https://build.nvidia.com/settings/api-keys"),
    Service("openrouter", "OpenRouter", "sk-or-", "https://openrouter.ai/settings/keys"),
)
TELEGRAM_SITE = "https://my.telegram.org/apps"
#: A key of any of these is enough for answers.
THINKERS = ("groq", "nvidia", "openrouter")
TELEGRAM = ("TELEGRAM_API_ID", "TELEGRAM_API_HASH")


def line_name(service: str) -> str:
    return f"{service.upper()}_API_KEY_1"


NAMES = (*(line_name(s.id) for s in SERVICES), *TELEGRAM)


def _read(path: Path) -> str | None:
    """None: there is no file or it cannot be read."""
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None


def template() -> str:
    out = ["# " + tr("Ключи Jarvis. Вставьте каждый ключ сразу после знака = и сохраните файл: Ctrl + S."),
           "# " + tr("Ключ — это пароль: никому не показывайте этот файл."), ""]
    out += [f"{line_name(s.id)}=" for s in SERVICES]
    out += ["", "# Telegram", *(f"{name}=" for name in TELEGRAM), ""]
    return "\n".join(out)


def _has_line(text: str, name: str) -> bool:
    bare = name.removesuffix("_1")
    tail = r"(?:_\d+)?" if bare != name else ""
    return re.search(rf"^\s*(?:export\s+)?{bare}{tail}\s*=", text, re.M) is not None


def prepare_file(path: Path) -> None:
    """Make the file, or add the lines it does not have yet."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(template(), encoding="utf-8")
        return
    text = _read(path)
    if text is None:
        return  # unknown encoding: not ours to touch
    missing = [n for n in NAMES if not _has_line(text, n)]
    if missing:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(("" if not text or text.endswith("\n") else "\n") + "".join(f"{n}=\n" for n in missing))


def _owner(value: str) -> Service | None:
    """Whose key is it, by its beginning?"""
    return next((s for s in SERVICES if value.startswith(s.prefix)), None)


def hints(path: Path) -> dict[str, str]:
    """{service or "telegram": what went wrong while pasting}, in the words of the user."""
    text = _read(path)
    if text is None:
        return {"file": tr("Файл не читается. Сохраните его в кодировке UTF-8.")} if path.exists() else {}
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip().strip("\"'")
        owner = None if "=" in line or line.startswith("#") else _owner(line)
        if owner is not None:
            out[owner.id] = tr("Ключ стоит на отдельной строке. Перенесите его в строку {0}, сразу после знака =.",
                               line_name(owner.id))
    values = parse_env_text(text)
    for s in SERVICES:
        for name, value in values.items():
            owner = _owner(value.strip()) if re.fullmatch(rf"{s.id.upper()}_API_KEY(_\d+)?", name) else None
            if owner is not None and owner is not s:
                out[s.id] = tr("В строке {0} лежит ключ от {1}. Перенесите его в строку {2}.",
                               name, owner.name, line_name(owner.id))
    number, code = (values.get(n, "").strip() for n in TELEGRAM)
    if number and not number.isdigit():
        out["telegram"] = tr("В строке {0} должны быть только цифры.", TELEGRAM[0])
    elif code and not re.fullmatch(r"[0-9a-fA-F]{32}", code):
        out["telegram"] = tr("В строке {0} должно быть 32 знака: цифры и буквы от a до f.", TELEGRAM[1])
    elif bool(number) != bool(code):
        out["telegram"] = tr("Осталось заполнить строку {0}.", TELEGRAM[0] if code else TELEGRAM[1])
    return out


def telegram_filled(path: Path) -> bool:
    values = parse_env_text(_read(path) or "")
    return all(values.get(n, "").strip() for n in TELEGRAM) and "telegram" not in hints(path)


def _ask(service: str, key: str, providers: ProviderSet) -> None:
    """The smallest request that only a working key passes."""
    from assistant.llm.http import request

    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    if service == "nvidia":  # its list of models is open to everyone: one word of an answer instead
        section = providers.config.provider("nvidia")
        model = next((e.ref.split(":", 1)[1] for e in reversed(providers.chain) if e.ref.startswith("nvidia:")), "")
        body = {"model": model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1}
        request(f"{section['base_url']}/chat/completions", method="POST", data=json.dumps(body).encode(),
                headers=headers, timeout=25)
    elif service == "cartesia":
        version = str(providers.config.tts.get("cartesia", {}).get("api_version", "2026-03-01"))
        request("https://api.cartesia.ai/voices?limit=1", headers={**headers, "Cartesia-Version": version}, timeout=15)
    elif service == "openrouter":
        request("https://openrouter.ai/api/v1/key", headers=headers, timeout=15)
    else:
        request(f"{providers.config.provider('groq')['base_url']}/models", headers=headers, timeout=15)


def check_key(service: str, state: KeyState, providers: ProviderSet) -> str:
    """ok | bad | limit (the key is right, its free limit is used up) | offline."""
    try:
        _ask(service, state.key.reveal(), providers)
    except AuthError as exc:
        providers.pool(service).mark_invalid(state, exc)
        return "bad"
    except (RateLimited, QuotaExhausted):
        return "limit"
    except ProviderError as exc:
        status = int(getattr(exc, "status", 0) or 0)
        logger.info("key check of %s: %s %s", service, type(exc).__name__, status)
        # The server knew the key and disliked something else (a model that was taken away).
        return "ok" if service == "nvidia" and status == 404 else "offline"
    return "ok"
