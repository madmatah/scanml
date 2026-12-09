"""The rules of the database's copies in the library."""

from __future__ import annotations


def is_copy_due(last_copied_revision: int | None, revision: int) -> bool:
    return last_copied_revision is None or revision != last_copied_revision
