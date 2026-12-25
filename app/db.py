"""Tiny JSON document store on SQLite: one table per kind."""
import json, sqlite3, threading, time, uuid
from . import config

KINDS = ("scenes", "jobs", "images", "uploads")
_lock = threading.Lock()


def _conn():
    c = sqlite3.connect(config.DATA / "app.db", timeout=30)
    for k in KINDS:
        c.execute(f"CREATE TABLE IF NOT EXISTS {k}(id TEXT PRIMARY KEY, created REAL, doc TEXT)")
    return c


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def put(kind, doc):
    assert kind in KINDS
    doc.setdefault("id", new_id())
    doc.setdefault("created", time.time())
    with _lock, _conn() as c:
        c.execute(f"INSERT OR REPLACE INTO {kind} VALUES(?,?,?)", (doc["id"], doc["created"], json.dumps(doc)))
    return doc


def get(kind, id_):
    assert kind in KINDS
    with _lock, _conn() as c:
        row = c.execute(f"SELECT doc FROM {kind} WHERE id=?", (id_,)).fetchone()
    return json.loads(row[0]) if row else None


def all_(kind, limit=500):
    assert kind in KINDS
    with _lock, _conn() as c:
        rows = c.execute(f"SELECT doc FROM {kind} ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
    return [json.loads(r[0]) for r in rows]


def delete(kind, id_):
    assert kind in KINDS
    with _lock, _conn() as c:
        c.execute(f"DELETE FROM {kind} WHERE id=?", (id_,))
