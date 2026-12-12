"""The comparison of a reading with the page's current one, as HTML for the web UI
(adapters/http_api/reading_comparison.py), with the second pass of the sanitizer (adapters/http_api/preview.py)."""

from __future__ import annotations

from typing import NamedTuple

import pytest

from hostile_markup import HOSTILE_PAYLOAD_COUNT, generate_hostile_payloads, parse_markup, sanitize_page
from scanmylib.adapters.http_api.preview import MAX_RENDERED_LENGTH, clean_marked_html
from scanmylib.adapters.http_api.reading_comparison import ComparedText, ReadingComparison, compare_readings
from scanmylib.devtools.fake_ocr import canned_page, revised_page
from scanmylib.domain.text_differences import MAX_COMPARED_WORDS

PAGE_URL = "/api/pages/0b000000-0000-4000-8000-000000000000"
CURRENT_FILES_URL = f"{PAGE_URL}/readings/0c000000-0000-4000-8000-000000000001/files"
PICKED_FILES_URL = f"{PAGE_URL}/readings/0c000000-0000-4000-8000-000000000002/files"
FAKE_ILLUSTRATION_REFERENCE = "imgs/img_in_image_box_120_340_980_900.png"
ILLUSTRATION_REFERENCE = "../images/K_1.jpg"
CLEAN_TEXT = "A clean paragraph of an invented page."
# Laid out by hand: the formatter would put each tag on a line of its own, and the allowlist would span a screen.
TAGS_A_COMPARISON_MAY_HOLD = frozenset(
    {
        "p", "br", "hr", "div", "span", "center", "b", "strong", "i", "em", "u", "s", "strike", "del", "ins", "sub",
        "sup", "small", "mark", "code", "pre", "kbd", "samp", "var", "blockquote", "q", "cite", "abbr", "h1", "h2",
        "h3", "h4", "h5", "h6", "ul", "ol", "li", "dl", "dt", "dd", "table", "thead", "tbody", "tfoot", "tr", "th",
        "td", "caption", "colgroup", "col", "img", "figure", "figcaption", "a",
    }
)  # fmt: skip
CLASSES_A_COMPARISON_MAY_HOLD = frozenset(
    {("div", "math-display"), ("span", "math-inline"), ("pre", "markdown-source"), ("span", "hidden-characters")}
)
# Laid out by hand, as the tags above: the formatter would put each pair on a line of its own.
ATTRIBUTES_A_COMPARISON_MAY_HOLD = frozenset(
    {
        ("img", "src"), ("img", "alt"), ("img", "width"), ("img", "height"), ("a", "href"), ("a", "title"),
        ("a", "rel"), ("td", "colspan"), ("td", "rowspan"), ("td", "valign"), ("th", "colspan"), ("th", "rowspan"),
        ("th", "valign"), ("col", "span"), ("colgroup", "span"), ("ol", "start"), ("div", "class"),
        ("span", "class"), ("pre", "class"), ("span", "data-count"),
    }
)  # fmt: skip
MARKS = frozenset({"ins", "del"})


class ComparedPayload(NamedTuple):
    payload: str
    as_the_current_text_against_an_empty_one: ReadingComparison
    as_the_picked_text: ReadingComparison


class MarkPath(NamedTuple):
    picked_markdown: str
    is_same_reading: bool
    is_marked: bool


class MarkedReading(NamedTuple):
    comparison: ReadingComparison
    is_marked: bool


def compare(current_markdown: str, picked_markdown: str, *, is_same_reading: bool = False) -> ReadingComparison:
    return compare_readings(
        ComparedText(current_markdown, CURRENT_FILES_URL),
        ComparedText(picked_markdown, PICKED_FILES_URL),
        is_same_reading=is_same_reading,
    )


def read_fake_markdown(markdown: str) -> str:
    return markdown.replace(FAKE_ILLUSTRATION_REFERENCE, ILLUSTRATION_REFERENCE)


