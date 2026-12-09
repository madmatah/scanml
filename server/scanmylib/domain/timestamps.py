"""Moments written as text: ISO 8601 with their offset, and the compact form of page keys and folder names."""

from __future__ import annotations

from datetime import datetime


def iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def is_iso(text: str) -> bool:
    """The one form in which every moment's text has been written, which reaches the outputs as it is: so a text in no
    other form, such as one that carries a line end or markup, ever gets there."""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return False
    return moment.utcoffset() is not None and iso(moment) == text


def compact(moment: datetime) -> str:
    """``YYYYMMDD-HHMMSS`` in the moment's own offset (page keys, trash folders)."""
    return moment.strftime("%Y%m%d-%H%M%S")
