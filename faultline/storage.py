import os
import sqlite3
import stat
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from .config import app_dir
from .core import Diagnosis, redact
from .memory import MemoryContext, private_text

_SCHEMA = 1
_MEMORY_COLUMNS = {
    "error_id": "TEXT",
    "signature": "TEXT",
    "category": "TEXT",
    "command": "TEXT",
    "context": "TEXT",
    "resolution": "TEXT",
    "project_id": "TEXT",
    "scope": "TEXT",
    "fix_accepted": "INTEGER",
    "fix_succeeded": "INTEGER",
    "applied_fix": "TEXT",
}
_SELECT_MEMORY = """
SELECT error_id, timestamp, signature, category, command, context, summary, resolution,
       project_id, fix_accepted, fix_succeeded, applied_fix
FROM diagnoses
"""

_PRUNE = """
DELETE FROM diagnoses WHERE id IN (
    SELECT id FROM diagnoses ORDER BY id DESC LIMIT -1 OFFSET ?
)
"""


@dataclass(frozen=True)
class MemoryRecord:
    id: str
    timestamp: str
    signature: str
    category: str
    command: str
    context: str
    summary: str
    resolution: str
    project_id: str
    fix_accepted: bool | None
    fix_succeeded: bool | None
    applied_fix: str | None

    @property
    def outcome(self) -> str:
        if self.fix_succeeded is True:
            return "Verified"
        if self.fix_succeeded is False:
            return "Unsuccessful"
        if self.fix_accepted is True:
            return "Inconclusive"
        return "Declined" if self.fix_accepted is False else "Unrecorded"

    def recalled(self) -> str:
        if self.fix_succeeded is True:
            note = "A previous fix worked in this context. Review it before applying it again."
        elif self.fix_succeeded is False:
            note = "A previous fix attempt was unsuccessful in this context."
        else:
            note = "Faultline previously diagnosed this error in the same context."
        action = f"\nRecorded fix\n{self.applied_fix}" if self.applied_fix else ""
        return (f"{note}\n\nPrevious diagnosis\n{self.summary}\n\n"
                f"Previous suggestion\n{self.resolution}{action}")


def _record(row: tuple) -> MemoryRecord:
    return MemoryRecord(*row[:9], *(None if item is None else bool(item) for item in row[9:11]), row[11])


def _path() -> Path:
    return app_dir("XDG_STATE_HOME", ".local/state") / "history.sqlite3"


def _migrate(db: sqlite3.Connection) -> None:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > _SCHEMA:
        raise sqlite3.DatabaseError("history schema is newer than this Faultline version")
    if version == _SCHEMA:
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] == _SCHEMA:
            return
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
        existing = {row[1] for row in db.execute("PRAGMA table_info(diagnoses)")}
        for name, column_type in _MEMORY_COLUMNS.items():
            if name not in existing:
                db.execute(f"ALTER TABLE diagnoses ADD COLUMN {name} {column_type}")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS diagnoses_error_id ON diagnoses(error_id)")
        db.execute("""
            CREATE INDEX IF NOT EXISTS diagnoses_match
            ON diagnoses(signature, project_id, scope, id DESC)
        """)
        db.execute(f"PRAGMA user_version = {_SCHEMA}")


@contextmanager
def _database(create: bool = False) -> Iterator[sqlite3.Connection | None]:
    path = _path()
    if path.is_symlink():
        raise OSError("history database requires a regular file")
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
    elif not path.exists():
        yield None
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.15)) as db, db:
        db.execute("PRAGMA secure_delete = ON")
        _migrate(db)
        yield db


