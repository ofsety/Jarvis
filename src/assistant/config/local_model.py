"""The spare model on this computer (Ollama): what fits the hardware, is it there, download it.

Sizes are the downloads of the Ollama library. Measured on 2027-01-01 on a laptop with 4 cores, 16 GB and a 2 GB
card: qwen3:1.7b writes about 10 tokens a second and calls tools correctly; the tag qwen3:4b always reasons aloud
first and needs more than a minute, so the 4b here is its "instruct" version.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, NamedTuple

from assistant.llm.base import ProviderError
from assistant.llm.http import get_json, post_json_lines

logger = logging.getLogger(__name__)

SITE = "https://ollama.com/download/OllamaSetup.exe"
GB = 1024 ** 3


class Model(NamedTuple):
    id: str
    size: float  # GB to download


SMALL, MEDIUM = Model("qwen3:1.7b", 1.4), Model("qwen3:4b-instruct", 2.5)
LARGE, HUGE = Model("qwen3:8b", 5.2), Model("qwen3:14b", 9.3)


class Computer(NamedTuple):
    ram: float   # GB
    vram: float  # GB of the graphics card, 0 = none of its own
    cores: int
    free: float  # GB on the disk where the models go


def _video_memory() -> float:
    """Memory of the largest graphics card, as its driver reports it."""
    if sys.platform != "win32":
        return 0.0
    import winreg

    best = 0
    root = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    for index in range(8):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{root}\{index:04d}") as key:
                if "intel" in str(winreg.QueryValueEx(key, "DriverDesc")[0]).lower():
                    continue  # it borrows ordinary memory
                best = max(best, int(winreg.QueryValueEx(key, "HardwareInformation.qwMemorySize")[0]))
        except (OSError, ValueError, TypeError):
            continue
    return best / GB


def computer() -> Computer:
    import psutil

    folder = Path(os.environ.get("OLLAMA_MODELS") or Path.home())
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return Computer(psutil.virtual_memory().total / GB, _video_memory(), psutil.cpu_count(logical=False) or 1,
                    shutil.disk_usage(folder).free / GB)


def recommend(c: Computer) -> Model | None:
    """The largest model that still answers in seconds here; None: the computer is too weak for one."""
    if c.ram < 7:
        return None
    if c.vram >= 11:
        return HUGE
    if c.vram >= 7:
        return LARGE
    if c.vram >= 3.7 or (c.ram >= 23 and c.cores >= 8):
        return MEDIUM
    return SMALL


def program() -> Path | None:
    found = shutil.which("ollama")
    if found:
        return Path(found)
    usual = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
    return usual if usual.is_file() else None


def models(base_url: str) -> list[str] | None:
    """Installed models; None: Ollama does not run."""
    try:
        data = get_json(f"{base_url}/api/tags", timeout=3.0)
    except Exception:
        return None
    return [str(m.get("name", "")).lower() for m in data.get("models") or []]


def start(base_url: str, wait_s: float = 15.0) -> bool:
    """Start the server of an installed Ollama, without a window."""
    if models(base_url) is not None:
        return True
    exe = program()
    if exe is None:
        return False
    subprocess.Popen([str(exe), "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,  # noqa: S603
                     stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        if models(base_url) is not None:
            return True
        time.sleep(0.4)
    return False


def pull(base_url: str, model: Model, progress: Callable[[int], None], stop: threading.Event) -> bool:
    """Download ``model``; False if it was stopped (the next try goes on from there)."""
    done: dict[str, int] = {}
    stream: Any = post_json_lines(f"{base_url}/api/pull", {"model": model.id, "stream": True}, timeout=120)
    try:
        for chunk in stream:
            if stop.is_set():
                return False
            if chunk.get("error"):
                raise ProviderError(str(chunk["error"])[:200])
            if chunk.get("completed") and chunk.get("digest"):
                done[str(chunk["digest"])] = int(chunk["completed"])
                progress(min(99, int(sum(done.values()) / (model.size * 1e9) * 100)))
            if chunk.get("status") == "success":
                return True
    finally:
        stream.close()  # closing the connection stops the download
    raise ProviderError("the download ended early")
