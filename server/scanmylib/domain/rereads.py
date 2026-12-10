"""A re-read request's rules: which page is re-read rather than queued for its reading, whether a reading of the OCR
loop updates its document, when a request is made again, and how an attempt at a re-read ends, with the bound of a first
reading's attempts."""

from __future__ import annotations

from dataclasses import dataclass

from .pages import AttemptOutcome, conclude_failed_attempt, conclude_released_attempt
from .records import PageClaim, PageRecord, RereadRequest, RereadState

_REREAD_STATE_OF_ATTEMPT_STATUS = {"queued": RereadState.WAITING, "error": RereadState.FAILED}


@dataclass(frozen=True)
class RereadOutcome:
    state: RereadState
    attempt_count: int
    error: str | None

    @property
    def is_retried(self) -> bool:
        return self.state is RereadState.WAITING


def is_read_again_by_a_reread(page: PageRecord) -> bool:
    return page.status == "done"


def updates_its_document(claim: PageClaim) -> bool:
    return not claim.is_reread


def needs_new_reread_request(request: RereadRequest | None) -> bool:
    return request is None or request.state is RereadState.FAILED


def conclude_failed_reread(previous_attempt_count: int, message: str, *, is_retryable: bool) -> RereadOutcome:
    return _as_reread_outcome(conclude_failed_attempt(previous_attempt_count, message, is_retryable=is_retryable))


def conclude_released_reread(attempt_count: int) -> RereadOutcome:
    return _as_reread_outcome(conclude_released_attempt(attempt_count))


def _as_reread_outcome(outcome: AttemptOutcome) -> RereadOutcome:
    return RereadOutcome(_REREAD_STATE_OF_ATTEMPT_STATUS[outcome.status], outcome.attempt_count, outcome.error)
