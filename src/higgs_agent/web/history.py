"""Search history: what the user searched for and asked the agent, newest first.

Every typed search (or example chip) and every chat message is one row, with the page's
filters as URL parameters (so a click on the row repeats it) and the agent's answer
once it arrives. Kept in the catalog database (table search_history), so it survives a
server restart; this is a one-person app on the user's own computer.

Guest mode (2026-11-26): every row has the anonymous session of the browser that made it
(a cookie set by web/app.py), and the web page only ever sees and deletes its own
session's rows. `session=None` (the CLI, tests) means every row.

Chat turns also keep their whole result (`result`, JSON: the pick, its alternative, the
chips, the agent's steps), so the chat's sidebar can reopen a conversation (`thread`)
exactly as it was, without running the agent again.

Pipeline position: scrape -> catalog -> search -> agent -> [user interface].
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

KEEP = 500  # rows kept; older ones are deleted when a new one is added

SCHEMA = """
CREATE TABLE IF NOT EXISTS search_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    query      TEXT NOT NULL,       -- what was searched (for a chat turn: the merged request)
    message    TEXT,                -- a chat turn: what the user typed
    params     TEXT NOT NULL,       -- the page's URL parameters (filters, sort) as a query string
    kind       TEXT NOT NULL,       -- search / chat
    thread     TEXT,                -- the chat conversation it belongs to
    answer     TEXT,                -- the agent's answer, once it arrived
    created_at TEXT NOT NULL,       -- ISO 8601, UTC
    result     TEXT,                -- a chat turn's whole result as JSON (see module docstring)
    session    TEXT                 -- the browser's anonymous session (guest mode)
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the table if needed, and add the `result` column to a table made before it
    existed (2026-11-25). Side effect: may write the database."""
    conn.executescript(SCHEMA)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(search_history)")}
    if "result" not in columns:
        conn.execute("ALTER TABLE search_history ADD COLUMN result TEXT")
        conn.commit()
    if "session" not in columns:  # guest mode, 2026-11-26
        conn.execute("ALTER TABLE search_history ADD COLUMN session TEXT")
        conn.commit()


def _mine(session: str | None) -> tuple[str, list]:
    """SQL condition and argument limiting rows to one session (None: every row)."""
    return ("session = ?", [session]) if session is not None else ("1 = 1", [])


def add(
    conn: sqlite3.Connection,
    query: str,
    params: str,
    *,
    kind: str = "search",
    thread: str | None = None,
    message: str | None = None,
    session: str | None = None,
) -> int:
    """Record one search or chat turn; returns its id. Keeps the newest KEEP rows.

    A repeat of the newest row (the same search again) updates its time instead of adding
    a row. Side effect: writes and commits.
    """
    ensure_schema(conn)
    now = datetime.now(UTC).isoformat(timespec="seconds")
    where, args = _mine(session)
    newest = conn.execute(
        f"SELECT id, query, params, kind FROM search_history WHERE {where} ORDER BY id DESC LIMIT 1",
        args,
    ).fetchone()
    if newest and (newest[1], newest[2], newest[3]) == (query, params, kind) and kind == "search":
        conn.execute("UPDATE search_history SET created_at = ? WHERE id = ?", (now, newest[0]))
        conn.commit()
        return newest[0]
    cursor = conn.execute(
        "INSERT INTO search_history (query, message, params, kind, thread, created_at, session) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (query, message, params, kind, thread, now, session),
    )
    conn.execute(
        "DELETE FROM search_history WHERE id NOT IN "
        "(SELECT id FROM search_history ORDER BY id DESC LIMIT ?)",
        (KEEP,),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def owns(conn: sqlite3.Connection, row_id: int, session: str) -> bool:
    """Whether the row belongs to this guest session (before /api/stream writes an
    answer into a row the browser named). Read-only."""
    ensure_schema(conn)
    row = conn.execute(
        "SELECT 1 FROM search_history WHERE id = ? AND session = ?", (row_id, session)
    ).fetchone()
    return row is not None


def set_answer(conn: sqlite3.Connection, row_id: int, answer: str) -> None:
    """Attach the agent's answer to a row. Side effect: writes and commits."""
    ensure_schema(conn)
    conn.execute("UPDATE search_history SET answer = ? WHERE id = ?", (answer, row_id))
    conn.commit()


