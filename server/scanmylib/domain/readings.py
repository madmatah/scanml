"""A reading's rules: its id, and the identity of the engine that made it, as its OCR result declares it."""

from __future__ import annotations

import re
from dataclasses import dataclass

_MAX_IDENTIFIER_LENGTH = 64
_NOT_IDENTIFIER = re.compile(r"[^A-Za-z0-9 ._+-]")
_UUID_BYTE_COUNT = 16
_UUID_VERSION_SHIFT_BITS = 76
_UUID_VARIANT_SHIFT_BITS = 62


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


def build_reading_id(random_bytes: bytes) -> str:
    """A version 4 UUID (RFC 9562, section 5.4), lowercase and hyphenated, as the ids of documents and pages are."""
    if len(random_bytes) != _UUID_BYTE_COUNT:
        raise ValueError(f"a reading's id is built from {_UUID_BYTE_COUNT} random bytes, not {len(random_bytes)}")
    number = int.from_bytes(random_bytes, "big")
    number = number & ~(0xF << _UUID_VERSION_SHIFT_BITS) | (0x4 << _UUID_VERSION_SHIFT_BITS)
    number = number & ~(0x3 << _UUID_VARIANT_SHIFT_BITS) | (0x2 << _UUID_VARIANT_SHIFT_BITS)
    digits = f"{number:032x}"
    return "-".join((digits[:8], digits[8:12], digits[12:16], digits[16:20], digits[20:]))
