"""Unit tests for layered settings loading."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from assistant.config.settings import load_settings, parse_env_file


def test_defaults_when_no_files_present(project_root: Path) -> None:
    s = load_settings(project_root=project_root, environ={})
    assert s.log_level == "INFO"
    assert s.data_dir == project_root / "data"


def test_config_file_overrides_defaults(project_root: Path) -> None:
    cfg = project_root / "config.toml"
    cfg.write_text("log_level = \"debug\"\n", encoding="utf-8")
    s = load_settings(project_root=project_root, environ={})
    assert s.log_level == "DEBUG"


def test_environment_overrides_config_file(project_root: Path) -> None:
    cfg = project_root / "config.toml"
    cfg.write_text("log_level = \"debug\"\n", encoding="utf-8")
    env = {"ASSISTANT_LOG_LEVEL": "error"}
    s = load_settings(project_root=project_root, environ=env)
    assert s.log_level == "ERROR"


def test_dotenv_fills_gaps_and_real_env_wins(project_root: Path) -> None:
    envf = project_root / ".env"
    envf.write_text("ASSISTANT_LOG_LEVEL=warning\n", encoding="utf-8")
    from_file = load_settings(project_root=project_root, environ={})
    forced = load_settings(
        project_root=project_root,
        environ={"ASSISTANT_LOG_LEVEL": "CRITICAL"},
    )
    assert from_file.log_level == "WARNING"
    assert forced.log_level == "CRITICAL"




def test_unknown_config_key_warns(project_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    (project_root / "config.toml").write_text("foo = 1\n", encoding="utf-8")
    caplog.set_level(logging.WARNING)
    load_settings(project_root=project_root, environ={})
    assert "foo" in caplog.text

def test_invalid_log_level_raises(project_root: Path) -> None:
    cfg = project_root / "config.toml"
    cfg.write_text("log_level = \"LOUD\"\n", encoding="utf-8")
    with pytest.raises(ValueError, match="log_level"):
        load_settings(project_root=project_root, environ={})



def test_unknown_env_var_warns(project_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    load_settings(project_root=project_root, environ={"ASSISTANT_TYPO_X": "1"})
    assert "ASSISTANT_TYPO_X" in caplog.text

def test_parse_env_file_strips_quotes(project_root: Path) -> None:

    q = chr(39)
    envf = project_root / ".env"
    envf.write_text("A=\"v1\"" + chr(10) + "B=" + q + "v2" + q + chr(10), encoding="utf-8")
    assert parse_env_file(envf) == {"A": "v1", "B": "v2"}
