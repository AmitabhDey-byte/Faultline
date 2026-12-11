import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from typing import Iterator

from .config import app_dir
from .core import Diagnosis, redact

_PRUNE = """
DELETE FROM diagnoses WHERE id IN (
    SELECT id FROM diagnoses ORDER BY id DESC LIMIT -1 OFFSET ?
)
"""


@contextmanager
def _database(create: bool = False) -> Iterator[sqlite3.Connection | None]:
    path = app_dir("XDG_STATE_HOME", ".local/state") / "history.sqlite3"
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
    elif not path.exists():
        yield None
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=2)) as db, db:
        db.execute("PRAGMA secure_delete = ON")
        db.execute("""
            CREATE TABLE IF NOT EXISTS diagnoses (
                id INTEGER PRIMARY KEY,
                timestamp TEXT NOT NULL,
                status INTEGER,
                provider TEXT NOT NULL,
                confidence TEXT NOT NULL,
                summary TEXT NOT NULL
            )
        """)
        yield db


def save(result: Diagnosis, status: int | None, provider: str, limit: int, key_env: str, *, secret: str = "") -> None:
    if limit == 0:
        return
    with _database(create=True) as db:
        assert db is not None
        db.execute(
            "INSERT INTO diagnoses (timestamp, status, provider, confidence, summary) VALUES (?,?,?,?,?)",
            (datetime.now(UTC).isoformat(timespec="seconds"), status, provider, result.confidence,
             redact(result.summary, key_env, secret=secret)),
        )
        db.execute(_PRUNE, (limit,))


def recent(limit: int, *, clear: bool = False) -> list[tuple[str, int | None, str, str, str]]:
    with _database() as db:
        if db is None:
            return []
        if clear:
            db.execute("DELETE FROM diagnoses")
            return []
        db.execute(_PRUNE, (limit,))
        return db.execute("""
            SELECT timestamp, status, provider, confidence, summary
            FROM diagnoses ORDER BY id DESC LIMIT ?
        """, (limit,)).fetchall()
