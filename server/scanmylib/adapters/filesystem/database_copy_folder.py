"""The folder of the database's copies, `LIBRARY_DIR/.database-copies/`, beside the store rather than in it, since
the store's folders are its documents'.

A copy's name is its moment in basic ISO 8601, in UTC, such as `scanmylib-20261210T031500Z.db`: at a fixed width,
the names sort as the moments do, so that the latest copy and a dated one are found by name; UTC repeats no hour at a
change of daylight saving time; and the name holds no colon, which some filesystems and sync tools refuse. The
copies of an earlier database are set aside into `earlier-<moment>/`, the moment in the copies' own form, such as
`earlier-20261210T031500Z/`, first under the pending name `earlier-<moment>.pending/`, which no copy nor finished
set-aside takes, so that a start finds a set-aside left unfinished by its name alone.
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
_EARLIER_COPIES_PREFIX = "earlier-"
_PENDING_SUFFIX = ".pending"
_PENDING_SET_ASIDE_NAME = re.compile(re.escape(_EARLIER_COPIES_PREFIX) + r"\d{8}T\d{6}Z" + re.escape(_PENDING_SUFFIX))
_COPY_NAME = re.compile(r"scanmylib-(\d{8}T\d{6}Z)\.db")
_MOMENT_FORMAT = "%Y%m%dT%H%M%SZ"


class FilesystemDatabaseCopyFolder:
    def __init__(self, library_root: Path) -> None:
        self._folder = library_root / DATABASE_COPIES_DIR

    def list_copies(self) -> list[datetime]:
        if not self._is_present():
            return []
        moments = [_read_moment(name) for name in _list_regular_file_names(self._folder)]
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

    def remove(self, taken_at: datetime) -> None:
        if self._is_present():
            (self._folder / _name_copy(taken_at)).unlink(missing_ok=True)

    def set_aside_copies(self, moment: datetime) -> PurePath | None:
        if not self._is_a_folder():
            return None
        for pending in self._list_pending_set_asides():
            self._complete_set_aside(pending)
        copy_names = [name for name in _list_regular_file_names(self._folder) if _read_moment(name) is not None]
        if not copy_names:
            sync_directory(self._folder)
            return None
        return self._set_aside(copy_names, moment)

    def _set_aside(self, copy_names: list[str], moment: datetime) -> Path:
        earlier_copies = self._folder / f"{_EARLIER_COPIES_PREFIX}{_format_moment(moment)}"
        _refuse_a_taken_name(earlier_copies)
        pending = earlier_copies.with_name(earlier_copies.name + _PENDING_SUFFIX)
        pending.mkdir()
        for name in copy_names:
            os.rename(self._folder / name, pending / name)
        return self._complete_set_aside(pending)

    def _complete_set_aside(self, pending: Path) -> Path:
        sync_directory(pending)
        sync_directory(self._folder)
        earlier_copies = pending.with_name(pending.name.removesuffix(_PENDING_SUFFIX))
        _refuse_a_taken_name(earlier_copies)
        os.rename(pending, earlier_copies)
        sync_directory(self._folder)
        return earlier_copies

    def _list_pending_set_asides(self) -> list[Path]:
        with os.scandir(self._folder) as entries:
            return [
                self._folder / entry.name
                for entry in entries
                if entry.is_dir(follow_symlinks=False) and _PENDING_SET_ASIDE_NAME.fullmatch(entry.name)
            ]

    def _is_a_folder(self) -> bool:
        mode = self._read_mode()
        return mode is not None and stat.S_ISDIR(mode)

    def _is_present(self) -> bool:
        mode = self._read_mode()
        if mode is None:
            return False
        if not stat.S_ISDIR(mode):
            raise NotADirectoryError(
                errno.ENOTDIR,
                "a symbolic link or a file stands at the name of the folder of the database's copies",
                str(self._folder),
            )
        return True

    def _read_mode(self) -> int | None:
        try:
            return self._folder.lstat().st_mode
        except FileNotFoundError:
            return None


def _name_copy(taken_at: datetime) -> str:
    return f"scanmylib-{_format_moment(taken_at)}.db"


def _format_moment(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(_MOMENT_FORMAT)


def _read_moment(name: str) -> datetime | None:
    match = _COPY_NAME.fullmatch(name)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), _MOMENT_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def _refuse_a_taken_name(name: Path) -> None:
    # A rename onto an empty folder replaces it, and that folder is not the api's to remove.
    if os.path.lexists(name):
        raise FileExistsError(errno.EEXIST, "something already stands at the name of the set-aside folder", str(name))


def _list_regular_file_names(folder: Path) -> list[str]:
    with os.scandir(folder) as entries:
        return [entry.name for entry in entries if entry.is_file(follow_symlinks=False)]
