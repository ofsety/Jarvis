"""Subprocess helpers shared by the desktop tools.

Every external program is started with an argument list (never
``shell=True``), without a console window, with a timeout, and with a
sanitized environment: variables that look like credentials are removed so
that a command such as ``env`` cannot leak API keys into the chat or a
cloud model.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from assistant.i18n import tr

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
MAX_OUTPUT = 12_000

_SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|HASH|CREDENTIAL|COOKIE)", re.I)


@dataclass
class ProcResult:
    code: int
    stdout: str
    stderr: str
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.code == 0 and not self.timed_out

    def as_dict(self, limit: int = MAX_OUTPUT) -> dict:
        return {
            "exit_code": self.code,
            "stdout": clip(self.stdout, limit),
            "stderr": clip(self.stderr, limit // 3),
            "timed_out": self.timed_out,
        }


def clip(text: str, limit: int = MAX_OUTPUT) -> str:
    """Keep the head and the tail of long output (errors are usually last)."""
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return tr('{0}\n… [{1} символов пропущено] …\n{2}', text[:head], len(text) - limit, text[-tail:])


def clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    env.setdefault("LANG", "C.UTF-8")
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        env.update(extra)
    return env


def _decode(data: bytes | None) -> str:
    if not data:
        return ""
    for enc in ("utf-8", "cp866", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def run(argv: list[str], *, cwd: str | Path | None = None, timeout: float = 30.0,
        env: dict[str, str] | None = None, stdin: str | None = None) -> ProcResult:
    """Run a program and capture its output; never raises on a non-zero exit.

    «Стоп» pressed while it runs ends the program together with its children.
    """
    from assistant.tools.base import running_cancel_event

    cancel = running_cancel_event()
    data = stdin.encode("utf-8") if stdin is not None else None
    try:
        proc = subprocess.Popen(
            argv, cwd=str(cwd) if cwd else None, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.PIPE if data is not None else None,
            env=env if env is not None else clean_env(), creationflags=CREATE_NO_WINDOW,
        )
    except FileNotFoundError:
        return ProcResult(127, "", f"program not found: {argv[0]}")
    except OSError as exc:
        return ProcResult(126, "", f"{type(exc).__name__}: {exc}")
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        stopped = cancel is not None and cancel.is_set()
        if left <= 0 or stopped:
            kill_tree(proc.pid)
            try:
                out, err = proc.communicate(timeout=3)
            except (subprocess.TimeoutExpired, OSError, ValueError):
                out, err = b"", b""
            why = tr("остановлено пользователем") if stopped else f"timeout {timeout:.0f}s"
            return ProcResult(-1, _decode(out), _decode(err) or why, not stopped)
        try:
            # Repeating communicate() after a timeout loses no output (see its docs).
            out, err = proc.communicate(data, timeout=left if cancel is None else min(0.2, left))
        except subprocess.TimeoutExpired:
            data = None  # already handed over
            continue
        except OSError as exc:
            return ProcResult(126, "", f"{type(exc).__name__}: {exc}")
        return ProcResult(proc.returncode, _decode(out), _decode(err))


def kill_tree(pid: int) -> None:
    """End a program started by :func:`run` and everything it started."""
    import psutil

    try:
        root = psutil.Process(pid)
        family = [*root.children(recursive=True), root]
    except psutil.Error:
        return
    for proc in family:
        try:
            proc.kill()
        except psutil.Error:
            pass


def spawn(argv: list[str], *, cwd: str | Path | None = None, new_console: bool = False) -> int:
    """Start a GUI program (or a visible console) detached; returns its pid."""
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000010 if new_console else 0x00000008 | 0x00000200  # CREATE_NEW_CONSOLE / DETACHED
    proc = subprocess.Popen(argv, cwd=str(cwd) if cwd else None, creationflags=flags,
                            env=clean_env(), close_fds=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    return proc.pid


def find_program(name: str, candidates: list[str] | tuple[str, ...] = ()) -> str | None:
    """First existing candidate path, else PATH lookup."""
    for cand in candidates:
        path = os.path.expandvars(os.path.expanduser(cand))
        if Path(path).is_file():
            return path
    return shutil.which(name)


def existing_dir(path: str | None, default: Path | None = None) -> Path:
    """Resolve a working directory or raise ValueError with a clear message."""
    if not path:
        return default or Path.home()
    p = Path(os.path.expandvars(os.path.expanduser(str(path))))
    if not p.is_absolute():
        p = (default or Path.home()) / p
    if not p.is_dir():
        raise ValueError(tr("Папка не найдена: {0}", p))
    return p.resolve()
