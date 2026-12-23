#!/usr/bin/env python3
"""Thin shim: `python run.py ...` forwards to run_gui.py.

The real bootstrap lives in run_gui.py (agent + voice + gui modes).
This file exists so `run.py --mode gui` launches AssistantWindow.
Unit tests import helpers (e.g. _speak_interruptible) from `run`, so the
implementation module is re-exported here.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

import run_gui as _impl  # noqa: E402
from run_gui import main  # noqa: E402,F401


def __getattr__(name: str):  # type: ignore[no-untyped-def]
    return getattr(_impl, name)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n\nПрервано.")
        sys.exit(130)
