import base64
import hashlib
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import time_ns
from uuid import uuid4

from ..context.paths import SOURCE_LIMIT, read_source, source_path
from .diff_engine import ReviewedPatch


def _archive(root: Path, *, create: bool = False) -> Path:
    directory = root
    for name in (".faultline", "backups"):
        directory /= name
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or directory.resolve() != directory:
            raise ValueError("the Faultline backup directory must stay inside the project")
    return directory


def _write_if_current(root: Path, path: Path, expected: bytes, data: bytes) -> None:
    if len(data) > SOURCE_LIMIT:
        raise ValueError("updated source exceeds the file-size limit")
    target = source_path(root, path)
    mode = stat.S_IMODE(target.stat().st_mode)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".faultline-edit-", delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            file.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.chmod(temp, mode)
        # Recheck the source after preparing the replacement and before renaming.
        if read_source(source_path(root, target))[0] != expected:
            raise ValueError("the file changed since the diff was reviewed")
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def _lock(archive: Path):
    path = archive / ".edit-lock"
    if path.is_symlink():
        raise ValueError("the backup lock cannot be a symlink")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            if os.name == "nt":
                from msvcrt import LK_NBLCK, locking

                locking(fd, LK_NBLCK, 1)
            else:
                from fcntl import LOCK_EX, LOCK_NB, flock

                flock(fd, LOCK_EX | LOCK_NB)
        except OSError:
            raise ValueError("another Faultline edit or undo is in progress") from None
        yield
    finally:
        os.close(fd)


def apply_patch(patch: ReviewedPatch) -> Path:
    source = patch.source
    archive = _archive(source.root, create=True)
    with _lock(archive):
        return _apply_locked(patch, archive)


def _apply_locked(patch: ReviewedPatch, archive: Path) -> Path:
    source = patch.source
    target = source_path(source.root, source.path)
    if read_source(target)[0] != patch.original:
        raise ValueError("the file changed since the diff was reviewed")
    ignore = archive.parent / ".gitignore"
    try:
        with ignore.open("x", encoding="utf-8") as file:
            file.write("*\n")
    except FileExistsError:
        pass
    backup = archive / f"{time_ns()}-{uuid4().hex}.json"
    data = {
        "file": source.relative, "timestamp": datetime.now(UTC).isoformat(),
        "source": base64.b64encode(patch.original).decode("ascii"),
        "expected": hashlib.sha256(patch.updated).hexdigest(),
    }
    fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file)
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        backup.unlink(missing_ok=True)
        raise
    try:
        _write_if_current(source.root, target, patch.original, patch.updated)
    except (OSError, ValueError):
        backup.unlink(missing_ok=True)
        raise
    except KeyboardInterrupt:
        # An interrupt can arrive before or after the atomic replacement.
        try:
            if read_source(source_path(source.root, target))[0] == patch.original:
                backup.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
        raise
    return backup


def undo(root: Path) -> str | None:
    archive = _archive(root)
    if not archive.is_dir():
        return None
    with _lock(archive):
        return _undo_locked(root, archive)


def _undo_locked(root: Path, archive: Path) -> str | None:
    latest = max(archive.glob("*.json"), default=None)
    if latest is None:
        return None
    if latest.is_symlink() or not latest.is_file():
        raise ValueError("the latest backup is not a regular snapshot")
    try:
        with latest.open("rb") as file:
            record = json.loads(file.read(2 * SOURCE_LIMIT))
        relative, expected, original = record["file"], record["expected"], base64.b64decode(record["source"], validate=True)
        if not isinstance(relative, str) or len(relative) > 500 or b"\0" in original:
            raise ValueError
        original.decode("utf-8-sig")
    except (KeyError, TypeError, ValueError, UnicodeError, RecursionError):
        raise ValueError("the latest backup is invalid") from None
    path = source_path(root, root / relative)
    current = read_source(path)[0]
    if hashlib.sha256(current).hexdigest() != expected:
        raise ValueError("the file changed after the patch was applied")
    _write_if_current(root, path, current, original)
    latest.unlink()
    return relative
