"""A reading's rules: the identity of the engine that made it, as its OCR result declares it."""

from __future__ import annotations

import re
from dataclasses import dataclass

_MAX_IDENTIFIER_LENGTH = 64
_NOT_IDENTIFIER = re.compile(r"[^A-Za-z0-9 ._+-]")


@dataclass(frozen=True)
class EngineIdentity:
    name: str | None
    model: str | None
    pipeline_version: str | None


def clean_engine_identifier(declared: object) -> str | None:
    """An engine's identifiers are written into document.md (front matter ``source``), where markup or a URL must
    not get through."""
    if not isinstance(declared, str):
        return None
    cleaned = _NOT_IDENTIFIER.sub("", declared).strip()[:_MAX_IDENTIFIER_LENGTH]
    return cleaned or None


def read_engine_identity(declared_engine: object) -> EngineIdentity:
    declared = declared_engine if isinstance(declared_engine, dict) else {}
    return EngineIdentity(
        name=clean_engine_identifier(declared.get("name")),
        model=clean_engine_identifier(declared.get("model")),
        pipeline_version=clean_engine_identifier(declared.get("pipeline_version")),
    )
