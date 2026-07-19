"""
COSMO 0.0.2 — Persistenza (SQLite, zero setup)
==============================================
Un solo file `data/cosmo.db`. Grafo entità-relazioni modellato come tabella
`graph_edges`. Migrare a Postgres/FalkorDB = reimplementare solo questo modulo.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Optional

from backend import config

_lock = threading.Lock()
_conn: Optional[sqlite3.Connection] = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS facts (
    id TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    predicate TEXT NOT NULL,
    object TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    source_session TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_facts_active ON facts(active, updated_at);

CREATE TABLE IF NOT EXISTS graph_edges (
    id TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    predicate TEXT NOT NULL,
    object TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    updated_at TEXT NOT NULL,
    UNIQUE(subject, predicate, object)
);

CREATE TABLE IF NOT EXISTS summaries (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS missions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    reason TEXT,
    payload TEXT NOT NULL DEFAULT '{}',
    source TEXT,
    deadline TEXT,
    last_checked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_missions_status ON missions(status);

CREATE TABLE IF NOT EXISTS decision_log (
    id TEXT PRIMARY KEY,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT,
    mission_id TEXT,
    session_id TEXT,
    created_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.utcnow().isoformat()


def init() -> None:
    global _conn
    with _lock:
        _conn = sqlite3.connect(str(config.DB_PATH), check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.executescript(SCHEMA)
        _conn.commit()


def _cx() -> sqlite3.Connection:
    if _conn is None:
        init()
    return _conn  # type: ignore


# ── Sessioni ───────────────────────────────────────────────────

def open_session(session_id: str) -> None:
    with _lock:
        _cx().execute(
            "INSERT OR IGNORE INTO sessions (id, started_at) VALUES (?, ?)",
            (session_id, _now()),
        )
        _cx().commit()


def close_session(session_id: str) -> None:
    with _lock:
        _cx().execute("UPDATE sessions SET ended_at=? WHERE id=?", (_now(), session_id))
        _cx().commit()


# ── Fatti + grafo ──────────────────────────────────────────────

def upsert_fact(subject: str, predicate: str, obj: str,
                source_session: Optional[str] = None) -> bool:
    subject, predicate, obj = subject.strip(), predicate.strip().lower(), obj.strip()
    if not (subject and predicate and obj):
        return False
    with _lock:
        cx = _cx()
        dup = cx.execute(
            "SELECT id FROM facts WHERE active=1 AND lower(subject)=lower(?) "
            "AND predicate=? AND lower(object)=lower(?)",
            (subject, predicate, obj),
        ).fetchone()
        if dup:
            return False
        if predicate in config.EXCLUSIVE_PREDICATES:
            cx.execute(
                "UPDATE facts SET active=0, updated_at=? WHERE active=1 "
                "AND lower(subject)=lower(?) AND predicate=?",
                (_now(), subject, predicate),
            )
        cx.execute(
            "INSERT INTO facts (id, subject, predicate, object, active, source_session, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
            (str(uuid.uuid4()), subject, predicate, obj, source_session, _now(), _now()),
        )
        cx.execute(
            "INSERT INTO graph_edges (id, subject, predicate, object, weight, updated_at) "
            "VALUES (?, ?, ?, ?, 1.0, ?) "
            "ON CONFLICT(subject, predicate, object) "
            "DO UPDATE SET weight = weight + 1, updated_at = excluded.updated_at",
            (str(uuid.uuid4()), subject, predicate, obj, _now()),
        )
        cx.commit()
        return True


def recent_facts(limit: int = 30) -> list[dict]:
    rows = _cx().execute(
        "SELECT subject, predicate, object, updated_at FROM facts "
        "WHERE active=1 ORDER BY updated_at DESC LIMIT ?", (limit,)
    ).fetchall()
    return [dict(r) for r in rows]


def fact_count() -> int:
    return _cx().execute("SELECT COUNT(*) FROM facts WHERE active=1").fetchone()[0]


def edge_count() -> int:
    return _cx().execute("SELECT COUNT(*) FROM graph_edges").fetchone()[0]


# ── Riassunti ──────────────────────────────────────────────────

def add_summary(session_id: str, content: str) -> None:
    with _lock:
        _cx().execute(
            "INSERT INTO summaries (id, session_id, content, created_at) VALUES (?, ?, ?, ?)",
            (str(uuid.uuid4()), session_id, content, _now()),
        )
        _cx().commit()


def last_summary() -> Optional[str]:
    row = _cx().execute(
        "SELECT content FROM summaries ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    return row["content"] if row else None


def summary_count() -> int:
    return _cx().execute("SELECT COUNT(*) FROM summaries").fetchone()[0]


# ── Missioni ───────────────────────────────────────────────────

def create_mission(title: str, reason: str = "", deadline: Optional[str] = None,
                   initial_steps: Optional[list[str]] = None,
                   source: str = "auto_detection") -> str:
    mid = str(uuid.uuid4())
    payload = {"steps": initial_steps or [], "completed_steps": [], "context": ""}
    with _lock:
        _cx().execute(
            "INSERT INTO missions (id, title, status, reason, payload, source, deadline, "
            "created_at, updated_at) VALUES (?, ?, 'open', ?, ?, ?, ?, ?, ?)",
            (mid, title, reason, json.dumps(payload, ensure_ascii=False),
             source, deadline, _now(), _now()),
        )
        _cx().commit()
    return mid


def delete_mission(mission_id: str) -> bool:
    """Eliminazione definitiva della missione."""
    with _lock:
        cur = _cx().execute("DELETE FROM missions WHERE id=?", (mission_id,))
        _cx().commit()
        return cur.rowcount > 0


def mission_exists_with_title(title: str) -> bool:
    row = _cx().execute(
        "SELECT id FROM missions WHERE lower(title)=lower(?) "
        "AND status IN ('open','in_progress','waiting')", (title,)
    ).fetchone()
    return row is not None


def find_missions_by_title(fragment: str, active_only: bool = False) -> list[dict]:
    """Ricerca fuzzy per titolo (LIKE, case-insensitive)."""
    q = "SELECT * FROM missions WHERE lower(title) LIKE lower(?)"
    if active_only:
        q += " AND status IN ('open','in_progress','waiting')"
    q += " ORDER BY updated_at DESC LIMIT 10"
    out = []
    for r in _cx().execute(q, (f"%{fragment.strip()}%",)).fetchall():
        d = dict(r)
        try:
            d["payload"] = json.loads(d["payload"] or "{}")
        except json.JSONDecodeError:
            d["payload"] = {}
        out.append(d)
    return out


def list_missions(include_archived: bool = False) -> list[dict]:
    q = "SELECT * FROM missions"
    if not include_archived:
        q += " WHERE status != 'archived'"
    q += " ORDER BY updated_at DESC LIMIT 50"
    out = []
    for r in _cx().execute(q).fetchall():
        d = dict(r)
        try:
            d["payload"] = json.loads(d["payload"] or "{}")
        except json.JSONDecodeError:
            d["payload"] = {}
        out.append(d)
    return out


def get_mission(mission_id: str) -> Optional[dict]:
    r = _cx().execute("SELECT * FROM missions WHERE id=?", (mission_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    try:
        d["payload"] = json.loads(d["payload"] or "{}")
    except json.JSONDecodeError:
        d["payload"] = {}
    return d


def update_mission(mission_id: str, status: Optional[str] = None,
                   reason: Optional[str] = None,
                   payload: Optional[dict] = None,
                   touch_check: bool = False) -> None:
    sets, vals = ["updated_at=?"], [_now()]
    if status:
        sets.append("status=?"); vals.append(status)
    if reason is not None:
        sets.append("reason=?"); vals.append(reason)
    if payload is not None:
        sets.append("payload=?"); vals.append(json.dumps(payload, ensure_ascii=False))
    if touch_check:
        sets.append("last_checked_at=?"); vals.append(_now())
    vals.append(mission_id)
    with _lock:
        _cx().execute(f"UPDATE missions SET {', '.join(sets)} WHERE id=?", vals)
        _cx().commit()


def mission_stats() -> dict:
    rows = _cx().execute(
        "SELECT status, COUNT(*) AS n FROM missions GROUP BY status"
    ).fetchall()
    stats = {r["status"]: r["n"] for r in rows}
    stats["total"] = sum(stats.values())
    return stats


def archive_old_missions() -> int:
    cutoff = (datetime.utcnow() - timedelta(days=config.MISSION_ARCHIVE_DAYS)).isoformat()
    with _lock:
        cur = _cx().execute(
            "UPDATE missions SET status='archived', updated_at=? "
            "WHERE status IN ('done','expired') AND updated_at < ?",
            (_now(), cutoff),
        )
        _cx().commit()
        return cur.rowcount


# ── Decision log (trasparenza) ─────────────────────────────────

def log_decision(actor: str, action: str, reason: str = "",
                 mission_id: Optional[str] = None,
                 session_id: Optional[str] = None) -> None:
    with _lock:
        _cx().execute(
            "INSERT INTO decision_log (id, actor, action, reason, mission_id, session_id, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), actor, action, reason, mission_id, session_id, _now()),
        )
        _cx().commit()


def recent_decisions(limit: int = 20) -> list[dict]:
    rows = _cx().execute(
        "SELECT actor, action, reason, created_at FROM decision_log "
        "ORDER BY created_at DESC LIMIT ?", (limit,)
    ).fetchall()
    return [dict(r) for r in rows]