def save(
    result: Diagnosis, status: int | None, provider: str, limit: int, key_env: str, *,
    secret: str = "", memory: MemoryContext | None = None,
) -> str | None:
    if limit == 0:
        return None
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    error_id = uuid4().hex if memory is not None else None
    with _database(create=True) as db:
        assert db is not None
        base = (timestamp, status, provider, result.confidence)
        if memory is None:
            db.execute(
                "INSERT INTO diagnoses (timestamp, status, provider, confidence, summary) VALUES (?,?,?,?,?)",
                (*base, redact(result.summary, key_env, secret=secret)),
            )
        else:
            def clean(text: str) -> str:
                return private_text(text, key_env, secret=secret, arguments=memory.private_arguments)[:700]

            db.execute("""
                INSERT INTO diagnoses (timestamp, status, provider, confidence, summary, error_id,
                                       signature, category, command, context, resolution, project_id, scope)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (*base, clean(result.summary), error_id, memory.signature, clean(result.error_type),
                  private_text(memory.command, key_env, secret=secret)[:2048], memory.context,
                  clean(result.solution), memory.project_id, memory.scope))
        db.execute(_PRUNE, (limit,))
    return error_id


def recent(limit: int, *, clear: bool = False) -> list[tuple[str, int | None, str, str, str]]:
    if clear:
        clear_history()
        return []
    with _database() as db:
        if db is None:
            return []
        db.execute(_PRUNE, (limit,))
        return db.execute("""
            SELECT timestamp, status, provider, confidence, summary
            FROM diagnoses ORDER BY id DESC LIMIT ?
        """, (limit,)).fetchall()


def match(memory: MemoryContext) -> MemoryRecord | None:
    if not memory.matchable:
        return None
    with _database() as db:
        if db is None:
            return None
        rows = db.execute(_SELECT_MEMORY + """
            WHERE signature = ? AND project_id = ? AND scope = ?
            ORDER BY id DESC LIMIT 16
        """, (memory.signature, memory.project_id, memory.scope)).fetchall()
    if not rows:
        return None
    records = [_record(row) for row in rows]
    return next((record for record in records if record.fix_succeeded is not None), records[0])


def record_fix(error_id: str, accepted: bool, succeeded: bool | None, action: str) -> None:
    with _database() as db:
        if db is not None:
            db.execute("""
                UPDATE diagnoses SET fix_accepted = ?, fix_succeeded = ?, applied_fix = ?
                WHERE error_id = ?
            """, (accepted, succeeded if accepted else None, private_text(action)[:700] if accepted else None, error_id))


def memory_records(limit: int, *, query: str = "") -> list[MemoryRecord]:
    with _database() as db:
        if db is None:
            return []
        sql = _SELECT_MEMORY + " WHERE error_id IS NOT NULL"
        params: tuple = ()
        if query:
            sql += """
                AND instr(lower(error_id || ' ' || signature || ' ' || category || ' ' || command ||
                          ' ' || summary || ' ' || resolution || ' ' || coalesce(applied_fix, '')), lower(?)) > 0
            """
            params = (query,)
        return [_record(row) for row in db.execute(sql + " ORDER BY id DESC LIMIT ?", (*params, limit))]


def memory_counts() -> tuple[int, int, int, int]:
    with _database() as db:
        if db is None:
            return 0, 0, 0, 0
        return db.execute("""
            SELECT count(*), count(DISTINCT signature),
                   coalesce(sum(fix_succeeded = 1), 0), coalesce(sum(fix_succeeded = 0), 0)
            FROM diagnoses WHERE error_id IS NOT NULL
        """).fetchone()


def _sqlite_code(error: BaseException) -> int:
    return (getattr(error, "sqlite_errorcode", 0) or 0) & 0xFF


def message(error: BaseException) -> str:
    code = _sqlite_code(error)
    if code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}:
        return "Error Memory is unreadable. Run faultline memory clear to reset it."
    if code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
        return "Error Memory is busy. Try again shortly."
    return "Error Memory could not access local history."


def clear_history() -> None:
    path = _path()
    try:
        before = path.stat()
    except FileNotFoundError:
        return
    try:
        with _database() as db:
            if db is not None:
                db.execute("DELETE FROM diagnoses")
    except sqlite3.DatabaseError as error:
        if _sqlite_code(error) not in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}:
            raise
        _reset_corrupt(path, before)


def _reset_corrupt(path: Path, before: os.stat_result) -> None:
    if path.is_symlink() or not stat.S_ISREG(before.st_mode):
        raise OSError("Error Memory requires a regular local database file.")
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return
    with os.fdopen(fd, "r+b") as file:
        # Serialize explicit resets against each other. Truncating the same
        # inode avoids removing a new database created by another process.
        if os.name == "nt":
            from msvcrt import LK_NBLCK, locking

            locking(fd, LK_NBLCK, 1)
        else:
            from fcntl import LOCK_EX, LOCK_NB, flock

            flock(fd, LOCK_EX | LOCK_NB)
        after = os.fstat(fd)
        if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                or any(path.with_name(path.name + suffix).exists() for suffix in ("-journal", "-wal", "-shm"))):
            raise OSError("Error Memory changed or has active SQLite journals. Close other sessions and try again.")
        file.truncate(0)
        file.flush()
        os.fsync(fd)
