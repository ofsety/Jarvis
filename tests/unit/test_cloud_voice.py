"""Mock tests for cloud STT/TTS (Groq, Cartesia), fallback routers, WAV helpers."""
from __future__ import annotations

import struct

import pytest

from assistant.config.secrets import ApiKey
from assistant.llm.base import AuthError, ProviderUnavailable, RateLimited
from assistant.llm.keypool import KeyPool
from assistant.voice.base import STTProvider, STTResult, TTSProvider, TTSResult
from assistant.voice.cartesia_tts import CartesiaTTS, detect_language, split_for_speech
from assistant.voice.cloud_stt import CartesiaSTT, GroqSTT, normalize_language
from assistant.voice.routing import FallbackSTT, FallbackTTS
from assistant.voice.wav import ensure_wav, normalize_wav, pcm_to_wav, wav_duration


def _pool(provider: str, n: int = 1) -> KeyPool:
    return KeyPool(provider, [ApiKey(provider, i + 1, f"v-{provider}-{i}") for i in range(n)])


def _streamed_wav(seconds: float = 0.5, rate: int = 22050) -> bytes:
    """WAV with the bogus 0xFFFFFFFF sizes that streaming TTS sends."""
    pcm = b"\x01\x00" * int(rate * seconds)
    header = (
        b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
        + b"data" + struct.pack("<I", 0xFFFFFFFF)
    )
    return header + pcm


class TestWav:
    def test_pcm_wrapped(self) -> None:
        wav = ensure_wav(b"\x00\x00" * 160)
        assert wav[:4] == b"RIFF"
        assert ensure_wav(wav) is wav

    def test_streamed_header_normalized(self) -> None:
        raw = _streamed_wav(0.5)
        fixed = normalize_wav(raw)
        assert struct.unpack("<I", fixed[4:8])[0] == len(fixed) - 8
        assert wav_duration(fixed) == pytest.approx(0.5, abs=0.01)

    def test_duration_from_payload_even_with_bad_header(self) -> None:
        assert wav_duration(_streamed_wav(1.0)) == pytest.approx(1.0, abs=0.01)

    def test_garbage(self) -> None:
        assert normalize_wav(b"nope") == b"nope"
        assert wav_duration(b"nope") == 0.0

    def test_pcm_to_wav_roundtrip(self) -> None:
        assert wav_duration(pcm_to_wav(b"\x00\x00" * 16000)) == pytest.approx(1.0, abs=0.01)


class TestGroqSTT:
    def test_request_shape(self, monkeypatch) -> None:
        seen = {}

        def fake(url, fields, files, timeout, headers):
            seen.update(url=url, fields=dict(fields), files=files, headers=headers)
            return {"text": " привет ", "language": "russian"}, {}

        monkeypatch.setattr("assistant.voice.cloud_stt.post_multipart", fake)
        stt = GroqSTT(_pool("GROQ"), model="whisper-large-v3-turbo")
        result = stt.transcribe(b"\x00\x00" * 1600, language="ru")
        assert result.text == "привет" and result.language == "ru"
        assert seen["url"].endswith("/audio/transcriptions")
        assert seen["fields"]["model"] == "whisper-large-v3-turbo"
        assert seen["fields"]["language"] == "ru"
        assert seen["headers"]["Authorization"].startswith("Bearer ")
        assert seen["files"][0][2][:4] == b"RIFF"  # raw PCM was wrapped

    def test_auto_language_omitted(self, monkeypatch) -> None:
        seen = {}
        monkeypatch.setattr("assistant.voice.cloud_stt.post_multipart",
                            lambda url, fields, files, **k: (seen.update(f=dict(fields)), ({"text": "hi"}, {}))[1])
        GroqSTT(_pool("GROQ"), model="m").transcribe(b"\x00\x00" * 10, language="auto")
        assert "language" not in seen["f"]

    def test_rotates_keys(self, monkeypatch) -> None:
        calls = []

        def fake(url, fields, files, timeout, headers):
            calls.append(headers["Authorization"])
            if len(calls) == 1:
                raise RateLimited("429", retry_after=60)
            return {"text": "ok"}, {}

        monkeypatch.setattr("assistant.voice.cloud_stt.post_multipart", fake)
        assert GroqSTT(_pool("GROQ", 2), model="m").transcribe(b"\x00\x00").text == "ok"
        assert len(set(calls)) == 2

    def test_empty_audio(self) -> None:
        assert GroqSTT(_pool("GROQ"), model="m").transcribe(b"").error

    def test_language_names(self) -> None:
        assert normalize_language("russian") == "ru"
        assert normalize_language("English") == "en"
        assert normalize_language(None) == ""


class TestCartesiaSTT:
    def test_headers(self, monkeypatch) -> None:
        seen = {}
        monkeypatch.setattr("assistant.voice.cloud_stt.post_multipart",
                            lambda url, fields, files, timeout, headers: (seen.update(h=headers, u=url),
                                                                          ({"text": "да"}, {}))[1])
        r = CartesiaSTT(_pool("CARTESIA"), model="ink-whisper").transcribe(b"\x00\x00", language="ru")
        assert r.text == "да"
        assert seen["u"].endswith("/stt")
        assert set(seen["h"]) == {"X-API-Key", "Cartesia-Version"}


