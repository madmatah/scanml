"""The comparison of a reading with the page's current one, as the web UI shows it: the HTML of each text, rendered and
cleaned as a page's preview, with the words that the other text lacks marked, ``<ins>`` in the current text and
``<del>`` in the picked one, a long run of them shortened to its first words followed by
``<span class="hidden-characters" data-count="N">… and N more characters</span>``, then cleaned again.

The HTML is read into words with the standard library's tokenizer: a word is a run of non-blank characters of a text,
and a formula (``span.math-inline``, ``div.math-display``) is one word, its TeX, marked whole so that KaTeX still finds
it. The reading's own ``<ins>`` and ``<del>`` are dropped, their words kept, so that every mark is the comparison's.
What is re-emitted is what the first pass kept, escaped again, and the second pass keeps nothing else.
"""

from __future__ import annotations

import html
import itertools
import re
from collections.abc import Sequence
from dataclasses import dataclass
from html.parser import HTMLParser

from ...domain.text_differences import MAX_COMPARED_WORDS, ChangedRun, find_text_differences
from .preview import MAX_RENDERED_LENGTH, clean_marked_html, render_markdown

_FORMULA_CLASSES = {("span", "math-inline"), ("div", "math-display")}
_READING_MARKS = {"ins", "del"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_ILLUSTRATION_TAG = "img"
_BLANKS_AND_WORDS = re.compile(r"(\s+)")


@dataclass(frozen=True)
class ComparedText:
    markdown: str
    files_url: str


@dataclass(frozen=True)
class ComparedSide:
    html: str
    character_count: int


@dataclass(frozen=True)
class ReadingComparison:
    current: ComparedSide
    picked: ComparedSide
    is_marked: bool


@dataclass(frozen=True)
class _StartTag:
    name: str
    markup: str


@dataclass(frozen=True)
class _EndTag:
    name: str
    markup: str


@dataclass(frozen=True)
class _VoidTag:
    name: str
    markup: str


@dataclass(frozen=True)
class _Blank:
    markup: str


@dataclass(frozen=True)
class _Word:
    text: str
    markup: str


_Token = _StartTag | _EndTag | _VoidTag | _Blank | _Word


def build_reading_files_url(page_id: str, reading_id: str) -> str:
    return f"/api/pages/{page_id}/readings/{reading_id}/files"


def compare_readings(current: ComparedText, picked: ComparedText, *, is_same_reading: bool) -> ReadingComparison:
    if is_same_reading and current == picked:
        side = _show_unmarked(current)
        return ReadingComparison(current=side, picked=side, is_marked=True)
    if not is_same_reading and any(map(_is_shown_as_source_beyond_the_word_bound, (current, picked))):
        return ReadingComparison(current=_show_unmarked(current), picked=_show_unmarked(picked), is_marked=False)
    current_tokens = _read_tokens(render_markdown(current.markdown, current.files_url))
    picked_tokens = _read_tokens(render_markdown(picked.markdown, picked.files_url))
    differences = find_text_differences(
        _list_words(current_tokens), _list_words(picked_tokens), is_same_reading=is_same_reading
    )
    return ReadingComparison(
        current=ComparedSide(
            html=clean_marked_html(_write_marked(current_tokens, differences.current_runs, "ins"), current.files_url),
            character_count=len(current.markdown),
        ),
        picked=ComparedSide(
            html=clean_marked_html(_write_marked(picked_tokens, differences.picked_runs, "del"), picked.files_url),
            character_count=len(picked.markdown),
        ),
        is_marked=differences.is_marked,
    )


def _is_shown_as_source_beyond_the_word_bound(text: ComparedText) -> bool:
    # A text too long to render is shown as its escaped source, whose words are its own: they are counted without
    # reading the HTML, up to the bound.
    return (
        len(text.markdown) > MAX_RENDERED_LENGTH
        and len(text.markdown.split(None, MAX_COMPARED_WORDS)) > MAX_COMPARED_WORDS
    )


def _show_unmarked(text: ComparedText) -> ComparedSide:
    rendered_html = render_markdown(text.markdown, text.files_url)
    if len(text.markdown) > MAX_RENDERED_LENGTH:
        return ComparedSide(html=rendered_html, character_count=len(text.markdown))
    unmarked_html = clean_marked_html(_write_tokens(_read_tokens(rendered_html)), text.files_url)
    return ComparedSide(html=unmarked_html, character_count=len(text.markdown))


class _Tokenizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tokens: list[_Token] = []
        self._text = ""
        self._formula: tuple[str, str] | None = None
        self._formula_text = ""
        self._formula_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._formula is not None:
            self._formula_depth += tag not in _VOID_TAGS
            return
        if tag in _READING_MARKS:
            return
        self._flush_text()
        formula_class = dict(attrs).get("class")
        if formula_class is not None and (tag, formula_class) in _FORMULA_CLASSES:
            self._formula = (tag, formula_class)
        elif tag in _VOID_TAGS:
            self.tokens.append(_VoidTag(tag, _write_tag(tag, attrs)))
        else:
            self.tokens.append(_StartTag(tag, _write_tag(tag, attrs)))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if self._formula is not None:
            if self._formula_depth:
                self._formula_depth -= 1
            else:
                self._end_formula()
            return
        if tag in _READING_MARKS or tag in _VOID_TAGS:
            return
        self._flush_text()
        self.tokens.append(_EndTag(tag, f"</{tag}>"))

    def handle_data(self, data: str) -> None:
        if self._formula is not None:
            self._formula_text += data
        else:
            self._text += data

    def close(self) -> None:
        super().close()
        if self._formula is not None:
            self._end_formula()
        self._flush_text()

    def _end_formula(self) -> None:
        if self._formula is None:
            return
        tag, formula_class = self._formula
        markup = f'<{tag} class="{formula_class}">{html.escape(self._formula_text)}</{tag}>'
        self.tokens.append(_Word(self._formula_text, markup))
        self._formula, self._formula_text, self._formula_depth = None, "", 0

    def _flush_text(self) -> None:
        for part in _BLANKS_AND_WORDS.split(self._text):
            if not part:
                continue
            self.tokens.append(_Blank(part) if part.isspace() else _Word(part, html.escape(part)))
        self._text = ""


def _write_tag(tag: str, attributes: list[tuple[str, str | None]]) -> str:
    written = "".join(
        f' {attribute_name}="{html.escape(attribute_value or "")}"' for attribute_name, attribute_value in attributes
    )
    return f"<{tag}{written}>"


def _read_tokens(cleaned_html: str) -> list[_Token]:
    tokenizer = _Tokenizer()
    tokenizer.feed(cleaned_html)
    tokenizer.close()
    return tokenizer.tokens


def _list_words(tokens: Sequence[_Token]) -> list[str]:
    return [token.text for token in tokens if isinstance(token, _Word)]


def _write_tokens(tokens: Sequence[_Token]) -> str:
    return "".join(token.markup for token in tokens)


def _write_marked(tokens: Sequence[_Token], runs: Sequence[ChangedRun], mark: str) -> str:
    if not runs:
        return _write_tokens(tokens)
    word_positions = [position for position, token in enumerate(tokens) if isinstance(token, _Word)]
    hidden_positions = _find_hidden_positions(tokens, word_positions, runs)
    shown_word_indexes = {index for run in runs for index in range(run.start, run.shown_end)}
    hints = {word_positions[run.shown_end - 1]: run.hidden_character_count for run in runs if run.shown_end < run.end}
    parts: list[str] = []
    is_mark_open = False
    word_index = 0
    for position, token in enumerate(tokens):
        if isinstance(token, _Word):
            is_marked = word_index in shown_word_indexes
            word_index += 1
            if position in hidden_positions:
                continue
            if is_marked and not is_mark_open:
                parts.append(f"<{mark}>")
                is_mark_open = True
            parts.append(token.markup)
            if is_marked and (word_index not in shown_word_indexes or position in hints):
                parts.append(f"</{mark}>")
                is_mark_open = False
            if position in hints:
                parts.append(_write_hint(hints[position]))
            continue
        if position in hidden_positions:
            continue
        if is_mark_open and not isinstance(token, _Blank):
            parts.append(f"</{mark}>")
            is_mark_open = False
        parts.append(token.markup)
    if is_mark_open:
        parts.append(f"</{mark}>")
    return "".join(parts)


def _write_hint(hidden_character_count: int) -> str:
    return (
        f' <span class="hidden-characters" data-count="{hidden_character_count}">'
        f"… and {hidden_character_count} more characters</span>"
    )


def _find_hidden_positions(
    tokens: Sequence[_Token], word_positions: Sequence[int], runs: Sequence[ChangedRun]
) -> set[int]:
    if all(run.shown_end == run.end for run in runs):
        return set()
    partners = _pair_tags(tokens)
    illustrations_before = list(
        itertools.accumulate(
            (isinstance(token, _VoidTag) and token.name == _ILLUSTRATION_TAG for token in tokens), initial=0
        )
    )
    hidden: set[int] = set()
    for run in runs:
        if run.shown_end == run.end:
            continue
        span_start = word_positions[run.shown_end - 1] + 1
        span_end = word_positions[run.end - 1]
        span_end = _extend_over_closed_elements(tokens, partners, span_start, span_end)
        for position in range(span_start, span_end + 1):
            token = tokens[position]
            partner = partners.get(position)
            if isinstance(token, _StartTag | _EndTag):
                is_paired_inside = partner is not None and span_start <= partner <= span_end
                first, last = sorted((position, partner)) if partner is not None else (position, position)
                holds_an_illustration = illustrations_before[last] > illustrations_before[first]
                if is_paired_inside and not holds_an_illustration:
                    hidden.add(position)
            elif not (isinstance(token, _VoidTag) and token.name == _ILLUSTRATION_TAG):
                hidden.add(position)
    return hidden


def _extend_over_closed_elements(
    tokens: Sequence[_Token], partners: dict[int, int], span_start: int, span_end: int
) -> int:
    """The end of the span, past the end tags that close the elements it opened, and the blanks before them: those
    elements end with the hidden words, and would otherwise stay open on nothing."""
    position = span_end + 1
    while position < len(tokens):
        if isinstance(tokens[position], _Blank):
            position += 1
            continue
        partner = partners.get(position)
        if not (isinstance(tokens[position], _EndTag) and partner is not None and partner >= span_start):
            break
        span_end = position
        position += 1
    return span_end


def _pair_tags(tokens: Sequence[_Token]) -> dict[int, int]:
    partners: dict[int, int] = {}
    open_tags: list[tuple[int, str]] = []
    for position, token in enumerate(tokens):
        if isinstance(token, _StartTag):
            open_tags.append((position, token.name))
        elif isinstance(token, _EndTag) and open_tags and open_tags[-1][1] == token.name:
            start, _ = open_tags.pop()
            partners[start], partners[position] = position, start
    return partners
