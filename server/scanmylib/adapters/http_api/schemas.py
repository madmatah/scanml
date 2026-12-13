"""Request bodies (JSON) of the API."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ...domain.documents import MAX_AUTHOR_LENGTH, MAX_NOTES_LENGTH, MAX_TITLE_LENGTH
from ...domain.pages import MAX_PAGE_NUMBER, MIN_PAGE_NUMBER
from ...domain.readings import MAX_IDENTIFIER_LENGTH, EngineIdentity
from ...domain.records import UNCHANGED, DocumentChanges, PageChanges
from ...domain.text import UUID_PATTERN, multi_line, single_line


class SessionBody(BaseModel):
    token: str = Field(max_length=512)


class DocumentBody(BaseModel):
    """Body of PUT (title required on creation) and PATCH /api/documents/{id}."""

    model_config = ConfigDict(extra="ignore")

    title: str | None = Field(None, max_length=MAX_TITLE_LENGTH)
    author: str | None = Field(None, max_length=MAX_AUTHOR_LENGTH)
    kind: Literal["book", "document"] | None = None
    notes: str | None = Field(None, max_length=MAX_NOTES_LENGTH)
    unwarp: bool | None = None

    def changes(self) -> DocumentChanges:
        return DocumentChanges(
            title=None if self.title is None else single_line(self.title),
            author=None if self.author is None else single_line(self.author),
            kind=self.kind,
            notes=None if self.notes is None else multi_line(self.notes),
            unwarp=self.unwarp,
        )


class PagePatchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    manual_number: int | None = Field(None, ge=MIN_PAGE_NUMBER, le=MAX_PAGE_NUMBER)
    excluded: bool | None = None
    rotation: Literal[0, 90, 180, 270] | None = None

    def changes(self) -> PageChanges:
        return PageChanges(
            # An explicit null clears the manual number; an absent field keeps it.
            manual_number=self.manual_number if "manual_number" in self.model_fields_set else UNCHANGED,
            excluded=self.excluded,
            rotation=self.rotation,
        )


class PageOrderBody(BaseModel):
    """Body of PUT /api/documents/{id}/order: the pages of the reading order, in the wanted order."""

    model_config = ConfigDict(extra="ignore")

    page_ids: list[Annotated[str, Field(pattern=f"^{UUID_PATTERN}$")]] = Field(max_length=10_000)


class ReadingChoiceBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reading_id: str = Field(pattern=f"^{UUID_PATTERN}$")


class EngineIdentityBody(BaseModel):
    """Each part is required, null included, so that a client names the whole identity it saw."""

    model_config = ConfigDict(extra="ignore")

    name: str | None = Field(max_length=MAX_IDENTIFIER_LENGTH)
    model: str | None = Field(max_length=MAX_IDENTIFIER_LENGTH)
    pipeline_version: str | None = Field(max_length=MAX_IDENTIFIER_LENGTH)

    def identity(self) -> EngineIdentity:
        return EngineIdentity(name=self.name, model=self.model, pipeline_version=self.pipeline_version)


class DocumentRereadBody(BaseModel):
    """Body of POST /api/documents/{id}/reread: the engine the owner saw, which the re-read is to read with."""

    model_config = ConfigDict(extra="ignore")

    engine: EngineIdentityBody
    include_kept: bool = False


class DocumentRereadActionBody(BaseModel):
    """Body of POST /api/documents/{id}/reread/pause, /resume and /cancel: the re-read the owner saw, which the action
    is to act on."""

    model_config = ConfigDict(extra="ignore")

    reread_id: int = Field(ge=1)
