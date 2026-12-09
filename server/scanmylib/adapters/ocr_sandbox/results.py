"""Validation of a sandbox ``/v1/parse`` response (untrusted) into the files of a page.

Applies docs/SECURITY.md: bounded sizes, image names checked but never used on
disk (images become ``images/<key>_<n>.jpg``), images re-encoded, Markdown
sanitized; raw fields are type-checked and truncated before being stored in
``ocr/<key>.json``.
"""

from __future__ import annotations

import base64
import binascii
import logging
import math
import re
from collections.abc import Iterator

from ...application.ocr_engine import Block, OcrResultError, OutputImage, PageOcrOutput, RawOcrResult, RejectedImage
from ...application.scan_images import ImageRejected
from ...domain.readings import (
    MAX_DETECTED_NUMBER_LENGTH,
    clean_detected_numbers,
    clean_engine_identifier,
    read_engine_identity,
)
from ..pillow_images import MAX_OCR_IMAGE_BYTES, reencode_ocr_image
from .sanitize import MarkdownTooLarge, is_safe_image_name, sanitize_markdown

log = logging.getLogger(__name__)

MAX_IMAGES = 64
MAX_BLOCKS = 4000
MAX_BLOCK_CONTENT = 64 * 1024
MAX_BLOCKS_TEXT = 2 * 1024 * 1024
"""Characters of block text kept per page (a dense page has ~10k): without it, 4000 blocks of
64 KiB would write ~256 MiB of ocr/<key>.json for a single page."""
_MAX_BASE64_LENGTH = (MAX_OCR_IMAGE_BYTES + 2) // 3 * 4 + 1024
_SHORT_TEXT = re.compile(r"[^\x20-\x7e\u00a0-\u024f]")
_LEADING_NUMBER = re.compile(r"\s*([0-9]{1,4})\b")
_TRAILING_NUMBER = re.compile(r"\b([0-9]{1,4})\s*$")


def _valid_text(value: str) -> str:
    """The string with lone surrogates replaced: JSON can carry them, UTF-8 files cannot."""
    return value.encode("utf-8", "replace").decode("utf-8")


def _repair_reported_number(number: str) -> str:
    """A response may hold megabytes in a single string: it is cut to what a page keeps before the repair copies it."""
    return _valid_text(number.strip()[:MAX_DETECTED_NUMBER_LENGTH])


