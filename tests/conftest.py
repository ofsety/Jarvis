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


@pytest.fixture(autouse=True)
def isolated_reminders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never read or fire the user's real reminders."""
    monkeypatch.setenv("JARVIS_REMINDERS_FILE", str(tmp_path / "reminders.json"))


@pytest.fixture(autouse=True)
def isolated_user_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """GUI settings saved by tests go to a temp file, never to ~/.config/jarvis/jarvis.toml."""
    monkeypatch.setenv("JARVIS_CONFIG_FILE", str(tmp_path / "user-jarvis.toml"))


@pytest.fixture(autouse=True)
def plain_interface(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Russian interface and no style packs of the user; a test may change both."""
    from assistant import i18n
    from assistant.ui_web import packs

    monkeypatch.setattr(packs, "styles_dir", lambda: tmp_path / "styles")
    i18n.set_language("ru")
    packs.install()
    yield
    i18n.set_language("ru")


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    """An isolated fake project directory."""
    root = tmp_path / "project"
    root.mkdir()
    return root
