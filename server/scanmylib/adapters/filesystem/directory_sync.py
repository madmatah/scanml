"""The sync of a directory, which makes the names it gained or lost survive a power loss."""

from __future__ import annotations

import errno
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

#: What a filesystem that cannot sync a directory answers, such as some network shares: the names are then as durable
#: as that filesystem makes them, and failing instead would fail every write there.
_SYNC_UNSUPPORTED = frozenset({errno.EINVAL, errno.ENOTSUP})


def sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    except OSError as exc:
        if exc.errno not in _SYNC_UNSUPPORTED:
            raise
        log.warning("cannot sync the directory %s, whose filesystem does not support it: %s", directory, exc)
    finally:
        os.close(descriptor)
