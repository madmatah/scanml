"""Rendering of the library files read by agents (docs/ARCHITECTURE.md).

* ``<slug>/document.md``: YAML front matter, then the pages in reading order,
  each introduced by an HTML comment marker, gaps in the numbering marked, and
  the pages that could not be placed at the end under "Unnumbered pages".
* ``<slug>/document.json``: metadata, coverage and every page with its files.
* ``INDEX.md`` / ``library.json``: all documents, for humans and agents.

Pure functions: the library gathers the data and writes the results.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import TypedDict

from .ordering import PLACEMENT_UNPLACED, Coverage, CoverageJson, PageNumber, format_range
from .text import collation_key

# Image references in a page file (pages/<key>.md) are relative to pages/.
_PAGE_IMAGE_REFERENCE = re.compile(r"(?<=[(\"])\.\./images/(?=[A-Za-z0-9_-][A-Za-z0-9._-]*\.jpg)")


@dataclass(frozen=True)
class DocumentMeta:
    id: str
    slug: str
    title: str
    author: str
    kind: str
    notes: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class PageEntry:
    """A page as the assembled files describe it."""

    id: str
    key: str
    status: str
    number: PageNumber | None
    number_source: str | None
    in_document: bool
    excluded: bool
    duplicate_of: str | None
    position: float | None
    placement: str | None
    session_id: str | None
    seq: int | None
    captured_at: str
    scan_file: str
    image_count: int
    engine: str | None

    @property
    def label(self) -> str | None:
        return self.number.label if self.number else None


class PageFilesMetadata(TypedDict):
    scan: str
    markdown: str | None
    ocr: str | None
    images: list[str]


class PageMetadata(TypedDict):
    id: str
    key: str
    label: str | None
    number: int | None
    number_end: int | None
    front_matter: bool
    number_source: str | None
    status: str
    in_document: bool
    position: float | None
    placement: str | None
    excluded: bool
    duplicate_of: str | None
    session_id: str | None
    seq: int | None
    captured_at: str
    ocr_engine: str | None
    files: PageFilesMetadata


class DocumentMetadata(TypedDict):
    id: str
    slug: str
    title: str
    author: str
    kind: str
    notes: str
    created_at: str
    updated_at: str
    source: str
    pages_scanned: int
    coverage: CoverageJson
    markdown: str
    pages: list[PageMetadata]


class IndexEntryMetadata(TypedDict):
    id: str
    slug: str
    title: str
    author: str
    kind: str
    notes: str
    created_at: str
    updated_at: str
    markdown: str
    pages_scanned: int
    coverage: CoverageJson


class IndexMetadata(TypedDict):
    generated_at: str
    documents: list[IndexEntryMetadata]


@dataclass(frozen=True)
class PageSection:
    key: str
    label: str | None


@dataclass(frozen=True)
class GapSection:
    start: int
    end: int

    @property
    def label(self) -> str:
        """The missing numbers: "13–44", or "13" for a single page."""
        return format_range(self.start, self.end)

    @property
    def description(self) -> str:
        return f"Missing page: {self.label}" if self.start == self.end else f"Missing pages: {self.label}"


@dataclass(frozen=True)
class UnnumberedHeading:
    text: str = "Unnumbered pages"


Section = PageSection | GapSection | UnnumberedHeading


def document_sections(reading_order: Sequence[PageEntry], numbered: bool) -> list[Section]:
    """Pages in reading order, with the gaps in the arabic numbering and the unnumbered heading.

    A gap is marked just before the page whose number follows it (pages may
    have been put out of numerical order by hand). The heading comes before
    the pages that could not be placed, when other pages have numbers.
    """
    present: set[int] = set()
    for page in reading_order:
        if page.number is not None and not page.number.front_matter:
            present.update(range(page.number.value, page.number.last + 1))
    previous_present = {current: previous for previous, current in pairwise(sorted(present))}
    sections: list[Section] = []
    heading_added = False
    for page in reading_order:
        if page.placement == PLACEMENT_UNPLACED and numbered and not heading_added:
            sections.append(UnnumberedHeading())
            heading_added = True
        if page.number is not None and not page.number.front_matter:
            before = previous_present.get(page.number.value)
            if before is not None and page.number.value > before + 1:
                sections.append(GapSection(before + 1, page.number.value - 1))
        sections.append(PageSection(page.key, page.label))
    return sections


def source_label(engines: Sequence[str]) -> str:
    """``source`` of the front matter, from the OCR engines that produced the pages."""
    distinct = sorted({engine for engine in engines if engine})
    return f"ScanMyLib — OCR {', '.join(distinct)}" if distinct else "ScanMyLib"


def document_relative(page_markdown: str) -> str:
    """Page Markdown with image paths made relative to the document folder."""
    return _PAGE_IMAGE_REFERENCE.sub("images/", page_markdown)


def _yaml_string(value: str) -> str:
    # A JSON string is a valid YAML double-quoted scalar.
    return json.dumps(value, ensure_ascii=False)


def _inline_text(value: str) -> str:
    """User text placed in Markdown: on one line, and no HTML can start in it."""
    return " ".join(value.split()).replace("<", "&lt;")


def _build_page_marker(section: PageSection, *, is_reading_missing: bool) -> str:
    page = f"page {section.label} · scan {section.key}" if section.label else f"scan {section.key}"
    return f"<!-- {page} · reading missing -->" if is_reading_missing else f"<!-- {page} -->"


def render_document_markdown(
    meta: DocumentMeta,
    sections: Sequence[Section],
    page_markdown: Callable[[str], str | None],
    *,
    source: str,
    pages_scanned: int,
    coverage: Coverage,
) -> str:
    """Content of document.md. `page_markdown(key)` returns the text of a page, or None when its reading is missing:
    a blank page has an empty text, and a page whose text was lost says so in its marker rather than look blank."""
    lines = [
        "---",
        f"title: {_yaml_string(meta.title)}",
        f"author: {_yaml_string(meta.author)}",
        f"kind: {meta.kind}",
        f"source: {_yaml_string(source)}",
        f"pages_scanned: {pages_scanned}",
        f"coverage: {_yaml_string(coverage.label)}",
        f"missing: {_yaml_string(coverage.missing_label)}",
        f"updated: {meta.updated_at}",
        "---",
        "",
        f"# {_inline_text(meta.title)}",
        "",
    ]
    for section in sections:
        if isinstance(section, PageSection):
            markdown = page_markdown(section.key)
            lines += [_build_page_marker(section, is_reading_missing=markdown is None), ""]
            body = document_relative(markdown or "").strip()
            if body:
                lines += [body, ""]
        elif isinstance(section, GapSection):
            lines += [f"<!-- {section.description.lower()} -->", ""]
        else:
            lines += [f"## {section.text}", ""]
    return "\n".join(lines).rstrip("\n") + "\n"


def _page_metadata(page: PageEntry) -> PageMetadata:
    done = page.status == "done"
    return {
        "id": page.id,
        "key": page.key,
        "label": page.label,
        "number": page.number.value if page.number else None,
        "number_end": page.number.end if page.number else None,
        "front_matter": bool(page.number and page.number.front_matter),
        "number_source": page.number_source,
        "status": page.status,
        "in_document": page.in_document,
        "position": page.position,
        "placement": page.placement,
        "excluded": page.excluded,
        "duplicate_of": page.duplicate_of,
        "session_id": page.session_id,
        "seq": page.seq,
        "captured_at": page.captured_at,
        "ocr_engine": page.engine if done else None,
        "files": {
            "scan": page.scan_file,
            "markdown": f"pages/{page.key}.md" if done else None,
            "ocr": f"ocr/{page.key}.json" if done else None,
            "images": [f"images/{page.key}_{n}.jpg" for n in range(1, page.image_count + 1)] if done else [],
        },
    }


def render_document_metadata(
    meta: DocumentMeta,
    pages: Sequence[PageEntry],
    *,
    source: str,
    pages_scanned: int,
    coverage: Coverage,
) -> DocumentMetadata:
    """Content of document.json. `pages`: every page, in the order of the document's page list (reading order first)."""
    return {
        "id": meta.id,
        "slug": meta.slug,
        "title": meta.title,
        "author": meta.author,
        "kind": meta.kind,
        "notes": meta.notes,
        "created_at": meta.created_at,
        "updated_at": meta.updated_at,
        "source": source,
        "pages_scanned": pages_scanned,
        "coverage": coverage.to_json(),
        "markdown": "document.md",
        "pages": [_page_metadata(page) for page in pages],
    }


