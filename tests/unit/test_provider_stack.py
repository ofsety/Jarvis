"""Mock tests for the provider stack: secrets, key pool, adapters, factory.

No network: HTTP functions are monkeypatched. Live checks are in
tests/live (run with JARVIS_LIVE=1).
"""
from __future__ import annotations

import logging

import pytest

from assistant.config.providers import is_openrouter_free_id, load_config
from assistant.config.secrets import ApiKey, SecretStore, default_secrets_path, parse_env_text
from assistant.llm.base import (
    AuthError,
    BadResponse,
    Message,
    ModelNotFound,
    NoKeysAvailable,
    PaidEndpointBlocked,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
    ToolSpec,
    error_for_status,
)
from assistant.llm.keypool import KeyPool, KeyStatus, parse_duration
from assistant.llm.openai_compat import OpenAICompatibleProvider, message_to_wire

FAKE = {
    "GROQ_API_KEY_1": "gsk_test_value_one_000000000000000000000000",
    "GROQ_API_KEY_2": "gsk_test_value_two_000000000000000000000000",
}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _keys(n: int = 2, provider: str = "GROQ") -> list[ApiKey]:
    return [ApiKey(provider, i + 1, f"secret-value-{provider}-{i}") for i in range(n)]


# --- secrets -----------------------------------------------------------------


class TestSecrets:
    def test_default_path_uses_home(self, monkeypatch, tmp_path) -> None:
        monkeypatch.delenv("JARVIS_SECRETS_FILE", raising=False)
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        assert default_secrets_path() == tmp_path / ".config" / "jarvis" / "secrets.env"

    def test_many_keys_bom_crlf_quotes(self, tmp_path) -> None:
        f = tmp_path / "secrets.env"
        text = (
            '\ufeff# comment\r\n'
            'NVIDIA_API_KEY_1="nvapi-aaa"\r\n'
            "GROQ_API_KEY_1='gsk_one'\r\n"
            "export GROQ_API_KEY_2=gsk_two\r\n"
            "GROQ_API_KEY_10=gsk_ten\r\n"
            "CARTESIA_API_KEY_1=sk_car_x  # trailing comment\r\n"
            "TELEGRAM_API_ID=12345\r\n"
        )
        f.write_bytes(text.encode("utf-8"))
        store = SecretStore(f, environ={})
        assert store.summary() == {"CARTESIA": 1, "GROQ": 3, "NVIDIA": 1}
        groq = store.keys("groq")
        assert [k.index for k in groq] == [1, 2, 10]  # numeric order, not lexical
        assert groq[0].reveal() == "gsk_one"
        assert store.keys("CARTESIA")[0].reveal() == "sk_car_x"
        assert store.get("TELEGRAM_API_ID") == "12345"

    def test_unsupported_providers_ignored(self, tmp_path) -> None:
        f = tmp_path / "s.env"
        f.write_text("OPENAI_API_KEY_1=sk-x\nDEEPSEEK_API_KEY=sk-y\nGROQ_API_KEY_1=g\n", encoding="utf-8")
        store = SecretStore(f, environ={"ELEVENLABS_API_KEY": "el"})
        assert store.providers() == ["GROQ"]

    def test_duplicate_values_deduped(self, tmp_path) -> None:
        f = tmp_path / "s.env"
        f.write_text("GROQ_API_KEY_1=same\nGROQ_API_KEY_2=same\n", encoding="utf-8")
        assert len(SecretStore(f, environ={}).keys("GROQ")) == 1

    def test_file_wins_over_env(self, tmp_path) -> None:
        f = tmp_path / "s.env"
        f.write_text("GROQ_API_KEY_1=from-file\n", encoding="utf-8")
        store = SecretStore(f, environ={"GROQ_API_KEY_1": "from-env", "GROQ_API_KEY_2": "env-two"})
        values = sorted(k.reveal() for k in store.keys("GROQ"))
        assert values == ["env-two", "from-file"]

    def test_missing_file_is_not_an_exception(self, tmp_path) -> None:
        store = SecretStore(tmp_path / "nope.env", environ={})
        assert store.summary() == {} and "not found" in store.error

    def test_values_never_in_repr_or_str(self, tmp_path) -> None:
        f = tmp_path / "s.env"
        f.write_text(f"GROQ_API_KEY_1={FAKE['GROQ_API_KEY_1']}\n", encoding="utf-8")
        store = SecretStore(f, environ={})
        key = store.keys("GROQ")[0]
        for text in (repr(key), str(key), repr(store), key.masked, key.label, str(key.snapshot()
                                                                               if hasattr(key, "snapshot") else "")):
            assert FAKE["GROQ_API_KEY_1"] not in text
        assert key.label == "GROQ #1"
        assert len(key.fingerprint) == 8

    def test_log_redaction_of_registered_secret(self, tmp_path) -> None:
        from assistant.config.logging import redact

        f = tmp_path / "s.env"
        f.write_text("CARTESIA_API_KEY_1=plainvalue-without-known-prefix-123\n", encoding="utf-8")
        SecretStore(f, environ={})
        out = redact("request failed with key plainvalue-without-known-prefix-123")
        assert "plainvalue-without-known-prefix-123" not in out

    def test_parse_env_text_edge_cases(self) -> None:
        parsed = parse_env_text('A=1\n\n#x\nB = "two words"\nC\nD=\n')
        assert parsed["A"] == "1" and parsed["B"] == "two words"
        assert "C" not in parsed