def set_result(conn: sqlite3.Connection, row_id: int, answer: str, result: dict[str, Any]) -> None:
    """Attach a chat turn's answer and whole result (JSON). Side effect: writes, commits."""
    ensure_schema(conn)
    conn.execute(
        "UPDATE search_history SET answer = ?, result = ? WHERE id = ?",
        (answer, json.dumps(result, ensure_ascii=False), row_id),
    )
    conn.commit()


def conversations(
    conn: sqlite3.Connection, limit: int = 60, session: str | None = None
) -> list[dict[str, Any]]:
    """The chat conversations, most recently active first: thread id, last activity, and
    each turn's message and chips (the page builds titles like "RTX 5060, then laptops"
    from them). Read-only (creates the table if needed)."""
    ensure_schema(conn)
    threads = conn.execute(
        "SELECT thread, MAX(created_at) FROM search_history WHERE thread IS NOT NULL "
        f"AND {_mine(session)[0]} GROUP BY thread ORDER BY MAX(id) DESC LIMIT ?",
        (*_mine(session)[1], limit),
    ).fetchall()
    out = []
    for thread, updated in threads:
        turns = [
            {"message": t["message"] or t["query"], "query": t["query"],
             "chips": (t["result"] or {}).get("chips", [])}
            for t in turns_of(conn, thread, session)
        ]  # fmt: skip
        out.append({"thread": thread, "updated_at": updated, "turns": turns})
    return out


def turns_of(
    conn: sqlite3.Connection, thread: str, session: str | None = None
) -> list[dict[str, Any]]:
    """One conversation's turns, oldest first, with their results parsed. Read-only."""
    ensure_schema(conn)
    rows = conn.execute(
        "SELECT id, query, message, kind, answer, created_at, result FROM search_history "
        f"WHERE thread = ? AND {_mine(session)[0]} ORDER BY id",
        (thread, *_mine(session)[1]),
    ).fetchall()
    keys = ("id", "query", "message", "kind", "answer", "created_at", "result")
    turns = [dict(zip(keys, row, strict=True)) for row in rows]
    for turn in turns:
        turn["result"] = json.loads(turn["result"]) if turn["result"] else None
    return turns


def delete_thread(conn: sqlite3.Connection, thread: str, session: str | None = None) -> int:
    """Delete one conversation's turns. Returns how many. Side effect: writes, commits."""
    ensure_schema(conn)
    where, args = _mine(session)
    cursor = conn.execute(
        f"DELETE FROM search_history WHERE thread = ? AND {where}", (thread, *args)
    )
    conn.commit()
    return cursor.rowcount


def recent(
    conn: sqlite3.Connection, limit: int = 50, session: str | None = None
) -> list[dict[str, Any]]:
    """The newest rows as dicts, newest first. Read-only (creates the table if needed)."""
    ensure_schema(conn)
    rows = conn.execute(
        "SELECT id, query, message, params, kind, thread, answer, created_at "
        f"FROM search_history WHERE {_mine(session)[0]} ORDER BY id DESC LIMIT ?",
        (*_mine(session)[1], limit),
    ).fetchall()
    keys = ("id", "query", "message", "params", "kind", "thread", "answer", "created_at")
    return [dict(zip(keys, row, strict=True)) for row in rows]


def delete(conn: sqlite3.Connection, row_id: int | None = None, session: str | None = None) -> int:
    """Delete one row, or all of them (row_id None). Returns how many were deleted.

    Side effect: writes and commits.
    """
    ensure_schema(conn)
    where, args = _mine(session)  # a session deletes only its own rows
    if row_id is None:
        cursor = conn.execute(f"DELETE FROM search_history WHERE {where}", args)
    else:
        cursor = conn.execute(
            f"DELETE FROM search_history WHERE id = ? AND {where}", (row_id, *args)
        )
    conn.commit()
    return cursor.rowcount
