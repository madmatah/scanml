"""The differences between two readings of a page, word by word: the words of each text that the other lacks, in runs,
a long run shortened to its first words, and a cost that stays bounded whatever the texts hold, since the diff runs
where nothing can stop it once started."""

from __future__ import annotations

import itertools
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import Match, SequenceMatcher

#: Above this many words on either side, nothing is marked: a dense page runs to about 2,000.
MAX_COMPARED_WORDS = 5_000
#: The steps that the diff may take, charged before each search for the longest match, about a second or two of work.
MAX_DIFF_STEPS = 20_000_000
#: The longest run of changed words, joined by single spaces, that is shown whole.
LONGEST_RUN_SHOWN_WHOLE_CHARACTERS = 160
#: The characters that the first words of a shortened run may take, joined by single spaces.
SHORTENED_RUN_SHOWN_CHARACTERS = 40


@dataclass(frozen=True)
class ChangedRun:
    """Words `start` to `end` (excluded) of a text, which the other text lacks: those from `shown_end` on are hidden,
    and `hidden_character_count` counts their characters, joined by single spaces."""

    start: int
    end: int
    shown_end: int
    hidden_character_count: int


@dataclass(frozen=True)
class TextDifferences:
    is_marked: bool
    current_runs: tuple[ChangedRun, ...]
    picked_runs: tuple[ChangedRun, ...]


_UNMARKED = TextDifferences(is_marked=False, current_runs=(), picked_runs=())
_NO_DIFFERENCES = TextDifferences(is_marked=True, current_runs=(), picked_runs=())


class _DiffBudgetExceeded(RuntimeError):
    pass


class _ChargedMatcher(SequenceMatcher[str]):
    """A matcher that charges each search for the longest match an upper bound on the steps it takes, and refuses the
    search that would pass its budget.

    CPython 3.12's `get_matching_blocks` calls `find_longest_match` through `self` once for each range it works on.
    That search runs over each word of its range of `a`, then over every position of that word in `b`, those before
    its range of `b` included: so (ahi − alo), plus the sum over that range of each word's count in `b`, bounds it.
    One matcher serves one comparison: the prefix sums hold for the texts it was built with.
    """

    def __init__(self, current_words: Sequence[str], picked_words: Sequence[str], max_steps: int) -> None:
        super().__init__(None, current_words, picked_words, autojunk=False)
        self._max_steps = max_steps
        self._spent_steps = 0
        self._current_word_count = len(current_words)
        picked_counts = Counter(picked_words)
        self._counts_in_b_before = list(
            itertools.accumulate((picked_counts[word] for word in current_words), initial=0)
        )

    def find_longest_match(self, alo: int = 0, ahi: int | None = None, blo: int = 0, bhi: int | None = None) -> Match:
        a_end = self._current_word_count if ahi is None else ahi
        charge = (a_end - alo) + self._counts_in_b_before[a_end] - self._counts_in_b_before[alo]
        if self._spent_steps + charge > self._max_steps:
            raise _DiffBudgetExceeded
        self._spent_steps += charge
        return super().find_longest_match(alo, a_end, blo, bhi)


def find_text_differences(
    current_words: Sequence[str],
    picked_words: Sequence[str],
    *,
    is_same_reading: bool,
    max_word_count: int = MAX_COMPARED_WORDS,
    max_diff_steps: int = MAX_DIFF_STEPS,
) -> TextDifferences:
    if is_same_reading:
        return _NO_DIFFERENCES
    if max(len(current_words), len(picked_words)) > max_word_count:
        return _UNMARKED
    matcher = _ChargedMatcher(current_words, picked_words, max_diff_steps)
    try:
        opcodes = matcher.get_opcodes()
    except _DiffBudgetExceeded:
        return _UNMARKED
    return TextDifferences(
        is_marked=True,
        current_runs=tuple(
            shorten_run(current_words, current_start, current_end)
            for tag, current_start, current_end, _, _ in opcodes
            if tag in {"replace", "delete"}
        ),
        picked_runs=tuple(
            shorten_run(picked_words, picked_start, picked_end)
            for tag, _, _, picked_start, picked_end in opcodes
            if tag in {"replace", "insert"}
        ),
    )


def shorten_run(words: Sequence[str], start: int, end: int) -> ChangedRun:
    if _measure_joined(words[start:end]) <= LONGEST_RUN_SHOWN_WHOLE_CHARACTERS:
        return ChangedRun(start=start, end=end, shown_end=end, hidden_character_count=0)
    shown_end = start + 1
    shown_characters = len(words[start])
    while shown_end < end and shown_characters + 1 + len(words[shown_end]) <= SHORTENED_RUN_SHOWN_CHARACTERS:
        shown_characters += 1 + len(words[shown_end])
        shown_end += 1
    return ChangedRun(
        start=start, end=end, shown_end=shown_end, hidden_character_count=_measure_joined(words[shown_end:end])
    )


def _measure_joined(words: Sequence[str]) -> int:
    return sum(len(word) for word in words) + max(len(words) - 1, 0)