# --- errors and durations ---------------------------------------------------


class TestErrors:
    @pytest.mark.parametrize(
        ("code", "detail", "cls"),
        [
            (401, "bad key", AuthError),
            (403, "forbidden", AuthError),
            (402, "insufficient", QuotaExhausted),
            (429, "rate limit reached", RateLimited),
            (429, "You exceeded your current quota", QuotaExhausted),
            (404, "model not found", ModelNotFound),
            (503, "overloaded", ProviderUnavailable),
            (500, "boom", ProviderUnavailable),
        ],
    )
    def test_status_mapping(self, code, detail, cls) -> None:
        assert isinstance(error_for_status(code, detail), cls)

    def test_retry_after_header(self) -> None:
        err = error_for_status(429, "slow down", {"Retry-After": "7"})
        assert err.retry_after == 7.0

    @pytest.mark.parametrize(("wait", "seconds"), [("6.488571428s", 6.49), ("7m12s", 432.0), ("380ms", 0.38)])
    def test_groq_minute_limit_is_a_short_pause(self, wait, seconds) -> None:
        """The message mentions billing; taken for an empty account it switched the key off for an hour."""
        err = error_for_status(429, f"Rate limit reached: Limit 7000, Used 5410. Please try again in {wait}. "
                                    "Need more tokens? Upgrade at https://console.groq.com/settings/billing")
        assert type(err) is RateLimited and err.retry_after == pytest.approx(seconds, abs=0.01)

    def test_parse_duration(self) -> None:
        assert parse_duration("14m24s") == pytest.approx(864.0)
        assert parse_duration("2.5s") == pytest.approx(2.5)
        assert parse_duration("120ms") == pytest.approx(0.12)
        assert parse_duration("") is None


# --- key pool ----------------------------------------------------------------


