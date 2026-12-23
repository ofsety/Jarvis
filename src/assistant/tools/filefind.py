"""«Найди тот pdf с договором, который я скачал на прошлой неделе».

The model turns the description into keywords, a file kind, an extension
and a date range; the Windows Search index answers in a fraction of a
second (names and, for indexed documents, contents). Without the index the
tool walks Desktop, Documents and Downloads by name. Program folders
(.venv, node_modules, AppData…) are skipped.
"""
from __future__ import annotations

import os
import re
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission, ToolResult

SKIP_PARTS = ("\\.venv\\", "\\node_modules\\", "\\site-packages\\", "\\appdata\\", "\\.git\\", "\\__pycache__\\",
              "\\$recycle.bin\\", "\\windows\\")
KINDS = {"document": "document", "picture": "picture", "music": "music", "video": "video", "folder": "folder",
         "program": "program", "archive": "compressed"}
FALLBACK_EXT = {"document": {".pdf", ".doc", ".docx", ".txt", ".odt", ".rtf", ".xls", ".xlsx", ".ppt", ".pptx", ".md"},
                "picture": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".bmp"},
                "music": {".mp3", ".flac", ".wav", ".ogg", ".m4a"}, "video": {".mp4", ".mkv", ".avi", ".mov", ".webm"},
                "archive": {".zip", ".rar", ".7z", ".tar", ".gz"}}


def _skipped(path: str) -> bool:
    low = path.lower() + "\\"
    return any(s in low for s in SKIP_PARTS) or re.search(r"\\\.[^\\]+\\", low) is not None


def _q(text: str) -> str:
    return text.replace("'", "''")


def build_query(words: list[str], kind: str, ext: str, after: datetime | None, before: datetime | None,
                scope: str, limit: int) -> str:
    where = [f"SCOPE='file:{_q(scope.replace(os.sep, '/'))}'"]
    for w in words:
        w = re.sub(r"[\"*%]", "", w).strip()
        if w:
            where.append(f"(System.FileName LIKE '%{_q(w)}%' OR CONTAINS(*, '\"{_q(w)}*\"'))")
    if kind in KINDS:
        where.append(f"System.Kind = '{KINDS[kind]}'")
    if ext:
        where.append(f"System.FileExtension = '.{_q(ext.lstrip('.').lower())}'")
    if after:
        where.append(f"System.DateModified >= '{after:%Y-%m-%d %H:%M:%S}'")
    if before:
        where.append(f"System.DateModified < '{before:%Y-%m-%d %H:%M:%S}'")
    return (f"SELECT TOP {int(limit) * 3} System.ItemUrl, System.DateModified, System.Size "
            f"FROM SystemIndex WHERE {' AND '.join(where)} ORDER BY System.DateModified DESC")


def search_index(query: str) -> list[dict[str, Any]]:
    import win32com.client  # type: ignore

    conn = win32com.client.Dispatch("ADODB.Connection")
    conn.Open("Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
    rs = win32com.client.Dispatch("ADODB.Recordset")
    rs.Open(query, conn)
    out = []
    try:
        while not rs.EOF:
            modified = rs.Fields.Item("System.DateModified").Value
            url = str(rs.Fields.Item("System.ItemUrl").Value or "")
            # ItemPathDisplay is localized («C:\\Користувачі\\…»); the URL holds the real path
            path = urllib.parse.unquote(url[5:] if url.lower().startswith("file:") else url).replace("/", "\\")
            out.append({"path": path,
                        "modified": str(modified)[:16] if modified else "",
                        "size": rs.Fields.Item("System.Size").Value})
            rs.MoveNext()
    finally:
        rs.Close()
        conn.Close()
    return out


def walk_folders(folders: list[Path], words: list[str], kind: str, ext: str, after: datetime | None,
                 before: datetime | None, limit: int, max_entries: int = 40000) -> list[dict[str, Any]]:
    words_l = [w.lower().replace("ё", "е") for w in words if w.strip()]
    exts = {"." + ext.lstrip(".").lower()} if ext else FALLBACK_EXT.get(kind, set())
    found, seen = [], 0
    for root in folders:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d.lower() not in
                           ("node_modules", "appdata", "__pycache__", "site-packages")]
            for name in filenames:
                seen += 1
                if seen > max_entries:
                    break
                low = name.lower().replace("ё", "е")
                if words_l and not all(w in low for w in words_l):
                    continue
                if exts and Path(low).suffix not in exts:
                    continue
                path = Path(dirpath) / name
                try:
                    st = path.stat()
                except OSError:
                    continue
                mtime = datetime.fromtimestamp(st.st_mtime)
                if (after and mtime < after) or (before and mtime >= before):
                    continue
                found.append({"path": str(path), "modified": f"{mtime:%Y-%m-%d %H:%M}", "size": st.st_size})
    found.sort(key=lambda f: f["modified"], reverse=True)
    return found[:limit]


