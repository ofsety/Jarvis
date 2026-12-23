"""SQLite database layer for memory persistence.

Handles database connections, schema creation, and basic CRUD operations.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger(__name__)

# Schema version for migrations
SCHEMA_VERSION = 3


def _ulower(value: object) -> object:
    """Unicode lower-case for SQL (built-in lower() only folds ASCII)."""
    return value.casefold() if isinstance(value, str) else value


_LIKE_CACHE: dict[str, "re.Pattern[str]"] = {}


def _ulike(pattern: object, value: object) -> bool:
    """Case-insensitive LIKE for any script (the built-in is ASCII-only,
    so ``LIKE '%привет%'`` would miss ``Привет``)."""
    if pattern is None or value is None:
        return False
    pat = str(pattern)
    rx = _LIKE_CACHE.get(pat)
    if rx is None:
        parts = []
        for ch in pat:
            parts.append(".*" if ch == "%" else "." if ch == "_" else re.escape(ch))
        rx = re.compile("".join(parts), re.IGNORECASE | re.DOTALL)
        if len(_LIKE_CACHE) > 512:
            _LIKE_CACHE.clear()
        _LIKE_CACHE[pat] = rx
    return rx.fullmatch(str(value)) is not None

# SQL for creating tables
CREATE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS memories (
    entry_id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    memory_type TEXT NOT NULL DEFAULT 'note',
    importance INTEGER NOT NULL DEFAULT 5,
    source TEXT DEFAULT '',
    tags TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    access_count INTEGER DEFAULT 0,
    metadata TEXT DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_memories_type ON memories(memory_type);
CREATE INDEX IF NOT EXISTS idx_memories_importance ON memories(importance);
CREATE INDEX IF NOT EXISTS idx_memories_created ON memories(created_at);

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS conversation_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    metadata TEXT DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_conversation_session ON conversation_history(session_id);
CREATE INDEX IF NOT EXISTS idx_conversation_timestamp ON conversation_history(timestamp);
"""


# Forward-only migrations: version -> SQL. Applied in order on connect.
MIGRATIONS: dict[int, str] = {
    2: """
    -- Layer 1: conversation memory
    CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        summary_upto INTEGER NOT NULL DEFAULT 0,
        project_id TEXT,
        archived INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_id TEXT NOT NULL,
        seq INTEGER NOT NULL,
        role TEXT NOT NULL,
        content TEXT NOT NULL DEFAULT '',
        tool_calls TEXT NOT NULL DEFAULT '',
        tool_call_id TEXT,
        name TEXT,
        model TEXT NOT NULL DEFAULT '',
        important INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_conv_seq ON messages(conversation_id, seq);

    -- Layer 2: long-term memory (existing table) gains permanence
    ALTER TABLE memories ADD COLUMN permanence TEXT NOT NULL DEFAULT 'permanent';
    ALTER TABLE memories ADD COLUMN expires_at TEXT;

    -- Layer 3: projects and tasks
    CREATE TABLE IF NOT EXISTS projects (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        path TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        technologies TEXT NOT NULL DEFAULT '[]',
        aliases TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS project_notes (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        content TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_notes_project ON project_notes(project_id, kind);
    CREATE TABLE IF NOT EXISTS tasks (
        id TEXT PRIMARY KEY,
        conversation_id TEXT,
        project_id TEXT,
        title TEXT NOT NULL,
        request TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active',
        steps TEXT NOT NULL DEFAULT '[]',
        next_action TEXT NOT NULL DEFAULT '',
        result TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);

    -- Layer 4: execution journal
    CREATE TABLE IF NOT EXISTS actions (
        id TEXT PRIMARY KEY,
        task_id TEXT,
        conversation_id TEXT,
        tool_name TEXT NOT NULL,
        arguments TEXT NOT NULL DEFAULT '{}',
        args_hash TEXT NOT NULL,
        side_effect INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL,
        result TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        provider TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        finished_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_actions_task ON actions(task_id, args_hash);
    CREATE INDEX IF NOT EXISTS idx_actions_status ON actions(status);

    -- Checkpoints for context transfer
    CREATE TABLE IF NOT EXISTS checkpoints (
        id TEXT PRIMARY KEY,
        conversation_id TEXT,
        task_id TEXT,
        reason TEXT NOT NULL DEFAULT '',
        provider TEXT NOT NULL DEFAULT '',
        data TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_checkpoints_conv ON checkpoints(conversation_id, created_at);

    -- Activity feed (provider switches, compaction, restores ...)
    CREATE TABLE IF NOT EXISTS activity (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        data TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );

    -- Contacts and aliases (messaging)
    CREATE TABLE IF NOT EXISTS contacts (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        app TEXT NOT NULL,
        username TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'user',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_contacts_name ON contacts(name COLLATE NOCASE);
    """,
    3: """
    -- One row per successful model request (the usage chart). Independent of
    -- conversations: deleting a chat does not rewrite the usage history.
    CREATE TABLE IF NOT EXISTS usage_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        model TEXT NOT NULL,
        input_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_usage_created ON usage_log(created_at);
    -- Requests made before the log existed: known from the history, tokens are not.
    INSERT INTO usage_log (created_at, model)
        SELECT created_at, model FROM messages WHERE role = 'assistant' AND model != '';
    """,
}


