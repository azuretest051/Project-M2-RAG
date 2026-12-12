"""SQLite thread / message persistence."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from backend.config import Settings, get_settings


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class ThreadRecord:
    id: str
    title: str
    created_at: str
    updated_at: str


@dataclass
class MessageRecord:
    id: str
    thread_id: str
    role: str
    content: str
    citation_url: str | None
    source_date: str | None
    intent: str | None
    created_at: str
    meta: str | None = None  # JSON: clarification options (no user text / PII)


class ThreadStore:
    """Minimal SQLite-backed multi-thread message store."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS threads (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    citation_url TEXT,
                    source_date TEXT,
                    intent TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(thread_id) REFERENCES threads(id)
                );
                CREATE INDEX IF NOT EXISTS idx_messages_thread
                    ON messages(thread_id, created_at);
                """
            )
            # Lightweight migration for databases created before ``meta`` existed
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(messages)")}
            if "meta" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN meta TEXT")

    def create_thread(self, title: str | None = None) -> ThreadRecord:
        thread_id = uuid.uuid4().hex
        now = _utc_now()
        record = ThreadRecord(
            id=thread_id,
            title=(title or "New chat").strip() or "New chat",
            created_at=now,
            updated_at=now,
        )
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO threads (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (record.id, record.title, record.created_at, record.updated_at),
            )
        return record

    def rename_thread(self, thread_id: str, title: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE threads SET title = ? WHERE id = ?",
                (title.strip() or "New chat", thread_id),
            )

    def list_threads(self) -> list[ThreadRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, title, created_at, updated_at FROM threads ORDER BY updated_at DESC"
            ).fetchall()
        return [ThreadRecord(**dict(row)) for row in rows]

    def get_thread(self, thread_id: str) -> ThreadRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, title, created_at, updated_at FROM threads WHERE id = ?",
                (thread_id,),
            ).fetchone()
        return ThreadRecord(**dict(row)) if row else None

    def list_messages(self, thread_id: str) -> list[MessageRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, thread_id, role, content, citation_url, source_date, intent, created_at, meta
                FROM messages
                WHERE thread_id = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (thread_id,),
            ).fetchall()
        return [MessageRecord(**dict(row)) for row in rows]

    def add_message(
        self,
        *,
        thread_id: str,
        role: str,
        content: str,
        citation_url: str | None = None,
        source_date: str | None = None,
        intent: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> MessageRecord:
        message_id = uuid.uuid4().hex
        now = _utc_now()
        record = MessageRecord(
            id=message_id,
            thread_id=thread_id,
            role=role,
            content=content,
            citation_url=citation_url,
            source_date=source_date,
            intent=intent,
            created_at=now,
            meta=json.dumps(meta, ensure_ascii=False) if meta else None,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO messages
                    (id, thread_id, role, content, citation_url, source_date, intent, created_at, meta)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.thread_id,
                    record.role,
                    record.content,
                    record.citation_url,
                    record.source_date,
                    record.intent,
                    record.created_at,
                    record.meta,
                ),
            )
            conn.execute(
                "UPDATE threads SET updated_at = ? WHERE id = ?",
                (now, thread_id),
            )
        return record

    def message_exists_with_content(self, thread_id: str, content: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM messages WHERE thread_id = ? AND content = ? LIMIT 1",
                (thread_id, content),
            ).fetchone()
        return row is not None

    def find_by_client_message_id(
        self,
        thread_id: str,
        client_message_id: str,
    ) -> MessageRecord | None:
        """Return the assistant reply previously stored for an idempotency key."""
        if not client_message_id:
            return None
        needle = f'"client_message_id": "{client_message_id}"'
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, thread_id, role, content, citation_url, source_date, intent, created_at, meta
                FROM messages
                WHERE thread_id = ? AND role = 'assistant' AND meta LIKE ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """,
                (thread_id, f"%{needle}%"),
            ).fetchall()
        return MessageRecord(**dict(rows[0])) if rows else None


def get_thread_store(settings: Settings | None = None) -> ThreadStore:
    settings = settings or get_settings()
    return ThreadStore(settings.db_path)


def message_to_dict(message: MessageRecord) -> dict[str, Any]:
    payload = _message_base(message)
    if message.meta:
        try:
            meta = json.loads(message.meta)
        except ValueError:
            meta = {}
        if meta.get("clarify_kind"):
            payload["clarify_kind"] = meta["clarify_kind"]
            payload["clarify_options"] = meta.get("clarify_options") or []
    return payload


def _message_base(message: MessageRecord) -> dict[str, Any]:
    return {
        "id": message.id,
        "thread_id": message.thread_id,
        "role": message.role,
        "content": message.content,
        "citation_url": message.citation_url,
        "source_date": message.source_date,
        "intent": message.intent,
        "created_at": message.created_at,
    }


def thread_to_dict(thread: ThreadRecord) -> dict[str, Any]:
    return {
        "id": thread.id,
        "title": thread.title,
        "created_at": thread.created_at,
        "updated_at": thread.updated_at,
    }
