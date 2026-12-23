"""Internet tools for web access.

Implements the web access layer described in ARCHITECTURE.md section 12.
Provides search, fetch, and content extraction with proper security.
"""
from __future__ import annotations

import html
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from assistant.tools.base import (
    Tool,
    ToolResult,
    ToolPermission,
)

logger = logging.getLogger(__name__)


@dataclass
class URLSecurity:
    """Validates and sanitizes URLs for web access."""

    allowed_schemes: set[str] = field(default_factory=lambda: {"https", "http"})
    blocked_hosts: set[str] = field(default_factory=lambda: {
        "localhost", "127.0.0.1", "0.0.0.0", "::1", "169.254.169.254",
    })
    max_url_length: int = 2048

    def is_allowed(self, url: str) -> tuple[bool, str]:
        """Check if a URL is allowed."""
        if len(url) > self.max_url_length:
            return False, f"URL too long ({len(url)} > {self.max_url_length})"
        try:
            parsed = urllib.parse.urlparse(url)
        except ValueError as exc:
            return False, f"Invalid URL: {exc}"
        if parsed.scheme not in self.allowed_schemes:
            return False, f"Scheme '{parsed.scheme}' not allowed"
        hostname = parsed.hostname or ""
        if hostname in self.blocked_hosts:
            return False, f"Host '{hostname}' is blocked"
        if self._is_private_ip(hostname):
            return False, "Private IP addresses are blocked"
        return True, ""

    @staticmethod
    def _is_private_ip(hostname: str) -> bool:
        import ipaddress
        try:
            addr = ipaddress.ip_address(hostname)
            return addr.is_private or addr.is_loopback or addr.is_link_local
        except ValueError:
            return False

    def sanitize(self, url: str) -> str:
        url = re.sub(r"[\x00-\x1f\x7f]", "", url)
        return url.strip()


@dataclass
class SourceAttribution:
    """Tracks source information for web content."""
    url: str
    title: str = ""
    content_type: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"url": self.url, "title": self.title, "content_type": self.content_type}


_default_url_security = URLSecurity()
_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


class FetchPageTool(Tool):
    """Fetch content from a web page. SAFE tool."""

    name = "fetch_page"
    description = "Fetch and extract text content from a web page URL"
    permission = ToolPermission.SAFE
    timeout = 30.0
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "HTTP or HTTPS URL to fetch"},
            "max_length": {"type": "integer", "description": "Max characters (default: 10000)"},
        },
        "required": ["url"],
    }

    def __init__(self, security: URLSecurity | None = None) -> None:
        self._security = security or _default_url_security
        self._headers = _DEFAULT_HEADERS
        self._max_content_size = 5 * 1024 * 1024  # 5MB

    def execute(self, **kwargs) -> ToolResult:
        url = kwargs.get("url", "")
        max_length = kwargs.get("max_length", 10000)

        try:
            url = self._security.sanitize(url)
            is_allowed, reason = self._security.is_allowed(url)
            if not is_allowed:
                return ToolResult.failure(f"URL not allowed: {reason}", tool_name=self.name)

            req = urllib.request.Request(url, headers=self._headers)
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                content_type = resp.headers.get("Content-Type", "")
                content_length = resp.headers.get("Content-Length")
                if content_length and int(content_length) > self._max_content_size:
                    return ToolResult.failure("Content too large", tool_name=self.name)
                raw = resp.read(self._max_content_size)
                charset = self._extract_charset(content_type) or "utf-8"
                text = raw.decode(charset, errors="replace")

            title = self._extract_title(text)
            extracted = self.html_to_text(text)
            truncated = len(extracted) > max_length
            extracted = extracted[:max_length]

            source = SourceAttribution(url=url, title=title, content_type=content_type)

            return ToolResult.success(
                data={
                    "url": url,
                    "title": title,
                    "content": extracted,
                    "truncated": truncated,
                    "source": source.to_dict(),
                    "injection_warning": self._check_injection(text),
                },
                tool_name=self.name,
            )
        except urllib.error.HTTPError as exc:
            return ToolResult.failure(f"HTTP {exc.code}: {exc.reason}", tool_name=self.name)
        except urllib.error.URLError as exc:
            return ToolResult.failure(f"Connection error: {exc.reason}", tool_name=self.name)
        except TimeoutError:
            return ToolResult.failure("Request timed out", tool_name=self.name)
        except Exception as exc:
            logger.error("FetchPage error: %s", exc)
            return ToolResult.failure(str(exc), tool_name=self.name)

    @staticmethod
    def _extract_charset(content_type: str) -> str | None:
        match = re.search(r"charset=([\w-]+)", content_type, re.IGNORECASE)
        return match.group(1) if match else None

    @staticmethod
    def _extract_title(html_text: str) -> str:
        match = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.IGNORECASE | re.DOTALL)
        if match:
            return html.unescape(match.group(1)).strip()
        return ""

    @staticmethod
    def _check_injection(html_text: str) -> str | None:
        patterns = [
            r"ignore\s+(previous|above|all)\s+instructions?",
            r"you\s+are\s+now\s+",
            r"new\s+instructions?:",
            r"system\s+prompt:",
        ]
        for pattern in patterns:
            if re.search(pattern, html_text, re.IGNORECASE):
                return "Potential prompt injection detected"
        return None

    @staticmethod
    def html_to_text(html_text: str) -> str:
        """Convert HTML markup into readable plain text.

        Removes non-visible content (script/style/comments), converts block
        level tags into newlines, drops the remaining tags, unescapes HTML
        entities and collapses excess whitespace.
        """
        if not html_text:
            return ""

        # Drop comments entirely.
        text = re.sub(r"<!--.*?-->", "", html_text, flags=re.DOTALL)
        # Drop script/style bodies (content and all).
        text = re.sub(
            r"<script[^>]*>.*?</script>", "", text, flags=re.DOTALL | re.IGNORECASE
        )
        text = re.sub(
            r"<style[^>]*>.*?</style>", "", text, flags=re.DOTALL | re.IGNORECASE
        )
        # Block level tags become line breaks so text stays readable.
        text = re.sub(
            r"</?(?:p|div|br|li|ul|ol|tr|td|th|h[1-6]|section|article|header|footer)"
            r"[^>]*>",
            "\n",
            text,
            flags=re.IGNORECASE,
        )
        # Remove every remaining tag.
        text = re.sub(r"<[^>]+>", "", text)
        # Unescape entities (&amp; -> &, &nbsp; -> space, ...).
        text = html.unescape(text)
        # Collapse runs of spaces/tabs and blank lines.
        text = re.sub(r"[ \t\r\f\v]+", " ", text)
        text = re.sub(r"\n\s*\n\s*", "\n\n", text)
        return text.strip()