def find_unsafe_comparison_html(html: str, files_url: str) -> list[str]:
    collected_markup = parse_markup(html)
    findings = list(collected_markup.non_tag_markup)
    for tag, attributes in collected_markup.tags:
        if tag not in TAGS_A_COMPARISON_MAY_HOLD:
            findings.append(f"tag {tag}")
        for attribute_name, attribute_value in attributes:
            if attribute_name != "align" and (tag, attribute_name) not in ATTRIBUTES_A_COMPARISON_MAY_HOLD:
                findings.append(f"attribute {attribute_name} of {tag}")
            if attribute_name == "class" and (tag, attribute_value) not in CLASSES_A_COMPARISON_MAY_HOLD:
                findings.append(f"class {attribute_value} of {tag}")
            if attribute_name == "data-count" and not (attribute_value or "").isdigit():
                findings.append(f"data-count {attribute_value}")
            if attribute_name in ("src", "href") and not (attribute_value or "").startswith(f"{files_url}/images/"):
                findings.append(f"{attribute_name} of {tag}: {attribute_value}")
    return findings


def find_unsafe_sides(comparison: ReadingComparison) -> list[str]:
    return find_unsafe_comparison_html(comparison.current.html, CURRENT_FILES_URL) + find_unsafe_comparison_html(
        comparison.picked.html, PICKED_FILES_URL
    )


def find_unsafe_payload_html(compared: ComparedPayload) -> list[str]:
    return find_unsafe_sides(compared.as_the_current_text_against_an_empty_one) + find_unsafe_sides(
        compared.as_the_picked_text
    )


def list_sides_that_a_third_pass_changes(compared: ComparedPayload) -> list[str]:
    sides = [
        (
            "current, against an empty text",
            compared.as_the_current_text_against_an_empty_one.current.html,
            CURRENT_FILES_URL,
        ),
        ("picked", compared.as_the_picked_text.picked.html, PICKED_FILES_URL),
    ]
    return [name for name, html, files_url in sides if clean_marked_html(html, files_url) != html]


def list_tag_names(html: str) -> list[str]:
    return [tag for tag, _ in parse_markup(html).tags]


def list_sources(html: str) -> list[str | None]:
    return [dict(attributes).get("src") for tag, attributes in parse_markup(html).tags if tag == "img"]


