"""Telegram: unread summary, replies, playing voice messages and videos."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("soundfile")

from assistant.tools.base import ToolPermission  # noqa: E402
from assistant.tools.messaging import (  # noqa: E402
    RecipientResolver,
    TelegramPlayTool,
    TelegramSendTool,
    TelegramUnreadTool,
)
from assistant.tools.telegram_service import Peer, latin_key, match_peers  # noqa: E402


def ogg_file(path, seconds=1.0, rate=48000):
    import numpy as np
    import soundfile as sf

    t = np.arange(int(rate * seconds)) / rate
    sf.write(str(path), (np.sin(2 * np.pi * 300 * t) * 8000).astype(np.int16), rate, format="OGG", subtype="OPUS")
    return path


class FakeTG:
    def __init__(self, tmp_path) -> None:
        self.tmp = tmp_path
        self.peers = [Peer(1, "Sasha Bas", "sanya"), Peer(2, "Мама", "")]
        self.sent: list = []
        self.listened: list = []
        self.media = {"id": 55, "peer": 1, "from": "Sasha Bas", "date": "2026-12-22 19:00", "media": "voice",
                      "seconds": 1, "text": "[голосовое]"}

    def ready(self):
        return True

    def status(self):
        return "ready"

    def dialogs(self, limit=200, refresh=False):
        return self.peers

    def lookup_username(self, u):
        return next((p for p in self.peers if p.username == u.lstrip("@")), None)

    def send(self, peer_id, text, reply_to=None):
        self.sent.append((peer_id, text, reply_to))
        return 9

    def unread(self):
        return [{"chat": "Sasha Bas", "id": 1, "type": "user", "unread": 1,
                 "messages": [{"id": 54, "from": "Sasha Bas", "text": "го гулять в 7?", "media": ""}]}]

    def find_media(self, peer_id, kinds, message_id=None):
        if peer_id not in (None, 1) or self.media["media"] not in kinds:
            return None
        return self.media

    def download(self, peer_id, message_id, folder):
        name = "v.ogg" if self.media["media"] == "voice" else "v.mp4"
        path = self.tmp / name
        if name.endswith(".ogg"):
            ogg_file(path)
        else:
            path.write_bytes(b"\x00")
        return path

    def mark_listened(self, peer_id, message_id):
        self.listened.append((peer_id, message_id))


class Channel:
    def __init__(self) -> None:
        self.played: list[bytes] = []
        self.stt = SimpleNamespace(transcribe=lambda wav, **k: SimpleNamespace(text="Го гулять в семь", error=""))

    def play_wav(self, wav, block=True):
        self.played.append(wav)
        return True


def test_display_names_said_aloud() -> None:
    peers = [Peer(1, "Sasha Bas", ""), Peer(2, "Andrei K", ""), Peer(3, "Alexey Petrov", ""), Peer(4, "Мама", "")]
    assert [p.id for p in match_peers(peers, "Саше Бас")] == [1]
    assert [p.id for p in match_peers(peers, "Андрею")] == [2]
    assert [p.id for p in match_peers(peers, "Алексею Петрову")] == [3]
    assert match_peers(peers, "Вася") == []  # never a guess
    assert latin_key("Саня") == latin_key("Sania") == latin_key("Sanya")


def test_unread_summary(tmp_path) -> None:
    tool = TelegramUnreadTool(FakeTG(tmp_path))
    assert tool.permission is ToolPermission.MEDIUM and "облачному" in tool.risk_note({})
    res = tool.execute()
    assert res.is_success and res.data["chats"][0]["messages"][0]["text"] == "го гулять в 7?"
    assert "своими словами" in TelegramUnreadTool.description


def test_reply_to_a_message(tmp_path) -> None:
    tg = FakeTG(tmp_path)
    tool = TelegramSendTool(RecipientResolver(tg))
    assert tool.execute(recipient="Саше Бас", text="Давай!", reply_to=54).is_success
    assert tg.sent == [(1, "Давай!", 54)]


def test_voice_message_plays_through_jarvis_without_windows(tmp_path) -> None:
    tg, channel, opened = FakeTG(tmp_path), Channel(), []
    tool = TelegramPlayTool(RecipientResolver(tg), opener=opened.append, folder=tmp_path)
    tool.channel_factory = lambda: channel
    res = tool.execute()  # «включи голосовое» — the newest one
    assert res.is_success and res.data["played"] and res.data["from"] == "Sasha Bas"
    assert len(channel.played) == 1 and channel.played[0][:4] == b"RIFF" and opened == []
    assert tg.listened == [(1, 55)]


def test_video_opens_in_the_player(tmp_path) -> None:
    tg, channel, opened = FakeTG(tmp_path), Channel(), []
    tg.media = {**tg.media, "media": "video_note"}
    tool = TelegramPlayTool(RecipientResolver(tg), opener=opened.append, folder=tmp_path)
    tool.channel_factory = lambda: channel
    res = tool.execute(chat="Саша Бас", kind="video")
    assert res.is_success and opened == [str(tmp_path / "v.mp4")] and channel.played == []


def test_transcribe_voice(tmp_path) -> None:
    tg = FakeTG(tmp_path)
    tool = TelegramPlayTool(RecipientResolver(tg), folder=tmp_path)
    tool.channel_factory = Channel
    assert tool.permission_for({"action": "transcribe"}) is ToolPermission.MEDIUM
    assert tool.permission_for({}) is ToolPermission.LOW
    res = tool.execute(action="transcribe")
    assert res.is_success and res.data["transcript"] == "Го гулять в семь"


def test_nothing_to_play(tmp_path) -> None:
    tg = FakeTG(tmp_path)
    tool = TelegramPlayTool(RecipientResolver(tg), folder=tmp_path)
    tool.channel_factory = Channel
    res = tool.execute(kind="video")
    assert not res.is_success and "Не нашёл" in res.error


def test_channel_play_wav_can_be_interrupted() -> None:
    import threading

    from assistant.voice.channel import VoiceChannel

    started = threading.Event()

    class Player:
        def play(self, wav, block=True):
            started.set()
            stop.wait(2)
            return False

        def stop(self):
            stop.set()

    stop = threading.Event()
    ch = VoiceChannel(stt=SimpleNamespace(), tts=SimpleNamespace())
    ch.set_player(Player())
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("ok", ch.play_wav(b"RIFF")))
    t.start()
    assert started.wait(1) and ch.is_speaking
    ch.stop_speaking()
    t.join(2)
    assert result["ok"] is False and not ch.is_speaking