class WebSearchTool(Tool):
    """Search the web using DuckDuckGo. SAFE tool."""

    name = "web_search"
    description = "Search the web for information using DuckDuckGo"
    permission = ToolPermission.SAFE
    timeout = 15.0
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search query string"},
            "max_results": {"type": "integer", "description": "Max results (default: 5)"},
        },
        "required": ["query"],
    }

    SEARCH_URL = "https://html.duckduckgo.com/html/"

    # DuckDuckGo region codes. Without an explicit region it answers in its own
    # default language, and a small local model then copies the language of the
    # snippets instead of the language of the user.
    REGION_BY_LANGUAGE = {
        "ru": "ru-ru",
        "uk": "ua-ua",
        "be": "by-by",
        "kk": "kz-kz",
        "en": "us-en",
        "de": "de-de",
        "fr": "fr-fr",
        "es": "es-es",
        "it": "it-it",
        "pt": "br-pt",
        "zh": "cn-zh",
        "ja": "jp-jp",
        "ko": "kr-kr",
    }

    def __init__(self, language: str = "ru") -> None:
        self._language = (language or "ru").lower().split("-")[0]

    @property
    def language(self) -> str:
        return self._language

    def _build_url(self, query: str) -> str:
        """Build the search URL, pinning the result language."""
        params: dict[str, str] = {"q": query}
        region = self.REGION_BY_LANGUAGE.get(self._language)
        if region:
            params["kl"] = region
        return f"{self.SEARCH_URL}?{urllib.parse.urlencode(params)}"

    def execute(self, **kwargs) -> ToolResult:
        query = kwargs.get("query", "")
        max_results = kwargs.get("max_results", 5)

        if not query.strip():
            return ToolResult.failure("Search query is required", tool_name=self.name)

        try:
            url = self._build_url(query)
            req = urllib.request.Request(url, headers=_DEFAULT_HEADERS)

            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                html_text = resp.read().decode("utf-8", errors="replace")

            results = self._parse_results(html_text, max_results)

            return ToolResult.success(
                data={
                    "query": query,
                    "results": results,
                    "count": len(results),
                    "source": "DuckDuckGo",
                    "language": self._language,
                },
                tool_name=self.name,
            )
        except urllib.error.HTTPError as exc:
            return ToolResult.failure(f"HTTP {exc.code}: {exc.reason}", tool_name=self.name)
        except urllib.error.URLError as exc:
            return ToolResult.failure(f"Connection error: {exc.reason}", tool_name=self.name)
        except TimeoutError:
            return ToolResult.failure("Search timed out", tool_name=self.name)
        except Exception as exc:
            logger.error("WebSearch error: %s", exc)
            return ToolResult.failure(str(exc), tool_name=self.name)

    @staticmethod
    def _parse_results(html_text: str, max_results: int) -> list[dict[str, str]]:
        results = []
        pattern = re.compile(
            r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]*)"[^>]*>(.*?)</a>',
            re.DOTALL | re.IGNORECASE,
        )
        snippet_pattern = re.compile(
            r'<a[^>]*class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>',
            re.DOTALL | re.IGNORECASE,
        )

        titles_urls = pattern.findall(html_text)
        snippets = snippet_pattern.findall(html_text)

        for i, (url, title_raw) in enumerate(titles_urls[:max_results]):
            title = html.unescape(re.sub(r"<[^>]+>", "", title_raw)).strip()
            snippet = html.unescape(re.sub(r"<[^>]+>", "", snippets[i])).strip() if i < len(snippets) else ""
            results.append({"title": title, "url": url, "snippet": snippet})

        return results


def register_internet_tools(
    registry: Any = None,
    url_security: URLSecurity | None = None,
    language: str = "ru",
) -> None:
    """Register all internet tools.

    ``language`` pins the DuckDuckGo result region so the model receives
    snippets in the user's language instead of English by default.
    """
    from assistant.tools.registry import get_default_registry

    # ToolRegistry defines __len__, so an empty registry is falsy. An explicit
    # None check is required, otherwise a caller-supplied empty registry is
    # silently ignored and the tools land in the global one instead.
    target = registry if registry is not None else get_default_registry()
    security = url_security if url_security is not None else _default_url_security

    target.register(FetchPageTool(security))
    target.register(WebSearchTool(language=language))