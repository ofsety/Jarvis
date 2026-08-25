"""Application entry point."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from assistant import __version__
from assistant.config.logging import setup_logging
from assistant.config.settings import load_settings

logger = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one application cycle and return a process exit code."""
    del argv
    settings = load_settings()
    setup_logging(settings)
    logger.info("Assistant %s started.", __version__)
    print(f"assistant {__version__}")
    print(f"data dir : {settings.data_dir}")
    print(f"logs dir : {settings.logs_dir}")
    print(f"log level: {settings.log_level}")
    return 0
