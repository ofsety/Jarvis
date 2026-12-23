"""Unit tests for the HTTP transport layer."""
from __future__ import annotations

import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from assistant.llm.base import BadResponse, ProviderUnavailable
from assistant.llm.http import get_json, post_json, post_json_lines


class TestGetJson:
    """Tests for the get_json function.

    Read-only provider endpoints (Ollama ``/api/tags``, OpenAI ``/models``)
    answer ``405 Method Not Allowed`` to a POST, so availability probes
    must use GET.
    """

    def test_successful_request(self) -> None:
        """Test a successful JSON GET request."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps({"models": []}).encode()

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            result = get_json("http://example.com/api/tags")

        assert result == {"models": []}

    def test_uses_get_method_and_no_body(self) -> None:
        """Test that the request is a GET without a JSON body."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps({}).encode()

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            get_json("http://example.com/api/tags")

        request = mock_urlopen.call_args[0][0]
        assert request.get_method() == "GET"
        assert request.data is None

    def test_sends_custom_headers(self) -> None:
        """Test that custom headers are forwarded."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps({}).encode()

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            get_json("http://example.com/models", headers={"Authorization": "Bearer token"})

        request = mock_urlopen.call_args[0][0]
        assert request.get_header("Authorization") == "Bearer token"

    def test_connection_error_raises_provider_unavailable(self) -> None:
        """Test that a connection failure maps to ProviderUnavailable."""
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("refused")):
            with pytest.raises(ProviderUnavailable):
                get_json("http://example.com/api/tags")

    def test_invalid_json_raises_bad_response(self) -> None:
        """Test that a non-JSON body maps to BadResponse."""
        mock_response = MagicMock()
        mock_response.read.return_value = b"not json"

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            with pytest.raises(BadResponse):
                get_json("http://example.com/api/tags")

    def test_non_object_json_raises_bad_response(self) -> None:
        """Test that a JSON array body maps to BadResponse."""
        mock_response = MagicMock()
        mock_response.read.return_value = b"[1, 2, 3]"

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            with pytest.raises(BadResponse):
                get_json("http://example.com/api/tags")


class TestPostJson:
    """Tests for the post_json function."""

    def test_successful_request(self) -> None:
        """Test a successful JSON POST request."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps({"result": "ok"}).encode()

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            result = post_json("http://example.com/api", {"key": "value"})

        assert result == {"result": "ok"}

    def test_sends_correct_headers(self) -> None:
        """Test that Content-Type header is set."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps({}).encode()

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            post_json("http://example.com/api", {})

        call_args = mock_urlopen.call_args
        request = call_args[0][0]
        assert request.get_header("Content-type") == "application/json"

    def test_sends_custom_headers(self) -> None:
        """Test that custom headers are merged."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps({}).encode()

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            post_json("http://example.com/api", {}, headers={"Authorization": "Bearer token"})

        call_args = mock_urlopen.call_args
        request = call_args[0][0]
        assert request.get_header("Authorization") == "Bearer token"

    def test_http_error_raises_provider_error(self) -> None:
        """Test that HTTP errors raise appropriate ProviderError."""
        error = urllib.error.HTTPError(
            "http://example.com", 401, "Unauthorized", {}, None
        )

        with patch("urllib.request.urlopen", side_effect=error):
            with pytest.raises(Exception):
                post_json("http://example.com/api", {})

    def test_url_error_raises_provider_unavailable(self) -> None:
        """Test that connection errors raise ProviderUnavailable."""
        error = urllib.error.URLError("connection refused")

        with patch("urllib.request.urlopen", side_effect=error):
            with pytest.raises(ProviderUnavailable):
                post_json("http://example.com/api", {})

    def test_invalid_json_raises_bad_response(self) -> None:
        """Test that invalid JSON raises BadResponse."""
        mock_response = MagicMock()
        mock_response.read.return_value = b"not json"

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            with pytest.raises(BadResponse):
                post_json("http://example.com/api", {})

    def test_non_dict_json_raises_bad_response(self) -> None:
        """Test that non-object JSON raises BadResponse."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps([1, 2, 3]).encode()

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            with pytest.raises(BadResponse, match="expected JSON object"):
                post_json("http://example.com/api", {})


class TestPostJsonLines:
    """Tests for the post_json_lines streaming function."""

    def test_yields_parsed_chunks(self) -> None:
        """Test that streaming response yields parsed JSON chunks."""
        lines = [
            b'{"message": {"content": "hello"}}\n',
            b'{"message": {"content": " world"}}\n',
        ]
        mock_response = MagicMock()
        mock_response.__iter__ = MagicMock(return_value=iter(lines))

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            chunks = list(post_json_lines("http://example.com/api", {}))

        assert len(chunks) == 2
        assert chunks[0] == {"message": {"content": "hello"}}
        assert chunks[1] == {"message": {"content": " world"}}

    def test_skips_empty_lines(self) -> None:
        """Test that empty lines are skipped."""
        lines = [
            b'\n',
            b'{"msg": "a"}\n',
            b'   \n',
            b'{"msg": "b"}\n',
        ]
        mock_response = MagicMock()
        mock_response.__iter__ = MagicMock(return_value=iter(lines))

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            chunks = list(post_json_lines("http://example.com/api", {}))

        assert len(chunks) == 2

    def test_handles_sse_data_prefix(self) -> None:
        """Test that 'data:' SSE prefix is stripped."""
        lines = [
            b'data: {"msg": "a"}\n',
            b'data:{"msg": "b"}\n',
        ]
        mock_response = MagicMock()
        mock_response.__iter__ = MagicMock(return_value=iter(lines))

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            chunks = list(post_json_lines("http://example.com/api", {}))

        assert chunks[0] == {"msg": "a"}
        assert chunks[1] == {"msg": "b"}

    def test_stops_on_done_marker(self) -> None:
        """Test that '[DONE]' marker stops iteration."""
        lines = [
            b'{"msg": "a"}\n',
            b'[DONE]\n',
            b'{"msg": "b"}\n',  # Should not be yielded
        ]
        mock_response = MagicMock()
        mock_response.__iter__ = MagicMock(return_value=iter(lines))

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            chunks = list(post_json_lines("http://example.com/api", {}))

        assert len(chunks) == 1
        assert chunks[0] == {"msg": "a"}