"""Application entry point (--mode text/voice/gui)."""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence

from assistant import __version__
from assistant.config.logging import setup_logging
from assistant.config.settings import load_settings

logger = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one application cycle and return a process exit code."""
    args = list(argv) if argv is not None else sys.argv[1:]
    mode = "gui"
    if "--mode" in args:
        idx = args.index("--mode")
        if idx + 1 < len(args):
            mode = str(args[idx + 1]).lower()
    elif "--gui" in args:
        mode = "gui"
    elif "--voice" in args:
        mode = "voice"
    settings = load_settings()
    setup_logging(settings)
    logger.info("Assistant %s started (mode=%s).", __version__, mode)
    if mode == "gui":
        from assistant.ui_qt import run_app

        return run_app()
    print(f"assistant {__version__}")
    print(f"data dir : {settings.data_dir}")
    print(f"logs dir : {settings.logs_dir}")
    print(f"log level: {settings.log_level}")
    return 0