def _split_sql(script: str) -> list[str]:
    """Split a migration script into statements (no ';' inside strings)."""
    lines = [ln for ln in script.splitlines() if not ln.strip().startswith("--")]
    return [stmt.strip() for stmt in "\n".join(lines).split(";") if stmt.strip()]


class Database:
    """SQLite database connection manager.

    Thread-safe: the GUI calls the agent from worker threads, while the
    connection used to be created in the main thread. ``sqlite3`` forbids
    cross-thread use of one connection, so each thread gets its own
    connection guarded by a lock (WAL mode keeps readers/writers happy).
    """

    def __init__(self, db_path: Path | str) -> None:
        import threading

        self._db_path = Path(db_path)
        self._local = threading.local()
        # Re-entrant: execute() holds the lock and calls connect(), which takes
        # it again on a thread's first query. A plain Lock deadlocked there.
        self._lock = threading.RLock()
        self._connections: list[sqlite3.Connection] = []

    @property
    def path(self) -> Path:
        """Get database file path."""
        return self._db_path

    def connect(self) -> sqlite3.Connection:
        """Get or create the calling thread's database connection."""
        conn = getattr(self._local, "connection", None)
        if conn is not None:
            return conn
        with self._lock:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                str(self._db_path),
                detect_types=sqlite3.PARSE_DECLTYPES,
            )
            conn.row_factory = sqlite3.Row
            conn.create_function("ulower", 1, _ulower, deterministic=True)
            conn.create_function("like", 2, _ulike, deterministic=True)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.connection = conn
            self._connections.append(conn)
            self._initialize_schema(conn)
        return conn

    def close(self) -> None:
        """Close all thread connections."""
        with self._lock:
            for conn in self._connections:
                try:
                    conn.close()
                except Exception:
                    pass
            self._connections = []
        try:
            if hasattr(self._local, "connection"):
                del self._local.connection
        except Exception:
            pass

    def _initialize_schema(self, conn: sqlite3.Connection | None = None) -> None:
        """Create tables if they don't exist."""
        if conn is None:
            conn = getattr(self._local, "connection", None)
        if conn is None:
            return

        conn.executescript(CREATE_TABLES_SQL)

        cursor = conn.execute("SELECT MAX(version) FROM schema_version")
        row = cursor.fetchone()
        current = int(row[0]) if row and row[0] is not None else 0
        if current == 0:
            # Fresh database: the v1 tables were just created.
            conn.execute("INSERT INTO schema_version (version) VALUES (1)")
            current = 1
        for version in sorted(MIGRATIONS):
            if version <= current:
                continue
            logger.info("Applying database migration v%d", version)
            for statement in _split_sql(MIGRATIONS[version]):
                try:
                    conn.execute(statement)
                except sqlite3.OperationalError as exc:
                    # Re-running ADD COLUMN after a partial upgrade.
                    if "duplicate column" not in str(exc).lower():
                        raise
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
            current = version
        conn.commit()

    @property
    def schema_version(self) -> int:
        row = self.execute("SELECT MAX(version) FROM schema_version").fetchone()
        return int(row[0] or 0)

    def execute(
        self,
        sql: str,
        parameters: Sequence[Any] = (),
    ) -> sqlite3.Cursor:
        """Execute a SQL statement."""
        with self._lock:
            conn = self.connect()
            return conn.execute(sql, parameters)

    def executemany(
        self,
        sql: str,
        parameters: Sequence[Sequence[Any]],
    ) -> sqlite3.Cursor:
        """Execute a SQL statement with multiple parameter sets."""
        with self._lock:
            conn = self.connect()
            return conn.executemany(sql, parameters)

    def commit(self) -> None:
        """Commit current transaction."""
        with self._lock:
            conn = getattr(self._local, "connection", None)
            if conn is not None:
                conn.commit()

    def __enter__(self) -> Database:
        self.connect()
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"<Database: {self._db_path}>"


# Default database instance
_default_db: Database | None = None


def get_default_database() -> Database:
    """Get or create the default database instance."""
    global _default_db
    if _default_db is None:
        from assistant.config.settings import load_settings
        settings = load_settings()
        _default_db = Database(settings.database_path)
    return _default_db


def reset_default_database() -> None:
    """Reset the default database instance (for testing)."""
    global _default_db
    if _default_db:
        _default_db.close()
    _default_db = None