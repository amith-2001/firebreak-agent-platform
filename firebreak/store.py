"""SQLite store: cases, evidence, decisions, referrals, events, audit and policy log.

Every state change is appended to `events`; `items` holds the current state as a
projection of those events. Decisions record exactly which contract produced them.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
  id TEXT PRIMARY KEY, homeowner TEXT NOT NULL, label TEXT NOT NULL,
  base_premium REAL NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
  case_id TEXT NOT NULL, item_type TEXT NOT NULL, state TEXT NOT NULL,
  current_evidence_id TEXT, revision INTEGER NOT NULL DEFAULT 0,
  last_decision_id TEXT, updated_at REAL NOT NULL,
  PRIMARY KEY (case_id, item_type)
);
CREATE TABLE IF NOT EXISTS evidence (
  id TEXT PRIMARY KEY, case_id TEXT NOT NULL, item_type TEXT NOT NULL,
  revision INTEGER NOT NULL, image_path TEXT NOT NULL, image_sha TEXT NOT NULL,
  idempotency_key TEXT, note TEXT, created_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS evidence_idem ON evidence(case_id, item_type, idempotency_key);
CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, kind TEXT NOT NULL,
  skill TEXT NOT NULL, skill_version TEXT NOT NULL, model TEXT NOT NULL,
  contract_sha TEXT NOT NULL, prompt_sha TEXT, policy_sha TEXT NOT NULL, code_sha TEXT,
  mode TEXT, case_id TEXT, item_type TEXT, evidence_id TEXT, subject_id TEXT,
  outcome TEXT, applied INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
  error TEXT, output_json TEXT, provider TEXT,
  latency_ms REAL, cost_usd REAL, cost_basis TEXT,
  input_tokens INTEGER, output_tokens INTEGER, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS decisions_case ON decisions(case_id, created_at);
CREATE TABLE IF NOT EXISTS referrals (
  id TEXT PRIMARY KEY, case_id TEXT NOT NULL, item_type TEXT NOT NULL,
  evidence_id TEXT NOT NULL, decision_id TEXT, status TEXT NOT NULL,
  reason_code TEXT NOT NULL, reason TEXT NOT NULL, region_json TEXT,
  suggestion TEXT, triage_json TEXT, version INTEGER NOT NULL DEFAULT 1,
  decided_by TEXT, decision_note TEXT, decided_at REAL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, item_type TEXT,
  type TEXT NOT NULL, payload TEXT, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
  target TEXT NOT NULL, detail TEXT, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS policy_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, subject TEXT NOT NULL, kind TEXT NOT NULL,
  action TEXT NOT NULL, resource TEXT NOT NULL, allowed INTEGER NOT NULL,
  reason TEXT NOT NULL, via TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_state (
  skill TEXT PRIMARY KEY, production TEXT, shadow TEXT, mode TEXT NOT NULL,
  updated_at REAL NOT NULL
);
"""

_local = threading.local()
_init_lock = threading.Lock()
_initialized: set[str] = set()


def _connect() -> sqlite3.Connection:
    path = str(config.db_path())
    conn = getattr(_local, "conn", None)
    if conn is not None and getattr(_local, "path", None) == path:
        return conn
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    with _init_lock:
        if path not in _initialized:
            conn.executescript(SCHEMA)
            _migrate(conn)
            _initialized.add(path)
    _local.conn, _local.path = conn, path
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that older databases lack (CREATE TABLE IF NOT EXISTS leaves them alone)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(evidence)")}
    if "note" not in cols:
        conn.execute("ALTER TABLE evidence ADD COLUMN note TEXT")


def reset_connection() -> None:
    """Forget the cached connection (tests switch FIREBREAK_DB between runs)."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
    _local.conn = None
    _initialized.discard(str(config.db_path()))


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = _connect()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def q(sql: str, args: tuple = ()) -> list[dict]:
    return [dict(r) for r in _connect().execute(sql, args).fetchall()]


def q1(sql: str, args: tuple = ()) -> dict | None:
    r = _connect().execute(sql, args).fetchone()
    return dict(r) if r else None


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def now() -> float:
    return time.time()


def event(conn: sqlite3.Connection, case_id: str | None, item_type: str | None, type_: str, payload: Any) -> None:
    conn.execute("INSERT INTO events(case_id,item_type,type,payload,created_at) VALUES (?,?,?,?,?)",
                 (case_id, item_type, type_, json.dumps(payload, default=str), now()))


def audit(actor: str, action: str, target: str, detail: Any = None) -> None:
    with tx() as c:
        c.execute("INSERT INTO audit(actor,action,target,detail,created_at) VALUES (?,?,?,?,?)",
                  (actor, action, target, json.dumps(detail, default=str), now()))


def record_decision(row: dict) -> str:
    row = {**row}
    row.setdefault("id", new_id("dec"))
    row.setdefault("created_at", now())
    cols = ",".join(row)
    with tx() as c:
        c.execute(f"INSERT INTO decisions({cols}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
    return row["id"]