class FileFindTool(Tool):
    name = "file_find"
    group = "files"
    description = ("Найти файлы по описанию (индекс Windows: имя и содержимое документов). Переведи описание в "
                   "words — ключевые слова (на языке файла, можно несколько вариантов вызовами), kind — document | "
                   "picture | music | video | folder | archive, ext — расширение (pdf), days — за сколько последних "
                   "дней, или after/before — даты ISO, folder — где искать (по умолчанию вся папка пользователя).")
    permission = ToolPermission.SAFE
    has_side_effects = False
    timeout = 60.0
    parameters = {"type": "object", "properties": {
        "words": {"type": "array", "items": {"type": "string"}}, "kind": {"type": "string"},
        "ext": {"type": "string"}, "days": {"type": "integer"}, "after": {"type": "string"},
        "before": {"type": "string"}, "folder": {"type": "string"}, "limit": {"type": "integer"}},
        "required": []}

    def __init__(self, index: Callable[[str], list[dict[str, Any]]] | None = None,
                 walker: Callable[..., list[dict[str, Any]]] | None = None, home: Path | None = None) -> None:
        self._index = index or search_index
        self._walk = walker or walk_folders
        self.home = home or Path.home()

    def execute(self, **kwargs: Any) -> ToolResult:
        words = [str(w) for w in kwargs.get("words") or [] if str(w).strip()]
        kind = str(kwargs.get("kind") or "").lower()
        ext = str(kwargs.get("ext") or "")
        limit = max(1, min(int(kwargs.get("limit") or 15), 50))
        try:
            after = datetime.fromisoformat(str(kwargs["after"])) if kwargs.get("after") else None
            before = datetime.fromisoformat(str(kwargs["before"])) if kwargs.get("before") else None
        except ValueError:
            return ToolResult.failure(tr("Даты нужны в формате 2026-12-15"), tool_name=self.name)
        if kwargs.get("days"):
            after = datetime.now() - timedelta(days=int(kwargs["days"]))
        if not (words or kind or ext or after or before):
            return ToolResult.failure(tr("Опиши, что искать: слова, тип или дату"), tool_name=self.name)
        folder = Path(str(kwargs.get("folder") or self.home)).expanduser()
        source = "index"
        try:
            rows = self._index(build_query(words, kind, ext, after, before, str(folder), limit))
        except Exception:
            source = "folders"
            roots = [folder] if kwargs.get("folder") else [
                p for p in (self.home / "Desktop", self.home / "Documents", self.home / "Downloads",
                            self.home / "OneDrive") if p.exists()]
            rows = self._walk(roots, words, kind, ext, after, before, limit)
        rows = [r for r in rows if not _skipped(r["path"])][:limit]
        return ToolResult.success(data={"files": rows, "found": len(rows), "source": source}, tool_name=self.name)


def register_filefind_tools(registry: Any, session: Any = None) -> None:
    registry.register(FileFindTool())