class TestKeyPool:
    def test_rotates_on_rate_limit(self) -> None:
        clock = Clock()
        pool = KeyPool("GROQ", _keys(2), clock=clock)
        used: list[int] = []

        def fn(key: ApiKey):
            used.append(key.index)
            if key.index == 1:
                raise RateLimited("429", status=429, retry_after=30)
            return "ok"

        assert pool.call(fn) == "ok"
        assert used == [1, 2]
        snap = {s["label"]: s for s in pool.snapshot()}
        assert snap["GROQ #1"]["status"] == KeyStatus.COOLING.value
        # The cooling key is skipped until its cooldown passes.
        used.clear()
        pool.call(fn)
        assert used == [2]
        clock.t += 31  # cooldown over: key 1 is back in rotation

        def only_one(key: ApiKey):
            if key.index == 2:
                raise RateLimited("429", status=429, retry_after=30)
            return key.index

        assert pool.call(only_one) == 1

    def test_invalid_key_disabled_for_session(self) -> None:
        pool = KeyPool("GROQ", _keys(2), clock=Clock())

        def fn(key: ApiKey):
            if key.index == 1:
                raise AuthError("401", status=401)
            return key.index

        assert pool.call(fn) == 2
        assert pool.call(fn) == 2
        pool.reset()  # manual re-check keeps invalid keys disabled
        assert pool.call(fn) == 2
        assert pool.snapshot()[0]["status"] == KeyStatus.INVALID.value

    def test_quota_cools_for_an_hour(self) -> None:
        clock = Clock()
        pool = KeyPool("GROQ", _keys(1), clock=clock)
        with pytest.raises(QuotaExhausted):
            pool.call(lambda k: (_ for _ in ()).throw(QuotaExhausted("402", status=402)))
        assert not pool.has_usable_key()
        assert pool.next_ready_in() == pytest.approx(3600, abs=1)
        with pytest.raises(NoKeysAvailable):
            pool.call(lambda k: "never")

    def test_exponential_backoff(self) -> None:
        clock = Clock()
        pool = KeyPool("NVIDIA", _keys(1, "NVIDIA"), clock=clock)
        delays = []
        for _ in range(4):
            with pytest.raises(ProviderUnavailable):
                pool.call(lambda k: (_ for _ in ()).throw(ProviderUnavailable("503", status=503)))
            delays.append(pool.next_ready_in())
            clock.t += delays[-1] + 0.01
        assert delays == pytest.approx([2, 4, 8, 16], abs=0.05)

    def test_request_errors_do_not_burn_keys(self) -> None:
        pool = KeyPool("GROQ", _keys(2), clock=Clock())
        calls: list[int] = []

        def fn(key: ApiKey):
            calls.append(key.index)
            raise ModelNotFound("404", status=404)

        with pytest.raises(ModelNotFound):
            pool.call(fn)
        assert calls == [1]
        assert all(s["status"] == "ok" for s in pool.snapshot())

    def test_headers_exhausted_requests_cool_until_reset(self) -> None:
        clock = Clock()
        pool = KeyPool("GROQ", _keys(2), clock=clock)

        class R:
            headers = {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "1m"}

        pool.call(lambda k: R())
        assert pool.snapshot()[0]["status"] == "cooling"
        assert pool.call(lambda k: k.index) == 2

    def test_token_budget_skips_key(self) -> None:
        clock = Clock()
        pool = KeyPool("GROQ", _keys(2), clock=clock)

        class R:
            headers = {"x-ratelimit-remaining-tokens": "100", "x-ratelimit-reset-tokens": "30s"}

        pool.call(lambda k: R())
        assert pool.call(lambda k: k.index, needed_tokens=5000) == 2

    def test_snapshot_has_no_secret(self) -> None:
        pool = KeyPool("GROQ", _keys(1), clock=Clock())
        assert "secret-value" not in repr(pool.snapshot())

    def test_events_reported(self) -> None:
        events: list[tuple[str, dict]] = []
        pool = KeyPool("GROQ", _keys(2), clock=Clock(), on_event=lambda k, d: events.append((k, d)))
        pool.call(lambda k: (_ for _ in ()).throw(RateLimited("x", retry_after=1)) if k.index == 1 else 1)
        assert events and events[0][0] == "key_status" and events[0][1]["provider"] == "GROQ"


# --- OpenAI-compatible adapter ----------------------------------------------


