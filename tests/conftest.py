"""Shared pytest fixtures."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from assistant.config.logging import shutdown_logging


@pytest.fixture(autouse=True)
def clean_logging() -> Iterator[None]:
    """Close package log handlers around each test."""
    shutdown_logging()
    yield
    shutdown_logging()


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    """An isolated fake project directory."""
    root = tmp_path / "project"
    root.mkdir()
    return root