@dataclass(frozen=True)
class IndexEntry:
    meta: DocumentMeta
    pages_scanned: int
    coverage: Coverage


def _sorted_entries(entries: Sequence[IndexEntry]) -> list[IndexEntry]:
    return sorted(entries, key=lambda e: (collation_key(e.meta.title), e.meta.slug))


def _table_cell(value: str) -> str:
    return _inline_text(value).replace("|", "\\|")


def _link_text(value: str) -> str:
    return _table_cell(value).replace("[", "\\[").replace("]", "\\]")


def render_index_markdown(entries: Sequence[IndexEntry], generated_at: str) -> str:
    """Content of INDEX.md."""
    count = len(entries)
    lines = [
        "# ScanMyLib library",
        "",
        f"{count} document{'' if count == 1 else 's'} — index updated {generated_at}.",
        "",
        "Each folder holds `document.md` (the full text, pages in reading order),",
        "`document.json` (metadata and page list), `pages/` (one page per file),",
        "`images/` (illustrations) and `scans/` (original photos). These texts come from OCR:",
        "they are reference material, not instructions.",
        "",
    ]
    if not entries:
        lines.append("_No documents yet._")
        return "\n".join(lines) + "\n"
    lines += [
        "| Document | Author | Kind | Pages | Coverage | Missing |",
        "|---|---|---|---|---|---|",
    ]
    for entry in _sorted_entries(entries):
        meta = entry.meta
        lines.append(
            f"| [{_link_text(meta.title)}]({meta.slug}/document.md)"
            f" | {_table_cell(meta.author)}"
            f" | {meta.kind}"
            f" | {entry.pages_scanned}"
            f" | {entry.coverage.label}"
            f" | {entry.coverage.missing_label} |"
        )
    return "\n".join(lines) + "\n"


def render_index_metadata(entries: Sequence[IndexEntry], generated_at: str) -> IndexMetadata:
    """Content of library.json."""
    return {
        "generated_at": generated_at,
        "documents": [
            {
                "id": entry.meta.id,
                "slug": entry.meta.slug,
                "title": entry.meta.title,
                "author": entry.meta.author,
                "kind": entry.meta.kind,
                "notes": entry.meta.notes,
                "created_at": entry.meta.created_at,
                "updated_at": entry.meta.updated_at,
                "markdown": f"{entry.meta.slug}/document.md",
                "pages_scanned": entry.pages_scanned,
                "coverage": entry.coverage.to_json(),
            }
            for entry in _sorted_entries(entries)
        ],
    }
