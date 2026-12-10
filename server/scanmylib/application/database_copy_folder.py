"""The folder of the database's copies, in the library.

A copy is known by the moment it was taken, to the second, which its name carries in UTC; only a regular file of the
copies' exact name is a copy: the folder lists nothing else. A copy is first written at the aside file, which preparing
it clears of what a stopped api left there, then kept: synced, given the name of its moment, which replaces a copy of
the same second, and its name synced, so that a copy's name never stands at an unfinished file. Discarding the aside
file removes it, and removing a copy removes the one of that moment, by its name at the folder's top level; a missing
one is no error for either. The folder is made with the first copy; a symbolic link or a file at
its name fails every operation with OSError, so that nothing is written, nor listed, through a link.
Keeping a copy then syncs the library's root, whether or not that copy made the folder, so that a power loss never
takes the folder with a copy it reported kept, even a folder that a stopped api made and never synced; it gives the
location of the copy kept, which the api logs.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import PurePath
from typing import Protocol


class DatabaseCopyFolder(Protocol):
    def list_copies(self) -> list[datetime]: ...
    def prepare_aside(self) -> PurePath: ...
    def keep(self, aside: PurePath, taken_at: datetime) -> PurePath: ...
    def discard(self, aside: PurePath) -> None: ...
    def remove(self, taken_at: datetime) -> None: ...
