from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

try:
    import sqlite3
except ModuleNotFoundError:  # pragma: no cover - environment dependent
    import pysqlite3 as sqlite3  # type: ignore


TERMINAL_TRIAGE_STATUSES = {
    "triaged_commented",
    "skipped_no_context",
    "skipped_existing_openclaw_comment",
    "failed_retryable",
}


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            pass
        conn.execute("PRAGMA foreign_keys=ON")
        initialize_schema(conn)
        yield conn
        conn.commit()
    finally:
        conn.close()


def initialize_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS sync_state (
            repo_owner TEXT NOT NULL,
            repo_name TEXT NOT NULL,
            checkpoint_utc TEXT NOT NULL,
            updated_at_utc TEXT NOT NULL,
            PRIMARY KEY (repo_owner, repo_name)
        );

        CREATE TABLE IF NOT EXISTS triage_queue (
            repo_owner TEXT NOT NULL,
            repo_name TEXT NOT NULL,
            issue_number INTEGER NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            state TEXT NOT NULL,
            author TEXT,
            html_url TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            labels_json TEXT NOT NULL,
            comment_count INTEGER NOT NULL DEFAULT 0,
            openclaw_comment_present INTEGER NOT NULL DEFAULT 0,
            raw_issue_json TEXT NOT NULL,
            triage_status TEXT,
            triage_note TEXT,
            triage_comment_url TEXT,
            triaged_at TEXT,
            last_seen_at TEXT NOT NULL,
            PRIMARY KEY (repo_owner, repo_name, issue_number)
        );

        CREATE INDEX IF NOT EXISTS triage_queue_pending_idx
        ON triage_queue (repo_owner, repo_name, triage_status, created_at, issue_number);

        CREATE TABLE IF NOT EXISTS indexed_snapshots (
            repo_owner TEXT NOT NULL,
            repo_name TEXT NOT NULL,
            item_type TEXT NOT NULL,
            item_number INTEGER NOT NULL,
            document_id TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            html_url TEXT NOT NULL,
            title TEXT NOT NULL,
            state TEXT,
            state_reason TEXT,
            merged INTEGER NOT NULL DEFAULT 0,
            closed_at TEXT,
            indexed_at TEXT NOT NULL,
            raw_item_json TEXT NOT NULL,
            PRIMARY KEY (repo_owner, repo_name, item_type, item_number)
        );
        """
    )


def get_checkpoint(conn: sqlite3.Connection, repo_owner: str, repo_name: str) -> str | None:
    row = conn.execute(
        """
        SELECT checkpoint_utc
        FROM sync_state
        WHERE repo_owner = ? AND repo_name = ?
        """,
        (repo_owner, repo_name),
    ).fetchone()
    if not row:
        return None
    return str(row["checkpoint_utc"])


def set_checkpoint(
    conn: sqlite3.Connection,
    repo_owner: str,
    repo_name: str,
    checkpoint_utc: str,
    updated_at_utc: str,
) -> None:
    conn.execute(
        """
        INSERT INTO sync_state (repo_owner, repo_name, checkpoint_utc, updated_at_utc)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(repo_owner, repo_name) DO UPDATE SET
            checkpoint_utc = excluded.checkpoint_utc,
            updated_at_utc = excluded.updated_at_utc
        """,
        (repo_owner, repo_name, checkpoint_utc, updated_at_utc),
    )


def has_pending_issue(conn: sqlite3.Connection, repo_owner: str, repo_name: str, issue_number: int) -> bool:
    row = conn.execute(
        """
        SELECT 1
        FROM triage_queue
        WHERE repo_owner = ? AND repo_name = ? AND issue_number = ? AND triage_status IS NULL
        """,
        (repo_owner, repo_name, issue_number),
    ).fetchone()
    return row is not None


def upsert_triage_issue(
    conn: sqlite3.Connection,
    repo_owner: str,
    repo_name: str,
    issue: dict[str, Any],
    *,
    openclaw_comment_present: bool,
    seen_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO triage_queue (
            repo_owner,
            repo_name,
            issue_number,
            title,
            body,
            state,
            author,
            html_url,
            created_at,
            updated_at,
            labels_json,
            comment_count,
            openclaw_comment_present,
            raw_issue_json,
            last_seen_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(repo_owner, repo_name, issue_number) DO UPDATE SET
            title = excluded.title,
            body = excluded.body,
            state = excluded.state,
            author = excluded.author,
            html_url = excluded.html_url,
            created_at = excluded.created_at,
            updated_at = excluded.updated_at,
            labels_json = excluded.labels_json,
            comment_count = excluded.comment_count,
            openclaw_comment_present = excluded.openclaw_comment_present,
            raw_issue_json = excluded.raw_issue_json,
            last_seen_at = excluded.last_seen_at
        """,
        (
            repo_owner,
            repo_name,
            int(issue["number"]),
            str(issue.get("title") or ""),
            str(issue.get("body") or ""),
            str(issue.get("state") or ""),
            issue.get("author"),
            str(issue.get("html_url") or ""),
            str(issue.get("created_at") or ""),
            str(issue.get("updated_at") or ""),
            json.dumps(issue.get("labels") or [], ensure_ascii=True),
            int(issue.get("comment_count") or 0),
            1 if openclaw_comment_present else 0,
            json.dumps(issue, ensure_ascii=True, sort_keys=True),
            seen_at,
        ),
    )


