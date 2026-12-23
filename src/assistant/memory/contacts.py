"""Contacts and aliases: "Андрей — это @example123 в Telegram".

Several contacts may share a name; :meth:`ContactStore.resolve` returns all
matches so the caller asks the user instead of guessing a recipient.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from assistant.memory.conversations import now_iso
from assistant.memory.database import Database


@dataclass
class Contact:
    id: str
    name: str
    app: str
    username: str
    note: str = ""
    source: str = "user"
    created_at: str = ""
    updated_at: str = ""


class ContactStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _contact(row: Any) -> Contact:
        return Contact(row["id"], row["name"], row["app"], row["username"], row["note"],
                       row["source"], row["created_at"], row["updated_at"])

    def add(self, name: str, app: str, username: str, note: str = "", source: str = "user") -> Contact:
        app = app.strip().lower()
        username = username.strip()
        existing = self._db.execute(
            "SELECT * FROM contacts WHERE ulower(name)=ulower(?) AND app=? AND ulower(username)=ulower(?)",
            (name.strip(), app, username),
        ).fetchone()
        if existing:
            return self._contact(existing)
        cid = uuid.uuid4().hex[:10]
        ts = now_iso()
        self._db.execute(
            "INSERT INTO contacts (id, name, app, username, note, source, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (cid, name.strip(), app, username, note, source, ts, ts),
        )
        self._db.commit()
        return Contact(cid, name.strip(), app, username, note, source, ts, ts)

    def update(self, contact_id: str, **fields: str) -> None:
        allowed = [k for k in ("name", "app", "username", "note") if k in fields]
        if not allowed:
            return
        sets = ", ".join(f"{k}=?" for k in allowed)
        self._db.execute(f"UPDATE contacts SET {sets}, updated_at=? WHERE id=?",
                         [fields[k] for k in allowed] + [now_iso(), contact_id])
        self._db.commit()

    def delete(self, contact_id: str) -> bool:
        cur = self._db.execute("DELETE FROM contacts WHERE id=?", (contact_id,))
        self._db.commit()
        return cur.rowcount > 0

    def list(self) -> list[Contact]:
        return [self._contact(r) for r in self._db.execute("SELECT * FROM contacts ORDER BY name").fetchall()]

    def resolve(self, name: str, app: str | None = None) -> list[Contact]:
        """All contacts matching ``name`` (case-insensitive, prefix for inflections)."""
        needle = name.strip().lower()
        if not needle:
            return []
        from assistant.voice.speech_text import name_keys

        query = [name_keys(w) for w in needle.replace("ё", "е").split()]
        out = []
        for contact in self.list():
            if app and contact.app != app.lower():
                continue
            n = contact.name.lower().replace("ё", "е")
            # Russian inflection: "Андрею"/"Андрея" -> "Андрей" share a stem.
            stem = n[:-1] if len(n) > 4 else n
            words = [name_keys(w) for w in n.split()]
            by_lemma = all(any(q & w for w in words) for q in query)
            if n == needle or by_lemma or needle.startswith(stem) or n.startswith(needle):
                out.append(contact)
        return out

    def find_handle(self, app: str, username: str) -> list[Contact]:
        """Every name saved for this @username / phone / id (one person may have several)."""
        u = username.strip().lstrip("@").lower()
        return [c for c in self.list() if c.app == app.lower() and c.username.strip().lstrip("@").lower() == u]
