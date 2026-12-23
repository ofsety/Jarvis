"""LIVE checks of the desktop tools on this machine.

Skipped unless ``JARVIS_LIVE=1``. Checks that open windows or use paid
quotas need an extra switch:

* ``JARVIS_LIVE_CHROME=1`` — starts the separate Jarvis Chrome window
  (dedicated profile), opens example.com, reads it and closes the tab;
* ``JARVIS_LIVE_CLAUDE=1`` — one tiny Claude Code request in plan mode in a
  temporary folder (uses the Claude subscription), then resumes it.

Run:  set JARVIS_LIVE=1 && .venv\\Scripts\\python -m pytest tests/live -q
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("JARVIS_LIVE") != "1", reason="live tests: set JARVIS_LIVE=1")


def test_git_bash_runs(tmp_path) -> None:
    from assistant.tools.terminal import BashRunTool, find_bash

    if not find_bash():
        pytest.skip("Git Bash not installed")
    (tmp_path / "f.txt").write_text("x")
    res = BashRunTool().execute(command="ls && git --version && echo $((6*7))", cwd=str(tmp_path))
    assert res.is_success and "f.txt" in res.data["stdout"] and "42" in res.data["stdout"]


def test_system_status_real() -> None:
    from assistant.tools.monitor import SystemStatusTool

    res = SystemStatusTool().execute(parts=["cpu", "memory", "disk", "battery", "gpu"], processes="memory")
    assert res.is_success and res.data["memory"]["total_gb"] > 1 and res.data["top_processes"]


def test_app_catalog_and_windows() -> None:
    from assistant.tools.apps import AppCatalog, WinApi

    catalog = AppCatalog()
    assert len(catalog.entries()) > 10
    entry, _ = catalog.resolve("блокнот")
    assert entry is not None
    assert WinApi().windows()  # at least the test runner's console / editor


def test_vscode_cli() -> None:
    from assistant.tools.dev import VSCodeTool, vscode_command

    if not vscode_command():
        pytest.skip("VS Code not installed")
    res = VSCodeTool().execute(action="extensions")
    assert res.is_success and isinstance(res.data["extensions"], list)


def test_project_overview_of_this_repo() -> None:
    from assistant.tools.dev import DevOverviewTool, GitInfoTool

    root = Path(__file__).resolve().parents[2]
    d = DevOverviewTool().execute(path=str(root)).data
    assert "pyproject.toml" in d["manifests"] and d["languages"]["Python"] > 50
    assert GitInfoTool().execute(path=str(root), action="log", limit=3).is_success


@pytest.mark.skipif(os.environ.get("JARVIS_LIVE_CHROME") != "1", reason="set JARVIS_LIVE_CHROME=1")
def test_chrome_devtools_roundtrip() -> None:
    from assistant.tools.browser import BrowserTabsTool

    tool = BrowserTabsTool()
    assert tool.execute(action="open", url="https://example.com").is_success
    time.sleep(2.5)
    text = tool.execute(action="read", tab="example.com")
    assert text.is_success and "Example Domain" in (text.data["title"] or text.data["text"])
    for tab in tool.execute(action="list").data["tabs"]:
        tool.execute(action="close", tab=tab["id"])


@pytest.mark.skipif(os.environ.get("JARVIS_LIVE_CLAUDE") != "1", reason="set JARVIS_LIVE_CLAUDE=1")
def test_claude_code_new_then_resume(tmp_path) -> None:
    from assistant.tools.claude_code import ClaudeCodeTool, find_claude

    if not find_claude():
        pytest.skip("Claude Code CLI not installed")
    tool = ClaudeCodeTool(limit_s=240)
    first = tool.execute(project=str(tmp_path), prompt="Ответь одним словом: готово", session="new")
    assert first.is_success, first.error
    sid = first.data["session_id"]
    again = tool.execute(project=str(tmp_path), prompt="Какое слово ты ответил? Одно слово.", session=sid)
    assert again.is_success and again.data["session_id"] == sid
    assert "готов" in again.data["answer"].lower()


def test_wake_fixture_transcribes_with_groq() -> None:
    """The utterance after "Hey Jarvis" in the fixture reaches Whisper intact."""
    import wave

    np = pytest.importorskip("numpy")
    pytest.importorskip("openwakeword")
    from openwakeword.model import Model
    from openwakeword.vad import VAD

    from assistant.llm.factory import build_providers
    from assistant.voice import build_stt
    from assistant.voice.config import AudioConfig
    from assistant.voice.wakeword import FRAME, ListenerCore, WakeConfig, ensure_models
    from assistant.voice.wav import pcm_to_wav

    providers = build_providers()
    if not providers.secrets.keys("GROQ"):
        pytest.skip("no Groq key")
    ensure_models("hey_jarvis")
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "hey_jarvis_ru.wav"
    with wave.open(str(fixture)) as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    audio = np.concatenate([audio, np.zeros(16000 * 2, dtype=np.int16)])  # trailing silence
    model = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
    vad = VAD()
    core = ListenerCore(WakeConfig())
    events: list[tuple] = []
    for i in range(0, len(audio) - FRAME, FRAME):
        frame = audio[i:i + FRAME]
        score = float(model.predict(frame)["hey_jarvis"]) if core.state == "armed" else 0.0
        prob = float(vad.predict(frame, frame_size=640)) if core.state == "capture" else 0.0
        new = core.process(frame.tobytes(), score, prob, i / 16000)
        if any(e[0] == "wake" for e in new):
            model.reset()
            vad.reset_states()
        events.extend(new)
    utterances = [e for e in events if e[0] == "utterance"]
    assert utterances, [e[0] for e in events]
    stt = build_stt(providers)
    result = stt.transcribe(pcm_to_wav(utterances[0][1], AudioConfig(sample_rate=16000, channels=1)))
    assert "врем" in result.text.lower(), result