def _short_text(value: object, limit: int = 64) -> str | None:
    """A short printable string (engine names, labels...), or None."""
    if not isinstance(value, str):
        return None
    cleaned = _SHORT_TEXT.sub("", value).strip()[:limit]
    return cleaned or None


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _dimension(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 100_000 else None


def _blocks(value: object) -> list[Block]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_BLOCKS:
        raise OcrResultError("invalid blocks")
    blocks: list[Block] = []
    text_length = 0
    for item in value:
        if not isinstance(item, dict):
            continue
        bbox = item.get("bbox")
        coordinates = [_finite_number(v) for v in bbox] if isinstance(bbox, list) and len(bbox) == 4 else []
        finite_coordinates = [coordinate for coordinate in coordinates if coordinate is not None]
        order = item.get("order")
        content = item.get("content")
        text = _valid_text(content[:MAX_BLOCK_CONTENT]) if isinstance(content, str) else ""
        text_length += len(text)
        if text_length > MAX_BLOCKS_TEXT:
            raise OcrResultError("blocks too large")
        blocks.append(
            {
                "label": _short_text(item.get("label")) or "unknown",
                "content": text,
                "bbox": [round(coordinate, 1) for coordinate in finite_coordinates]
                if len(finite_coordinates) == 4
                else None,
                "order": order if isinstance(order, int) and not isinstance(order, bool) else None,
            }
        )
    return blocks


def _find_running_head_numbers(blocks: list[Block]) -> Iterator[str]:
    for block in blocks:
        if block["label"] in ("header", "footer"):
            text = block["content"].strip()[:200]
            match = _LEADING_NUMBER.match(text) or _TRAILING_NUMBER.search(text)
            if match:
                yield match[1]


def _page_number_strings(response: dict[str, object], blocks: list[Block]) -> tuple[str, ...]:
    """The numbers the response lists, or the contents of its page-number blocks when it holds no list; when the chosen
    source gives none, as an empty or unusable list does, the numbers starting or ending a header or footer."""
    reported = response.get("page_numbers")
    if isinstance(reported, list):
        numbers = clean_detected_numbers(
            _repair_reported_number(number) for number in reported if isinstance(number, str)
        )
    else:
        numbers = clean_detected_numbers(block["content"] for block in blocks if block["label"] == "number")
    return numbers or clean_detected_numbers(_find_running_head_numbers(blocks))


def _decode_images(value: object, key: str) -> tuple[list[OutputImage], dict[str, str], list[RejectedImage]]:
    """Re-encode the illustrations; return them, the name → file mapping and the rejects."""
    if value is None:
        value = []
    if not isinstance(value, list):
        raise OcrResultError("invalid images")
    if len(value) > MAX_IMAGES:
        raise OcrResultError(f"more than {MAX_IMAGES} images")
    outputs: list[OutputImage] = []
    files: dict[str, str] = {}
    rejected: list[RejectedImage] = []
    for item in value:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not is_safe_image_name(name) or name in files:
            rejected.append({"name": _short_text(name, 128), "reason": "invalid or duplicate name"})
            continue
        payload = item.get("data_b64")
        try:
            if not isinstance(payload, str) or len(payload) > _MAX_BASE64_LENGTH:
                raise ImageRejected("missing or oversized data")
            data = base64.b64decode(payload, validate=True)
            jpeg = reencode_ocr_image(data)
        except (binascii.Error, ImageRejected) as exc:
            log.warning("page %s: illustration %s rejected: %s", key, name, exc)
            rejected.append({"name": name, "reason": str(exc)[:200]})
            continue
        filename = f"{key}_{len(outputs) + 1}.jpg"
        outputs.append(OutputImage(filename, jpeg))
        files[name] = filename
    return outputs, files, rejected


def build_page_output(response: object, key: str) -> PageOcrOutput:
    """Validate a parse response for the page `key` and prepare its files."""
    if not isinstance(response, dict):
        raise OcrResultError("response is not a JSON object")
    markdown = response.get("markdown")
    if not isinstance(markdown, str):
        raise OcrResultError("markdown missing")

    images, files, rejected = _decode_images(response.get("images"), key)

    def resolve(reference: str) -> str | None:
        name = reference.removeprefix("imgs/")
        if reference.startswith("imgs/") and name in files:
            return f"../images/{files[name]}"
        return None

    try:
        sanitized = sanitize_markdown(markdown, resolve)
    except MarkdownTooLarge as exc:
        raise OcrResultError(str(exc)) from exc

    blocks = _blocks(response.get("blocks"))
    numbers = _page_number_strings(response, blocks)
    engine_value = response.get("engine")
    engine_info = engine_value if isinstance(engine_value, dict) else {}
    engine_identity = read_engine_identity(engine_value)
    engine = {
        "name": engine_identity.name,
        "pipeline_version": engine_identity.pipeline_version,
        "model": engine_identity.model,
        "backend": clean_engine_identifier(engine_info.get("backend")),
    }
    timings_value = response.get("timings")
    timings_info = timings_value if isinstance(timings_value, dict) else {}
    timings = {k: _finite_number(timings_info.get(k)) for k in ("queue_s", "load_s", "infer_s")}
    continuation = response.get("page_continuation")
    preprocess = response.get("preprocess")

    raw: RawOcrResult = {
        "key": key,
        "request_id": _short_text(response.get("request_id"), 128),
        "width": _dimension(response.get("width")),
        "height": _dimension(response.get("height")),
        "engine": engine,
        "timings": timings,
        "preprocess": {
            "angle": _finite_number(preprocess.get("angle")),
            "unwarped": preprocess.get("unwarped") is True,
        }
        if isinstance(preprocess, dict)
        else None,
        "page_continuation": {
            name: continuation.get(name) is True for name in ("starts_mid_paragraph", "ends_mid_paragraph")
        }
        if isinstance(continuation, dict)
        else None,
        "page_numbers": list(numbers),
        "images": [{"name": name, "file": f"images/{filename}"} for name, filename in files.items()],
        "rejected_images": rejected,
        "blocks": blocks,
    }
    return PageOcrOutput(
        markdown=sanitized,
        images=tuple(images),
        detected_numbers=numbers,
        engine=engine_identity.model or engine_identity.name or "OCR",
        engine_identity=engine_identity,
        duration_s=timings["infer_s"],
        raw=raw,
    )
