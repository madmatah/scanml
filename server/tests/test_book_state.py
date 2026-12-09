"""The state of a book (domain/book_state.py): the rule that leaves out of a rebuild a book whose identifiers another
book holds."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from sample_books import (
    ADOPTED_READING_ID,
    DOCUMENT_ID,
    FAILED_PAGE_ID,
    LATER_READING_ID,
    READ_PAGE_ID,
    VERSION_1_BOOK,
    relabel_book,
)
from scanmylib.domain.book_state import BookConflict, BookState, BooksToRestore, leave_out_books_in_conflict

SECOND_DOCUMENT_ID = "0b000000-0000-4000-8000-000000000000"
THIRD_DOCUMENT_ID = "0c000000-0000-4000-8000-000000000000"
FIRST_SLUG = VERSION_1_BOOK.document.slug
SECOND_SLUG = "sample-atlas"
THIRD_SLUG = "sample-almanac"
SECOND_BOOK_S_OWN_IDS = {
    DOCUMENT_ID: SECOND_DOCUMENT_ID,
    READ_PAGE_ID: "1c000000-0000-4000-8000-000000000000",
    FAILED_PAGE_ID: "1d000000-0000-4000-8000-000000000000",
    ADOPTED_READING_ID: "4c000000-0000-4000-8000-000000000000",
    LATER_READING_ID: "4d000000-0000-4000-8000-000000000000",
}
THIRD_BOOK_S_OWN_IDS = {
    DOCUMENT_ID: THIRD_DOCUMENT_ID,
    READ_PAGE_ID: "1e000000-0000-4000-8000-000000000000",
    FAILED_PAGE_ID: "1f000000-0000-4000-8000-000000000000",
    ADOPTED_READING_ID: "4e000000-0000-4000-8000-000000000000",
    LATER_READING_ID: "4f000000-0000-4000-8000-000000000000",
}
SECOND_BOOK = relabel_book(VERSION_1_BOOK, SECOND_BOOK_S_OWN_IDS, SECOND_SLUG)


@dataclass(frozen=True)
class SecondBookInConflict:
    description: str
    book: BookState
    conflict: BookConflict


SECOND_BOOKS_IN_CONFLICT = (
    SecondBookInConflict(
        "a book that holds the first book's slug",
        relabel_book(VERSION_1_BOOK, SECOND_BOOK_S_OWN_IDS, FIRST_SLUG),
        BookConflict(SECOND_DOCUMENT_ID, "slug", FIRST_SLUG, DOCUMENT_ID),
    ),
    SecondBookInConflict(
        "a book that holds one of the first book's page ids",
        relabel_book(VERSION_1_BOOK, {**SECOND_BOOK_S_OWN_IDS, FAILED_PAGE_ID: FAILED_PAGE_ID}, SECOND_SLUG),
        BookConflict(SECOND_DOCUMENT_ID, "page id", FAILED_PAGE_ID, DOCUMENT_ID),
    ),
    SecondBookInConflict(
        "a book that holds one of the first book's reading ids",
        relabel_book(VERSION_1_BOOK, {**SECOND_BOOK_S_OWN_IDS, LATER_READING_ID: LATER_READING_ID}, SECOND_SLUG),
        BookConflict(SECOND_DOCUMENT_ID, "reading id", LATER_READING_ID, DOCUMENT_ID),
    ),
)


class TestTheBookState:
    class TestTheLeaveOutBooksInConflictFunction:
        class TestWhenNoTwoBooksHoldOneIdentifier:
            @pytest.fixture
            def books_to_restore(self) -> BooksToRestore:
                return leave_out_books_in_conflict((VERSION_1_BOOK, SECOND_BOOK))

            def test_should_take_every_book(self, books_to_restore: BooksToRestore) -> None:
                assert books_to_restore == BooksToRestore((VERSION_1_BOOK, SECOND_BOOK), ())

        class TestWhenALaterBookHoldsAnIdentifierOfAnEarlierOne:
            @pytest.fixture(params=SECOND_BOOKS_IN_CONFLICT, ids=[row.description for row in SECOND_BOOKS_IN_CONFLICT])
            def second_book_in_conflict(self, request: pytest.FixtureRequest) -> SecondBookInConflict:
                row: SecondBookInConflict = request.param
                return row

            @pytest.fixture
            def books_to_restore(self, second_book_in_conflict: SecondBookInConflict) -> BooksToRestore:
                return leave_out_books_in_conflict((VERSION_1_BOOK, second_book_in_conflict.book))

            def test_should_take_the_earlier_book_whole_and_leave_the_later_out_naming_what_they_share(
                self, books_to_restore: BooksToRestore, second_book_in_conflict: SecondBookInConflict
            ) -> None:
                assert books_to_restore == BooksToRestore((VERSION_1_BOOK,), (second_book_in_conflict.conflict,))

        class TestWhenABookSharesAnIdentifierOnlyWithABookLeftOut:
            @pytest.fixture
            def books_to_restore(self) -> BooksToRestore:
                book_left_out = relabel_book(
                    VERSION_1_BOOK, {**SECOND_BOOK_S_OWN_IDS, FAILED_PAGE_ID: FAILED_PAGE_ID}, SECOND_SLUG
                )
                book_sharing_its_slug = relabel_book(VERSION_1_BOOK, THIRD_BOOK_S_OWN_IDS, SECOND_SLUG)
                return leave_out_books_in_conflict((VERSION_1_BOOK, book_left_out, book_sharing_its_slug))

            def test_should_take_it_since_only_a_book_taken_holds_its_identifiers(
                self, books_to_restore: BooksToRestore
            ) -> None:
                assert [book.document.id for book in books_to_restore.books] == [DOCUMENT_ID, THIRD_DOCUMENT_ID]