def _ok_reply(content="готово", tool_calls=None):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
        msg["content"] = None
    return {"choices": [{"message": msg, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3}}


class TestOpenAICompat:
    def _provider(self, pool=None, **kw):
        return OpenAICompatibleProvider(
            provider_id="groq", model="openai/gpt-oss-120b", base_url="https://api.groq.com/openai/v1",
            key_pool=pool or KeyPool("GROQ", _keys(2), clock=Clock()), **kw,
        )

    def test_payload_and_auth_header(self, monkeypatch) -> None:
        seen = {}

        def fake_post(url, payload, timeout, headers):
            seen.update(url=url, payload=payload, headers=headers)
            return _ok_reply(), {}

        monkeypatch.setattr("assistant.llm.openai_compat.post_json_ex", fake_post)
        tool = ToolSpec(name="get_time", description="time", parameters={"type": "object", "properties": {}})
        resp = self._provider().generate([Message("user", "привет")], [tool])
        assert resp.message.content == "готово"
        assert seen["url"].endswith("/chat/completions")
        assert seen["headers"]["Authorization"] == "Bearer secret-value-GROQ-0"
        assert seen["payload"]["tools"][0]["function"]["name"] == "get_time"

    def test_tool_calls_parsed(self, monkeypatch) -> None:
        calls = [{"id": "c1", "type": "function", "function": {"name": "calc", "arguments": '{"x":1}'}}]
        monkeypatch.setattr("assistant.llm.openai_compat.post_json_ex",
                            lambda *a, **k: (_ok_reply(tool_calls=calls), {}))
        resp = self._provider().generate([Message("user", "x")])
        assert resp.message.tool_calls[0].name == "calc"
        assert resp.message.tool_calls[0].id == "c1"

    def test_key_rotation_inside_adapter(self, monkeypatch) -> None:
        auth_seen = []

        def fake_post(url, payload, timeout, headers):
            auth_seen.append(headers["Authorization"])
            if len(auth_seen) == 1:
                raise RateLimited("429", status=429, retry_after=60)
            return _ok_reply(), {}

        monkeypatch.setattr("assistant.llm.openai_compat.post_json_ex", fake_post)
        assert self._provider().generate([Message("user", "x")]).message.content == "готово"
        assert len(set(auth_seen)) == 2

    def test_model_missing_marks_unavailable(self, monkeypatch) -> None:
        def fake_post(*a, **k):
            raise ModelNotFound("404", status=404)

        monkeypatch.setattr("assistant.llm.openai_compat.post_json_ex", fake_post)
        p = self._provider()
        with pytest.raises(ModelNotFound):
            p.generate([Message("user", "x")])
        assert p.model_missing and not p.is_available()

    def test_no_tools_when_model_lacks_them(self, monkeypatch) -> None:
        from assistant.llm.base import Capabilities

        seen = {}
        monkeypatch.setattr("assistant.llm.openai_compat.post_json_ex",
                            lambda url, payload, **k: (seen.update(p=payload), (_ok_reply(), {}))[1])
        p = self._provider(capabilities=Capabilities(supports_tools=False))
        p.generate([Message("user", "x")], [ToolSpec("t", "d", {"type": "object"})])
        assert "tools" not in seen["p"]

    def test_wire_format(self) -> None:
        from assistant.llm.base import ToolCall

        assistant = Message("assistant", "", tool_calls=(ToolCall(id="1", name="t", arguments_json='{"a": 1}'),))
        wire = message_to_wire(assistant)
        assert wire["content"] is None and wire["tool_calls"][0]["function"]["name"] == "t"
        tool = message_to_wire(Message("tool", "res", tool_call_id="1", name="t"))
        assert tool["tool_call_id"] == "1"
        assert "tool_call_id" not in message_to_wire(Message("user", "hi"))

    def test_empty_choices_is_bad_response(self, monkeypatch) -> None:
        monkeypatch.setattr("assistant.llm.openai_compat.post_json_ex", lambda *a, **k: ({"choices": []}, {}))
        with pytest.raises(BadResponse):
            self._provider().generate([Message("user", "x")])


# --- OpenRouter free-only guard ---------------------------------------------


class TestOpenRouterFreeGuard:
    def test_free_ids(self) -> None:
        assert is_openrouter_free_id("z-ai/glm-5.3:free")
        assert is_openrouter_free_id("openrouter/free")
        assert not is_openrouter_free_id("anthropic/claude-opus")
        assert not is_openrouter_free_id("openai/gpt-free-mini")

    def test_paid_model_blocked(self) -> None:
        from assistant.llm.openrouter import OpenRouterProvider

        with pytest.raises(PaidEndpointBlocked):
            OpenRouterProvider(model="openai/gpt-5", key_pool=KeyPool("OPENROUTER", _keys(1, "OPENROUTER")))

    def test_free_model_allowed(self) -> None:
        from assistant.llm.openrouter import OpenRouterProvider

        p = OpenRouterProvider(model="z-ai/glm-5.3:free", key_pool=KeyPool("OPENROUTER", _keys(1, "OPENROUTER")))
        assert p.name == "openrouter:z-ai/glm-5.3:free"

    def test_zero_priced_catalog_check(self) -> None:
        from assistant.llm.openrouter import is_zero_priced

        assert is_zero_priced({"pricing": {"prompt": "0", "completion": "0"}})
        assert not is_zero_priced({"pricing": {"prompt": "0.000001", "completion": "0"}})


# --- factory -----------------------------------------------------------------


@pytest.fixture()
def no_user_config(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_CONFIG_FILE", str(tmp_path / "absent.toml"))


class TestFactory:
    def test_chain_statuses(self, tmp_path, no_user_config) -> None:
        from assistant.llm.factory import build_providers

        f = tmp_path / "s.env"
        f.write_text("GROQ_API_KEY_1=g1\nGROQ_API_KEY_2=g2\n", encoding="utf-8")
        cfg = load_config()
        cfg.raw["llm"]["chain"] = [
            "groq:openai/gpt-oss-120b", "nvidia:nvidia/nemotron-3-ultra-550b-a55b",
            "openrouter:openai/gpt-5", "openrouter:z-ai/glm-5.3:free",
        ]
        ps = build_providers(cfg, SecretStore(f, environ={}))
        status = {e.ref: e.status for e in ps.chain}
        assert status["groq:openai/gpt-oss-120b"] == "ready"
        assert status["nvidia:nvidia/nemotron-3-ultra-550b-a55b"] == "no_keys"
        assert status["openrouter:openai/gpt-5"] == "blocked_paid"
        assert status["openrouter:z-ai/glm-5.3:free"] == "no_keys"
        assert [p.name for p in ps.llm_providers] == ["groq:openai/gpt-oss-120b"]
        assert len(ps.pool("groq")) == 2

    def test_router_order_follows_chain(self, tmp_path, no_user_config) -> None:
        from assistant.llm.factory import build_providers

        f = tmp_path / "s.env"
        f.write_text("GROQ_API_KEY_1=g1\nNVIDIA_API_KEY_1=n1\n", encoding="utf-8")
        cfg = load_config()
        cfg.raw["llm"]["chain"] = ["nvidia:nvidia/nemotron-3-ultra-550b-a55b", "groq:openai/gpt-oss-120b"]
        router = build_providers(cfg, SecretStore(f, environ={})).build_router()
        assert [p.name for p in router.provider_chain([Message("user", "x")])] == [
            "nvidia:nvidia/nemotron-3-ultra-550b-a55b", "groq:openai/gpt-oss-120b"]

    def test_allow_paid_defaults_false(self, no_user_config) -> None:
        assert load_config().allow_paid is False

    def test_no_secret_in_logs(self, tmp_path, no_user_config, caplog) -> None:
        from assistant.llm.factory import build_providers

        f = tmp_path / "s.env"
        f.write_text("GROQ_API_KEY_1=zz-very-secret-zz\n", encoding="utf-8")
        with caplog.at_level(logging.DEBUG):
            build_providers(load_config(), SecretStore(f, environ={}))
        assert "zz-very-secret-zz" not in caplog.text
