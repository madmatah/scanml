"""The folder of the database's copies, `LIBRARY_DIR/.database-copies/`, beside the store rather than in it, since
the store's folders are its documents'.

A copy's name is its moment in basic ISO 8601, in UTC, such as `scanmylib-20261210T031500Z.db`: at a fixed width,
the names sort as the moments do, so that the latest copy and a dated one are found by name; UTC repeats no hour at a
change of daylight saving time; and the name holds no colon, which some filesystems and sync tools refuse.
"""

from __future__ import annotations

import errno
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path, PurePath

from .directory_sync import sync_directory

DATABASE_COPIES_DIR = ".database-copies"
_ASIDE_NAME = "unfinished-copy.partial"
_COPY_NAME = re.compile(r"scanmylib-(\d{8}T\d{6}Z)\.db")
_MOMENT_FORMAT = "%Y%m%dT%H%M%SZ"


class FilesystemDatabaseCopyFolder:
    def __init__(self, library_root: Path) -> None:
        self._folder = library_root / DATABASE_COPIES_DIR

    def list_copies(self) -> list[datetime]:
        if not self._is_present():
            return []
        with os.scandir(self._folder) as entries:
            moments = [_read_moment(entry.name) for entry in entries if entry.is_file(follow_symlinks=False)]
        return sorted(moment for moment in moments if moment is not None)

    def prepare_aside(self) -> PurePath:
        if not self._is_present():
            self._folder.mkdir()
        aside = self._folder / _ASIDE_NAME
        aside.unlink(missing_ok=True)
        return aside

    def keep(self, aside: PurePath, taken_at: datetime) -> PurePath:
        if not self._is_present():
            raise FileNotFoundError(errno.ENOENT, "the folder of the database's copies is gone", str(self._folder))
        descriptor = os.open(aside, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        copy = self._folder / _name_copy(taken_at)
        os.replace(aside, copy)
        sync_directory(self._folder)
        sync_directory(self._folder.parent)
        return copy

    def discard(self, aside: PurePath) -> None:
        if self._is_present():
            Path(aside).unlink(missing_ok=True)

    def _is_present(self) -> bool:
        try:
            status = self._folder.lstat()
        except FileNotFoundError:
            return False
        if not stat.S_ISDIR(status.st_mode):
            raise NotADirectoryError(
                errno.ENOTDIR,
                "a symbolic link or a file stands at the name of the folder of the database's copies",
                str(self._folder),
            )
        return True


def _name_copy(taken_at: datetime) -> str:
    return f"scanmylib-{taken_at.astimezone(UTC).strftime(_MOMENT_FORMAT)}.db"


def _read_moment(name: str) -> datetime | None:
    match = _COPY_NAME.fullmatch(name)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), _MOMENT_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None