def get_next_pending_issue(conn: sqlite3.Connection, repo_owner: str, repo_name: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT *
        FROM triage_queue
        WHERE repo_owner = ? AND repo_name = ? AND triage_status IS NULL
        ORDER BY created_at ASC, issue_number ASC
        LIMIT 1
        """,
        (repo_owner, repo_name),
    ).fetchone()
    if not row:
        return None
    result = dict(row)
    result["labels"] = json.loads(result.pop("labels_json"))
    result["raw_issue"] = json.loads(result.pop("raw_issue_json"))
    result["openclaw_comment_present"] = bool(result["openclaw_comment_present"])
    return result


def complete_triage(
    conn: sqlite3.Connection,
    repo_owner: str,
    repo_name: str,
    issue_number: int,
    *,
    status: str,
    triaged_at: str,
    triage_note: str | None = None,
    triage_comment_url: str | None = None,
) -> bool:
    if status not in TERMINAL_TRIAGE_STATUSES:
        raise SystemExit(
            f"Unsupported triage status: {status!r}. Allowed: {', '.join(sorted(TERMINAL_TRIAGE_STATUSES))}"
        )
    cur = conn.execute(
        """
        UPDATE triage_queue
        SET triage_status = ?,
            triage_note = ?,
            triage_comment_url = ?,
            triaged_at = ?
        WHERE repo_owner = ? AND repo_name = ? AND issue_number = ?
        """,
        (status, triage_note, triage_comment_url, triaged_at, repo_owner, repo_name, issue_number),
    )
    return cur.rowcount > 0


def get_indexed_snapshot(
    conn: sqlite3.Connection,
    repo_owner: str,
    repo_name: str,
    item_type: str,
    item_number: int,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT *
        FROM indexed_snapshots
        WHERE repo_owner = ? AND repo_name = ? AND item_type = ? AND item_number = ?
        """,
        (repo_owner, repo_name, item_type, item_number),
    ).fetchone()
    return dict(row) if row else None


def upsert_indexed_snapshot(
    conn: sqlite3.Connection,
    repo_owner: str,
    repo_name: str,
    item_type: str,
    item_number: int,
    *,
    document_id: str,
    content_hash: str,
    html_url: str,
    title: str,
    state: str | None,
    state_reason: str | None,
    merged: bool,
    closed_at: str | None,
    indexed_at: str,
    raw_item: dict[str, Any],
) -> None:
    conn.execute(
        """
        INSERT INTO indexed_snapshots (
            repo_owner,
            repo_name,
            item_type,
            item_number,
            document_id,
            content_hash,
            html_url,
            title,
            state,
            state_reason,
            merged,
            closed_at,
            indexed_at,
            raw_item_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(repo_owner, repo_name, item_type, item_number) DO UPDATE SET
            document_id = excluded.document_id,
            content_hash = excluded.content_hash,
            html_url = excluded.html_url,
            title = excluded.title,
            state = excluded.state,
            state_reason = excluded.state_reason,
            merged = excluded.merged,
            closed_at = excluded.closed_at,
            indexed_at = excluded.indexed_at,
            raw_item_json = excluded.raw_item_json
        """,
        (
            repo_owner,
            repo_name,
            item_type,
            item_number,
            document_id,
            content_hash,
            html_url,
            title,
            state,
            state_reason,
            1 if merged else 0,
            closed_at,
            indexed_at,
            json.dumps(raw_item, ensure_ascii=True, sort_keys=True),
        ),
    )