class TestTheReadingComparison:
    class TestTheCompareReadingsFunction:
        class TestWhenTheCurrentReadingChangesAWordAndAddsAParagraph:
            @pytest.fixture(scope="class")
            @classmethod
            def comparison(cls) -> ReadingComparison:
                return compare(
                    read_fake_markdown(revised_page(1200, 1042, None)["markdown"]),
                    read_fake_markdown(canned_page(1200, 1042, None)["markdown"]),
                )

            def test_should_say_that_it_marked_the_differences(self, comparison: ReadingComparison) -> None:
                assert comparison.is_marked is True

            def test_should_mark_the_word_of_the_current_text_as_inserted(self, comparison: ReadingComparison) -> None:
                assert "The <ins>joiner</ins> measures" in comparison.current.html

            def test_should_mark_the_word_of_the_picked_text_as_deleted(self, comparison: ReadingComparison) -> None:
                assert "The <del>carpenter</del> measures" in comparison.picked.html

            def test_should_shorten_the_added_paragraph_to_its_first_words_and_count_the_characters_of_the_rest(
                self, comparison: ReadingComparison
            ) -> None:
                assert (
                    '<p><ins>The mill stood dry on its hill, its</ins> <span class="hidden-characters" '
                    'data-count="359">… and 359 more characters</span></p>'
                ) in comparison.current.html

            def test_should_drop_the_rest_of_the_added_paragraph(self, comparison: ReadingComparison) -> None:
                assert "grinding" not in comparison.current.html

            def test_should_point_each_side_s_illustration_at_the_files_of_its_reading(
                self, comparison: ReadingComparison
            ) -> None:
                assert (list_sources(comparison.current.html), list_sources(comparison.picked.html)) == (
                    [f"{CURRENT_FILES_URL}/images/K_1.jpg"],
                    [f"{PICKED_FILES_URL}/images/K_1.jpg"],
                )

            def test_should_give_the_length_of_each_side_s_markdown(self, comparison: ReadingComparison) -> None:
                assert (comparison.current.character_count, comparison.picked.character_count) == (
                    len(read_fake_markdown(revised_page(1200, 1042, None)["markdown"])),
                    len(read_fake_markdown(canned_page(1200, 1042, None)["markdown"])),
                )

        class TestWhenALongRunSpansParagraphsAFormulaAndAnIllustration:
            @pytest.fixture
            def comparison(self) -> ReadingComparison:
                kept_before, kept_after = "Intro stays.", "Outro stays."
                return compare(
                    f"{kept_before}\n\n{'alder ' * 40}\n\n![Figure]({ILLUSTRATION_REFERENCE})\n\n{'birch ' * 10}"
                    f"\n\n$$x^2$$\n\n{kept_after}",
                    f"{kept_before}\n\n{kept_after}",
                )

            def test_should_drop_the_paragraphs_and_the_formula_it_leaves_empty_but_keep_the_illustration(
                self, comparison: ReadingComparison
            ) -> None:
                assert comparison.current.html == (
                    "<p>Intro stays.</p>\n<p><ins>alder alder alder alder alder alder</ins> "
                    '<span class="hidden-characters" data-count="267">… and 267 more characters</span></p>'
                    f'<p><img src="{CURRENT_FILES_URL}/images/K_1.jpg" alt="Figure"></p><p>Outro stays.</p>\n'
                )

        class TestWhenAFormulaChanges:
            @pytest.fixture
            def comparison(self) -> ReadingComparison:
                return compare("The area is $a+b$ here.", "The area is $a+c$ here.")

            def test_should_mark_the_formula_whole_so_that_katex_still_finds_it(
                self, comparison: ReadingComparison
            ) -> None:
                assert (comparison.current.html, comparison.picked.html) == (
                    '<p>The area is <ins><span class="math-inline">a+b</span></ins> here.</p>\n',
                    '<p>The area is <del><span class="math-inline">a+c</span></del> here.</p>\n',
                )

        class TestWhenAReadingIsMadeOfRandomHostileFragmentsSanitized:
            @pytest.fixture(scope="class")
            @classmethod
            def compared_payloads(cls) -> list[ComparedPayload]:
                return [
                    ComparedPayload(
                        payload,
                        as_the_current_text_against_an_empty_one=compare(sanitize_page(payload), ""),
                        as_the_picked_text=compare(CLEAN_TEXT, sanitize_page(payload)),
                    )
                    for payload in generate_hostile_payloads()
                ]

            def test_should_give_safe_html_every_time(self, compared_payloads: list[ComparedPayload]) -> None:
                assert len(compared_payloads) == HOSTILE_PAYLOAD_COUNT
                assert [
                    (compared.payload, finding)
                    for compared in compared_payloads
                    for finding in find_unsafe_payload_html(compared)
                ] == []

            def test_should_give_html_that_a_third_pass_of_the_sanitizer_leaves_as_it_is(
                self, compared_payloads: list[ComparedPayload]
            ) -> None:
                assert len(compared_payloads) == HOSTILE_PAYLOAD_COUNT
                assert [
                    (compared.payload, side)
                    for compared in compared_payloads
                    for side in list_sides_that_a_third_pass_changes(compared)
                ] == []

        class TestWhenAReadingHoldsAnIllustration:
            @pytest.fixture
            def comparison(self) -> ReadingComparison:
                return compare(f"![Figure]({ILLUSTRATION_REFERENCE})\n\nA caption.", "A caption.")

            def test_should_keep_it_through_both_passes_under_the_files_of_its_reading(
                self, comparison: ReadingComparison
            ) -> None:
                assert list_sources(comparison.current.html) == [f"{CURRENT_FILES_URL}/images/K_1.jpg"]

        class TestWhenAReadingIsLongerThanTheRenderingLimitAndTheWordBound:
            OVERSIZED_MARKDOWN = "the reader's word " * (MAX_RENDERED_LENGTH // 18 + 1)

            @pytest.fixture(scope="class")
            @classmethod
            def comparison(cls) -> ReadingComparison:
                return compare(cls.OVERSIZED_MARKDOWN, CLEAN_TEXT)

            def test_should_keep_the_class_that_shows_it_as_its_source(self, comparison: ReadingComparison) -> None:
                assert comparison.current.html.startswith('<pre class="markdown-source">the reader')

            def test_should_give_its_source_as_the_preview_escapes_it_without_reading_it_into_words_again(
                self, comparison: ReadingComparison
            ) -> None:
                assert comparison.current.html == (
                    f'<pre class="markdown-source">{self.OVERSIZED_MARKDOWN.replace("'", "&#x27;")}</pre>'
                )

            def test_should_mark_nothing(self, comparison: ReadingComparison) -> None:
                assert comparison.is_marked is False

        class TestWhenAReadingIsLongerThanTheRenderingLimitButWithinTheWordBound:
            @pytest.fixture(scope="class")
            @classmethod
            def comparison(cls) -> ReadingComparison:
                long_word = "x" * 40
                markdown = f"{long_word} " * (MAX_RENDERED_LENGTH // (len(long_word) + 1) + 1)
                return compare(markdown, CLEAN_TEXT)

            def test_should_still_mark_its_words_in_its_source(self, comparison: ReadingComparison) -> None:
                assert comparison.current.html.startswith('<pre class="markdown-source"><ins>xxxx')

        class TestWhenAReadingIsComparedWithItself:
            @pytest.fixture
            def comparison(self) -> ReadingComparison:
                reading = ComparedText("<ins>alpha</ins> and omega", CURRENT_FILES_URL)
                return compare_readings(reading, reading, is_same_reading=True)

            def test_should_render_it_once_for_both_sides(self, comparison: ReadingComparison) -> None:
                assert comparison.current is comparison.picked

            def test_should_drop_its_own_ins_and_del_but_keep_their_words(self, comparison: ReadingComparison) -> None:
                assert comparison.current.html == "<p>alpha and omega</p>\n"

        class TestWhenTheOcrWroteTheHintOfAShortenedRun:
            @pytest.fixture
            def comparison(self) -> ReadingComparison:
                return compare('<span class="hidden-characters" data-count="7">forged</span> hint', CLEAN_TEXT)

            def test_should_drop_its_class_and_its_count_so_that_every_hint_is_the_comparison_s(
                self, comparison: ReadingComparison
            ) -> None:
                assert ("hidden-characters" in comparison.current.html, "data-count" in comparison.current.html) == (
                    False,
                    False,
                )

        class TestWhenAReadingHoldsItsOwnInsAndDel:
            @pytest.fixture(
                scope="class",
                params=[
                    MarkPath("alpha and omega", is_same_reading=False, is_marked=True),
                    MarkPath("word " * (MAX_COMPARED_WORDS + 1), is_same_reading=False, is_marked=False),
                    MarkPath("", is_same_reading=True, is_marked=True),
                ],
                ids=[
                    "compared-with-the-same-words-without-them",
                    "compared-with-a-text-over-the-word-bound",
                    "compared-with-itself",
                ],
            )
            @classmethod
            def marked_reading(cls, request: pytest.FixtureRequest) -> MarkedReading:
                path: MarkPath = request.param
                current_markdown = "<ins>alpha</ins> and <del>omega</del>"
                picked_markdown = current_markdown if path.is_same_reading else path.picked_markdown
                comparison = compare(current_markdown, picked_markdown, is_same_reading=path.is_same_reading)
                return MarkedReading(comparison, path.is_marked)

            def test_should_yield_no_ins_or_del_so_that_every_mark_is_the_comparison_s(
                self, marked_reading: MarkedReading
            ) -> None:
                html = marked_reading.comparison.current.html
                assert [tag for tag in list_tag_names(html) if tag in MARKS] == []

            def test_should_keep_their_words(self, marked_reading: MarkedReading) -> None:
                assert "<p>alpha and omega</p>" in marked_reading.comparison.current.html

            def test_should_say_whether_it_marked_the_differences(self, marked_reading: MarkedReading) -> None:
                assert marked_reading.comparison.is_marked is marked_reading.is_marked

        class TestWhenEachReadingRepeatsOneWordAsMuchAsTheWordBoundAllows:
            @pytest.fixture(scope="class")
            @classmethod
            def comparison(cls) -> ReadingComparison:
                markdown = "loop " * MAX_COMPARED_WORDS
                return compare(markdown, markdown)

            def test_should_mark_nothing_since_the_first_search_alone_would_pass_the_run_budget(
                self, comparison: ReadingComparison
            ) -> None:
                assert comparison.is_marked is False