class TestCartesiaTTS:
    def test_synthesize_normalizes(self, monkeypatch) -> None:
        seen = {}

        class Res:
            body = _streamed_wav(0.25)
            headers: dict = {}

        def fake(url, payload, timeout, headers):
            seen.update(url=url, payload=payload, headers=headers)
            return Res()

        monkeypatch.setattr("assistant.voice.cartesia_tts.post_json_for_bytes", fake)
        tts = CartesiaTTS(_pool("CARTESIA"), voices={"ru": "voice-ru"})
        result = tts.synthesize("Привет, мир.")
        assert result.success and result.duration == pytest.approx(0.25, abs=0.01)
        assert seen["url"].endswith("/tts/bytes")
        assert seen["payload"]["voice"] == {"mode": "id", "id": "voice-ru"}
        assert seen["payload"]["language"] == "ru"
        assert seen["payload"]["model_id"] == "sonic-3"
        assert seen["headers"]["Cartesia-Version"]

    def test_voice_lookup_cached(self, monkeypatch) -> None:
        lookups = []

        def fake_get(url, timeout, headers):
            lookups.append(url)
            return {"data": [{"id": "es-voice", "name": "Ana", "language": "es"}]}

        monkeypatch.setattr("assistant.voice.cartesia_tts.get_json", fake_get)
        tts = CartesiaTTS(_pool("CARTESIA"), voices={"ru": "voice-ru"})
        assert tts.voice_for("es") == "es-voice"
        assert tts.voice_for("es") == "es-voice"
        assert len(lookups) == 1 and "language=es" in lookups[0]

    def test_non_wav_is_error(self, monkeypatch) -> None:
        from assistant.llm.base import ProviderError

        class Res:
            body = b'{"error": "x"}'

        monkeypatch.setattr("assistant.voice.cartesia_tts.post_json_for_bytes", lambda *a, **k: Res())
        with pytest.raises(ProviderError):
            CartesiaTTS(_pool("CARTESIA"), voices={"en": "v"}).synthesize("hello", language="en")

    def test_rate_maps_to_speed(self) -> None:
        tts = CartesiaTTS(_pool("CARTESIA"))
        tts.set_rate(100)
        assert tts.speed == "slow"
        tts.set_rate(220)
        assert tts.speed == "fast"

    def test_language_detection(self) -> None:
        assert detect_language("Привет, как дела?") == "ru"
        assert detect_language("Привіт, як справи? Їжак") == "uk"
        assert detect_language("¿Cómo estás, mañana?") == "es"
        assert detect_language("Hello there") == "en"

    def test_split_for_speech(self) -> None:
        text = "**Жирный** текст. " + "Предложение номер два. " * 40
        chunks = split_for_speech(text)
        assert all(len(c) <= 400 for c in chunks)
        assert "**" not in "".join(chunks)
        assert len(chunks) > 1


class _STT(STTProvider):
    def __init__(self, name, result=None, exc=None, available=True):
        super().__init__(None)
        self.name, self._result, self._exc, self._available = name, result, exc, available
        self.calls = 0

    def is_available(self):
        return self._available

    def transcribe(self, audio_data, **kw):
        self.calls += 1
        if self._exc:
            raise self._exc
        return self._result


class _TTS(TTSProvider):
    def __init__(self, name, result=None, exc=None):
        super().__init__(None)
        self.name, self._result, self._exc = name, result, exc

    def is_available(self):
        return True

    def synthesize(self, text, **kw):
        if self._exc:
            raise self._exc
        return self._result


class TestFallbackRouters:
    def test_stt_falls_back(self) -> None:
        events = []
        groq = _STT("groq", exc=ProviderUnavailable("down"))
        cart = _STT("cartesia", result=STTResult(text="ок"))
        router = FallbackSTT([groq, cart], on_event=lambda k, d: events.append(k))
        assert router.transcribe(b"x").text == "ок"
        assert router.last_used == "cartesia" and events == ["stt_fallback"]

    def test_stt_skips_unavailable(self) -> None:
        down = _STT("groq", available=False)
        up = _STT("cartesia", result=STTResult(text="a"))
        assert FallbackSTT([down, up]).transcribe(b"x").text == "a"
        assert down.calls == 0

    def test_stt_all_fail(self) -> None:
        r = FallbackSTT([_STT("groq", exc=AuthError("401"))]).transcribe(b"x")
        assert r.text == "" and "groq" in r.error

    def test_tts_falls_back_to_offline(self) -> None:
        cloud = _TTS("cartesia", exc=RateLimited("429"))
        offline = _TTS("pyttsx3", result=TTSResult(success=True, audio_data=b"RIFF"))
        router = FallbackTTS([cloud, offline])
        assert router.synthesize("привет").success and router.last_used == "pyttsx3"

    def test_tts_unsuccessful_result_tries_next(self) -> None:
        bad = _TTS("cartesia", result=TTSResult(success=False, error="no voice"))
        good = _TTS("pyttsx3", result=TTSResult(success=True))
        assert FallbackTTS([bad, good]).synthesize("x").success
