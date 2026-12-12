"""The differences between two readings of a page, word by word (domain/text_differences.py)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import pytest

from scanmylib.devtools.fake_ocr import canned_page, revised_page
from scanmylib.domain.text_differences import (
    MAX_COMPARED_WORDS,
    ChangedRun,
    TextDifferences,
    find_text_differences,
    shorten_run,
)

#: Large enough that no run of these tests passes it, so that only the word bound can leave the texts unmarked.
UNBOUNDED_DIFF_STEPS = 10**12
#: Large enough that no text of these tests passes it, so that only the run budget can leave the texts unmarked.
UNBOUNDED_WORD_COUNT = 10**6
#: Two texts that differ in one word between two shared runs of three: the first search for the longest match costs
#: 13 steps (7 words, 6 of them found once in the other text), the second 7 more.
TEXTS_THAT_NEED_SEVERAL_SEARCHES = ("a b c x d e f".split(), "a b c y d e f".split())
DIFF_STEPS_OF_THE_FIRST_SEARCH_ONLY = 15
NINE_LETTER_WORD = "carpenter"
STAIRCASE_SHARED_RUN_COUNT = 2_000
STAIRCASE_CURRENT_REPEATS = 1_500
STAIRCASE_PICKED_REPEATS = 500
REPEATED_WORD = "the"


@dataclass(frozen=True)
class ComparedWords:
    current: list[str]
    picked: list[str]
    current_runs: list[tuple[str, ...]]
    picked_runs: list[tuple[str, ...]]


@dataclass(frozen=True)
class Comparison:
    current: list[str]
    picked: list[str]
    differences: TextDifferences


@dataclass(frozen=True)
class RunToShorten:
    words: list[str]
    start: int
    end: int
    shortened: ChangedRun


def list_run_words(words: Sequence[str], runs: Sequence[ChangedRun]) -> list[tuple[str, ...]]:
    return [tuple(words[run.start : run.end]) for run in runs]


def build_staircase() -> tuple[list[str], list[str]]:
    shared_words = [f"u{index}" for index in range(1, STAIRCASE_SHARED_RUN_COUNT + 1)]
    current = shared_words + [
        word for index in range(1, STAIRCASE_CURRENT_REPEATS + 1) for word in (REPEATED_WORD, f"p{index}")
    ]
    picked = [word for index, shared_word in enumerate(shared_words, 1) for word in (shared_word, f"q{index}")] + [
        word for index in range(1, STAIRCASE_PICKED_REPEATS + 1) for word in (REPEATED_WORD, f"r{index}")
    ]
    return current, picked


def sum_shared_words(current: Sequence[str], picked: Sequence[str]) -> int:
    picked_counts = Counter(picked)
    return sum(count * picked_counts[word] for word, count in Counter(current).items())


class TestTheTextDifferences:
    class TestTheFindTextDifferencesFunction:
        class TestWhenTwoReadingsAreCompared:
            @pytest.fixture(
                params=[
                    ComparedWords("the river rose".split(), "the river rose".split(), [], []),
                    ComparedWords(
                        "the river rose in the night".split(),
                        "the river rase in the night".split(),
                        [("rose",)],
                        [("rase",)],
                    ),
                    ComparedWords("the river rose".split(), "the river rose and fell".split(), [], [("and", "fell")]),
                    ComparedWords("the river rose and fell".split(), "the river rose".split(), [("and", "fell")], []),
                    ComparedWords(["solve", "x + y", "now"], ["solve", "x + z", "now"], [("x + y",)], [("x + z",)]),
                ],
                ids=[
                    "identical-texts-mark-nothing",
                    "a-changed-word-is-marked-on-both-sides",
                    "words-the-picked-text-adds-are-marked-in-it",
                    "words-the-picked-text-lacks-are-marked-in-the-current-one",
                    "a-formula-is-one-word",
                ],
            )
            def compared_words(self, request: pytest.FixtureRequest) -> ComparedWords:
                compared_words: ComparedWords = request.param
                return compared_words

            @pytest.fixture
            def differences(self, compared_words: ComparedWords) -> TextDifferences:
                return find_text_differences(compared_words.current, compared_words.picked, is_same_reading=False)

            def test_should_mark_the_words_that_each_text_lacks_in_runs(
                self, compared_words: ComparedWords, differences: TextDifferences
            ) -> None:
                assert (
                    differences.is_marked,
                    list_run_words(compared_words.current, differences.current_runs),
                    list_run_words(compared_words.picked, differences.picked_runs),
                ) == (True, compared_words.current_runs, compared_words.picked_runs)

        class TestWhenTwoOrdinaryReadingsOfAPageDifferByAWordAndAParagraph:
            @pytest.fixture
            def differences(self) -> TextDifferences:
                return find_text_differences(
                    revised_page(1200, 1042, None)["markdown"].split(),
                    canned_page(1200, 1042, None)["markdown"].split(),
                    is_same_reading=False,
                )

            def test_should_mark_them_within_the_default_bounds(self, differences: TextDifferences) -> None:
                assert (differences.is_marked, len(differences.current_runs), len(differences.picked_runs)) == (
                    True,
                    2,
                    1,
                )

        class TestWhenTheReadingIsComparedWithItself:
            @pytest.fixture
            def differences(self) -> TextDifferences:
                words = [REPEATED_WORD] * (MAX_COMPARED_WORDS + 1)
                return find_text_differences(words, words, is_same_reading=True)

            def test_should_mark_nothing_without_running_a_diff_even_over_the_word_bound(
                self, differences: TextDifferences
            ) -> None:
                assert differences == TextDifferences(is_marked=True, current_runs=(), picked_runs=())

        class TestWhenEachTextHoldsAsManyWordsAsTheBound:
            @pytest.fixture
            def differences(self) -> TextDifferences:
                current = [f"w{index}" for index in range(MAX_COMPARED_WORDS)]
                picked = [*current[:-1], "changed"]
                return find_text_differences(
                    current, picked, is_same_reading=False, max_diff_steps=UNBOUNDED_DIFF_STEPS
                )

            def test_should_mark_them(self, differences: TextDifferences) -> None:
                assert differences.is_marked is True

        class TestWhenATextHoldsOneWordMoreThanTheBound:
            @pytest.fixture
            def differences(self) -> TextDifferences:
                current = [f"w{index}" for index in range(MAX_COMPARED_WORDS)]
                picked = [*current, "added"]
                return find_text_differences(
                    current, picked, is_same_reading=False, max_diff_steps=UNBOUNDED_DIFF_STEPS
                )

            def test_should_mark_nothing_so_that_no_page_that_long_is_compared_word_by_word(
                self, differences: TextDifferences
            ) -> None:
                assert differences == TextDifferences(is_marked=False, current_runs=(), picked_runs=())

        class TestWhenTheRunBudgetCoversTheFirstSearchForTheLongestMatchOnly:
            @pytest.fixture
            def differences(self) -> TextDifferences:
                current, picked = TEXTS_THAT_NEED_SEVERAL_SEARCHES
                return find_text_differences(
                    current, picked, is_same_reading=False, max_diff_steps=DIFF_STEPS_OF_THE_FIRST_SEARCH_ONLY
                )

            def test_should_mark_nothing_since_each_search_is_charged_before_it_runs(
                self, differences: TextDifferences
            ) -> None:
                assert differences.is_marked is False

        class TestWhenTheTextsAreAStaircaseOfSingleWordMatches:
            @pytest.fixture(scope="class")
            @classmethod
            def comparison(cls) -> Comparison:
                current, picked = build_staircase()
                differences = find_text_differences(
                    current, picked, is_same_reading=False, max_word_count=UNBOUNDED_WORD_COUNT
                )
                return Comparison(current, picked, differences)

            def test_should_be_texts_that_the_default_word_bound_lets_through(self, comparison: Comparison) -> None:
                assert (len(comparison.current), len(comparison.picked)) == (MAX_COMPARED_WORDS, MAX_COMPARED_WORDS)

            def test_should_pair_their_shared_words_752_000_times_which_an_up_front_bound_on_that_sum_lets_through(
                self, comparison: Comparison
            ) -> None:
                assert sum_shared_words(comparison.current, comparison.picked) == 752_000

            def test_should_mark_nothing_where_the_unbounded_diff_would_take_minutes_to_mark_them(
                self, comparison: Comparison
            ) -> None:
                assert comparison.differences.is_marked is False

    class TestTheShortenRunFunction:
        @pytest.fixture(
            params=[
                RunToShorten([NINE_LETTER_WORD] * 16, 0, 16, ChangedRun(0, 16, 16, 0)),
                RunToShorten(["x" * 160], 0, 1, ChangedRun(0, 1, 1, 0)),
                RunToShorten([NINE_LETTER_WORD] * 20, 0, 20, ChangedRun(0, 20, 4, 159)),
                RunToShorten(["x" * 50] + [NINE_LETTER_WORD] * 15, 0, 16, ChangedRun(0, 16, 1, 149)),
                RunToShorten(["kept", *[NINE_LETTER_WORD] * 20, "kept"], 1, 21, ChangedRun(1, 21, 5, 159)),
            ],
            ids=[
                "a-run-of-up-to-160-characters-is-shown-whole",
                "a-single-word-of-160-characters-is-shown-whole",
                "a-longer-run-shows-its-first-words-within-40-characters-and-counts-the-rest",
                "a-longer-run-shows-its-first-word-even-over-40-characters",
                "a-run-within-a-text-is-shortened-from-its-own-start",
            ],
        )
        def run_to_shorten(self, request: pytest.FixtureRequest) -> RunToShorten:
            run_to_shorten: RunToShorten = request.param
            return run_to_shorten

        @pytest.fixture
        def run(self, run_to_shorten: RunToShorten) -> ChangedRun:
            return shorten_run(run_to_shorten.words, run_to_shorten.start, run_to_shorten.end)

        def test_should_show_its_first_words_and_count_the_characters_of_the_hidden_ones_joined_by_spaces(
            self, run_to_shorten: RunToShorten, run: ChangedRun
        ) -> None:
            assert run == run_to_shorten.shortened
