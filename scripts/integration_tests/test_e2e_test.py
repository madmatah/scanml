"""The end-to-end test (scripts/e2e_test.py), which acts like the phone, in a throwaway installation
(installation_support.py): against production's fake api, which it refuses, and against a development stack's fake
api, which writes the library of the pages it receives (fake_library_api.py).

Needs git, bash and the docker CLI with its compose plugin. Standard library only:
    python3 -m unittest discover -s scripts/integration_tests -p 'test_e2e_test.py'
"""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import ClassVar

from fake_library_api import (
    FOLDER_OUTSIDE_THE_LIBRARY_NAME,
    NAME_OF_THE_FILE_OF_SOMEONE_ELSE,
    TEXT_OF_A_MARKDOWN_FILE_OUTSIDE_THE_LIBRARY,
    FakeLibrary,
    FolderArrangement,
    Publication,
    Republication,
    keep_only_its_own_files,
    leave_missing_names_missing,
    leave_out_the_first_page,
    leave_out_the_page_of_the_first_file,
    link_another_name_of_the_library_to_the_folder,
    link_pages_folder_out_of_the_document,
    link_the_name_of_the_file_of_someone_else_out_of_the_document,
    report_slug_of_a_link_to_the_folder,
    report_slug_through_its_parent,
    start_fake_library_api,
    swap_folder_for_a_link_out_of_the_library,
    swap_pages_folder_for_a_link_out_of_the_library,
)
from installation_support import Installation, InstallationTestCase, ScriptRun, make_installation, start_fake_api

PAGE_COUNT = 2
#: A page's Markdown, raw OCR result, scan and illustration, as fake_library_api.py writes them.
FILES_PER_PAGE = 4
#: A page's Markdown, raw OCR result and illustration: the files of its one reading.
FILES_PER_READING = 3
STORE_CHECK = f"{PAGE_COUNT * FILES_PER_PAGE} per-page files and illustrations are hard links into "
PUT_BACK_CHECK = "the per-page file deleted from the output is back as a hard link into the store "
ASSEMBLED_PAGES_CHECK = f"document.md holds the same {PAGE_COUNT} pages with their text"
ASSEMBLED_PAGES_WITHOUT_THE_FIRST_FILE_S_CHECK = f"document.md holds the same {PAGE_COUNT - 1} pages with their text"
FILE_OF_SOMEONE_ELSE_CHECK = "the file of someone else is still in the document's folder "
FOLDER_OF_THE_LIBRARY_CHECK = "the slug names a folder of the library, where the test may write and delete "
PAGES_FOLDER_CHECK = "the per-page Markdown files are in a folder of the document, which is no symbolic link "
FREE_NAME_CHECK = "the name of the file that the test puts in the document's folder is free "
BOOK_FILE_PAGES_CHECK = f"book.json names the {PAGE_COUNT} pages that the API gives, in its order "
BOOK_FILE_READINGS_CHECK = (
    f"{PAGE_COUNT * FILES_PER_READING} files of the current readings of {PAGE_COUNT} pages are in the store at the size"
    " and the SHA-256 that book.json gives "
)


@dataclass(frozen=True)
class RefusedApiUrl:
    url_template: str
    refusal: str


def run_end_to_end_test(test_case: type[InstallationTestCase], fake_library: FakeLibrary) -> ScriptRun:
    return run_end_to_end_test_in(make_installation(test_case), test_case, fake_library)


def run_end_to_end_test_in(
    installation: Installation, test_case: type[InstallationTestCase], fake_library: FakeLibrary
) -> ScriptRun:
    (installation.worktree / ".env").write_text(installation.build_development_env())
    token_file = installation.development_data / "state" / "token"
    token_file.parent.mkdir(parents=True)
    token_file.write_text("development-token\n")
    library = installation.development_data / "library"
    library.mkdir()
    fake_api = start_fake_library_api(test_case, library, "development-token", fake_library)
    images = [installation.directory / f"page-{page_number}.jpg" for page_number in range(1, PAGE_COUNT + 1)]
    for image in images:
        image.write_bytes(b"jpeg")
    return installation.run_script(installation.worktree, "e2e_test.py", *map(str, images), "--api", fake_api.url)


def list_failed_checks(end_to_end_run: ScriptRun) -> list[str]:
    return [line for line in end_to_end_run.stdout.splitlines() if line.startswith("  FAIL  ")]


class WhenTheApiUrlMayReachProduction(InstallationTestCase):
    refused_api_urls: ClassVar[Mapping[str, RefusedApiUrl]] = MappingProxyType(
        {
            "production's port with a query": RefusedApiUrl(
                "http://127.0.0.1:{production_port}?x", "is production's port"
            ),
            "production's port with a fragment": RefusedApiUrl(
                "http://127.0.0.1:{production_port}#x", "is production's port"
            ),
            "production's port with a leading zero": RefusedApiUrl(
                "http://localhost:0{production_port}/", "is production's port"
            ),
            "production's default port": RefusedApiUrl("http://127.0.0.1:8765", "is production's port"),
            "no port": RefusedApiUrl("http://127.0.0.1", "no explicit port"),
            "a port out of range": RefusedApiUrl("http://127.0.0.1:99999", "cannot tell the port"),
            "another scheme": RefusedApiUrl("ftp://127.0.0.1:8770", "expected http://HOST:PORT"),
        }
    )
    end_to_end_runs: ClassVar[dict[str, ScriptRun]]
    production_request_count: ClassVar[int]

    @classmethod
    def setUpClass(cls) -> None:
        installation = make_installation(cls)
        port = installation.production_api_port
        production_api = start_fake_api(cls, port)
        (installation.worktree / ".env").write_text(installation.build_development_env())
        image = installation.directory / "page.jpg"
        image.write_bytes(b"jpeg")
        cls.end_to_end_runs = {}
        for row, refused_api_url in cls.refused_api_urls.items():
            api_url = refused_api_url.url_template.format(production_port=port)
            completed = subprocess.run(
                ["python3", str(installation.worktree / "scripts" / "e2e_test.py"), str(image), "--api", api_url],
                cwd=installation.worktree,
                capture_output=True,
                text=True,
                timeout=60,
                env=installation.build_environment(),
                check=False,
            )
            cls.end_to_end_runs[row] = ScriptRun(completed.returncode, completed.stdout, completed.stderr)
        cls.production_request_count = production_api.request_count

    def test_should_refuse_to_write_a_test_document_into_production_and_say_why(self) -> None:
        self.assertEqual(sorted(self.end_to_end_runs), sorted(self.refused_api_urls))
        for row, end_to_end_run in self.end_to_end_runs.items():
            with self.subTest(row):
                self.assertNotEqual(end_to_end_run.returncode, 0)
                self.assertIn("refusing to write a test document into production", end_to_end_run.stderr)
                self.assertIn(self.refused_api_urls[row].refusal, end_to_end_run.stderr)

    def test_should_send_no_request_to_production_s_api(self) -> None:
        self.assertEqual(self.production_request_count, 0)


class WhenEachFileOfAPageIsAHardLinkIntoTheStore(InstallationTestCase):
    end_to_end_run: ClassVar[ScriptRun]

    @classmethod
    def setUpClass(cls) -> None:
        cls.end_to_end_run = run_end_to_end_test(cls, FakeLibrary())

    def test_should_pass(self) -> None:
        self.assertEqual((self.end_to_end_run.returncode, list_failed_checks(self.end_to_end_run)), (0, []))

    def test_should_count_the_files_it_found_linked_so_that_an_empty_document_never_passes(self) -> None:
        self.assertIn(f"  ok    {STORE_CHECK}", self.end_to_end_run.stdout)


class WhenTheBookJsonOfTheDocumentNamesItsPagesAndTheFilesOfTheirCurrentReadings(InstallationTestCase):
    end_to_end_run: ClassVar[ScriptRun]

    @classmethod
    def setUpClass(cls) -> None:
        cls.end_to_end_run = run_end_to_end_test(cls, FakeLibrary())

    def test_should_pass(self) -> None:
        self.assertEqual((self.end_to_end_run.returncode, list_failed_checks(self.end_to_end_run)), (0, []))

    def test_should_count_the_pages_it_found_in_the_api_s_order_so_that_an_empty_book_never_passes(self) -> None:
        self.assertIn(f"  ok    {BOOK_FILE_PAGES_CHECK}", self.end_to_end_run.stdout)

    def test_should_count_the_files_it_found_in_the_store_so_that_a_book_without_readings_never_passes(self) -> None:
        self.assertIn(f"  ok    {BOOK_FILE_READINGS_CHECK}", self.end_to_end_run.stdout)


class WhenTheBookJsonOfTheDocumentLacksAPage(InstallationTestCase):
    end_to_end_run: ClassVar[ScriptRun]

    @classmethod
    def setUpClass(cls) -> None:
        cls.end_to_end_run = run_end_to_end_test(cls, FakeLibrary(select_described_page_ids=leave_out_the_first_page))

    def test_should_fail_on_the_pages_of_book_json_alone_so_that_a_rebuild_never_loses_a_page_unseen(self) -> None:
        expected_failure = f"  FAIL  {BOOK_FILE_PAGES_CHECK}"
        started_failures = [check[: len(expected_failure)] for check in list_failed_checks(self.end_to_end_run)]
        self.assertEqual((self.end_to_end_run.returncode, started_failures), (1, [expected_failure]))


class WhenAChangeOfTheDocumentPutsADeletedFileBackAndLeavesTheFileOfSomeoneElse(InstallationTestCase):
    end_to_end_run: ClassVar[ScriptRun]

    @classmethod
    def setUpClass(cls) -> None:
        cls.end_to_end_run = run_end_to_end_test(cls, FakeLibrary())

    def test_should_pass(self) -> None:
        self.assertEqual((self.end_to_end_run.returncode, list_failed_checks(self.end_to_end_run)), (0, []))

    def test_should_find_the_deleted_file_back_as_a_hard_link_into_the_store(self) -> None:
        self.assertIn(f"  ok    {PUT_BACK_CHECK}", self.end_to_end_run.stdout)

    def test_should_count_the_pages_of_document_md_so_that_an_empty_one_never_passes(self) -> None:
        self.assertIn(f"  ok    {ASSEMBLED_PAGES_CHECK}", self.end_to_end_run.stdout)

    def test_should_find_the_file_of_someone_else_still_there(self) -> None:
        self.assertIn(f"  ok    {FILE_OF_SOMEONE_ELSE_CHECK}", self.end_to_end_run.stdout)


class WhenDocumentMdLeavesOutThePageOfTheFirstPerPageFileAsItDoesADuplicate(InstallationTestCase):
    end_to_end_run: ClassVar[ScriptRun]

    @classmethod
    def setUpClass(cls) -> None:
        cls.end_to_end_run = run_end_to_end_test(
            cls, FakeLibrary(select_assembled_keys=leave_out_the_page_of_the_first_file)
        )

    def test_should_pass_since_it_deletes_the_file_of_a_page_that_document_md_holds(self) -> None:
        self.assertEqual((self.end_to_end_run.returncode, list_failed_checks(self.end_to_end_run)), (0, []))

    def test_should_count_the_pages_that_document_md_holds(self) -> None:
        self.assertIn(f"  ok    {ASSEMBLED_PAGES_WITHOUT_THE_FIRST_FILE_S_CHECK}", self.end_to_end_run.stdout)


@dataclass(frozen=True)
class BrokenOutput:
    republish: Republication
    failed_check: str


class WhenAChangeOfTheDocumentBreaksTheOutput(InstallationTestCase):
    broken_outputs: ClassVar[Mapping[str, BrokenOutput]] = MappingProxyType(
        {
            "the deleted file is not put back": BrokenOutput(leave_missing_names_missing, PUT_BACK_CHECK),
            "the file of someone else is removed": BrokenOutput(keep_only_its_own_files, FILE_OF_SOMEONE_ELSE_CHECK),
        }
    )
    end_to_end_runs: ClassVar[dict[str, ScriptRun]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.end_to_end_runs = {
            row: run_end_to_end_test(cls, FakeLibrary(republish=broken_output.republish))
            for row, broken_output in cls.broken_outputs.items()
        }

    def test_should_fail_since_the_output_is_no_longer_what_the_store_gives_or_lost_what_the_api_did_not_write(
        self,
    ) -> None:
        self.assertEqual(sorted(self.end_to_end_runs), sorted(self.broken_outputs))
        for row, end_to_end_run in self.end_to_end_runs.items():
            with self.subTest(row):
                self.assertEqual(end_to_end_run.returncode, 1)

    def test_should_name_the_check_that_the_output_fails_and_fail_no_other(self) -> None:
        self.assertEqual(sorted(self.end_to_end_runs), sorted(self.broken_outputs))
        for row, end_to_end_run in self.end_to_end_runs.items():
            with self.subTest(row):
                expected_failure = f"  FAIL  {self.broken_outputs[row].failed_check}"
                started_failures = [check[: len(expected_failure)] for check in list_failed_checks(end_to_end_run)]
                self.assertEqual(started_failures, [expected_failure])


class WhenTheSlugOfTheDocumentNamesNoFolderOfTheLibrary(InstallationTestCase):
    end_to_end_run: ClassVar[ScriptRun]

    @classmethod
    def setUpClass(cls) -> None:
        cls.end_to_end_run = run_end_to_end_test(cls, FakeLibrary(report_slug=report_slug_through_its_parent))

    def test_should_fail_on_the_slug_alone_though_it_leads_to_the_folder_of_the_document(self) -> None:
        expected_failure = f"  FAIL  {FOLDER_OF_THE_LIBRARY_CHECK}"
        started_failures = [check[: len(expected_failure)] for check in list_failed_checks(self.end_to_end_run)]
        self.assertEqual((self.end_to_end_run.returncode, started_failures), (1, [expected_failure]))

    def test_should_go_no_further_so_that_it_writes_and_deletes_nothing_under_that_folder(self) -> None:
        self.assertNotIn(PUT_BACK_CHECK, self.end_to_end_run.stdout)


@dataclass(frozen=True)
class LinkedOutput:
    fake_library: FakeLibrary
    failed_check: str


class WhenASymbolicLinkStandsWhereItWouldWriteOrDelete(InstallationTestCase):
    linked_outputs: ClassVar[Mapping[str, LinkedOutput]] = MappingProxyType(
        {
            "the slug names a link to the document's folder": LinkedOutput(
                FakeLibrary(
                    report_slug=report_slug_of_a_link_to_the_folder,
                    arrange_folder=link_another_name_of_the_library_to_the_folder,
                ),
                FOLDER_OF_THE_LIBRARY_CHECK,
            ),
            "the folder of the per-page Markdown files is a link out of the document": LinkedOutput(
                FakeLibrary(arrange_folder=link_pages_folder_out_of_the_document), PAGES_FOLDER_CHECK
            ),
            "a link out of the document stands at the name of the file it puts": LinkedOutput(
                FakeLibrary(arrange_folder=link_the_name_of_the_file_of_someone_else_out_of_the_document),
                FREE_NAME_CHECK,
            ),
        }
    )
    end_to_end_runs: ClassVar[dict[str, ScriptRun]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.end_to_end_runs = {
            row: run_end_to_end_test(cls, linked_output.fake_library)
            for row, linked_output in cls.linked_outputs.items()
        }

    def test_should_fail_on_the_link_alone(self) -> None:
        self.assertEqual(sorted(self.end_to_end_runs), sorted(self.linked_outputs))
        for row, end_to_end_run in self.end_to_end_runs.items():
            with self.subTest(row):
                expected_failure = f"  FAIL  {self.linked_outputs[row].failed_check}"
                started_failures = [check[: len(expected_failure)] for check in list_failed_checks(end_to_end_run)]
                self.assertEqual((end_to_end_run.returncode, started_failures), (1, [expected_failure]))

    def test_should_go_no_further_so_that_it_writes_and_deletes_nothing_where_the_link_leads(self) -> None:
        self.assertEqual(sorted(self.end_to_end_runs), sorted(self.linked_outputs))
        for row, end_to_end_run in self.end_to_end_runs.items():
            with self.subTest(row):
                self.assertNotIn(PUT_BACK_CHECK, end_to_end_run.stdout)


@dataclass(frozen=True)
class RunOnASwappedFolder:
    end_to_end_run: ScriptRun
    texts_of_the_files_outside_the_library: Mapping[str, str]


class WhenASymbolicLinkOutOfTheLibraryTakesThePlaceOfAFolderOnceItLookedAtIt(InstallationTestCase):
    folder_swaps: ClassVar[Mapping[str, FolderArrangement]] = MappingProxyType(
        {
            "the document's folder": swap_folder_for_a_link_out_of_the_library,
            "the folder of the per-page Markdown files": swap_pages_folder_for_a_link_out_of_the_library,
        }
    )
    runs_on_a_swapped_folder: ClassVar[dict[str, RunOnASwappedFolder]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.runs_on_a_swapped_folder = {}
        for row, swap_folder in cls.folder_swaps.items():
            installation = make_installation(cls)
            end_to_end_run = run_end_to_end_test_in(
                installation, cls, FakeLibrary(rearrange_folder_while_its_markdown_is_read=swap_folder)
            )
            folder_outside_the_library = installation.development_data / FOLDER_OUTSIDE_THE_LIBRARY_NAME
            cls.runs_on_a_swapped_folder[row] = RunOnASwappedFolder(
                end_to_end_run,
                {path.name: path.read_text() for path in folder_outside_the_library.rglob("*") if path.is_file()},
            )

    def test_should_put_no_file_and_delete_none_where_the_link_leads_outside_the_library(self) -> None:
        self.assertEqual(sorted(self.runs_on_a_swapped_folder), sorted(self.folder_swaps))
        for row, run_on_a_swapped_folder in self.runs_on_a_swapped_folder.items():
            with self.subTest(row):
                texts = run_on_a_swapped_folder.texts_of_the_files_outside_the_library
                has_the_file_it_puts = NAME_OF_THE_FILE_OF_SOMEONE_ELSE in texts
                untouched_per_page_markdown_file_count = len(
                    [
                        name
                        for name, text in texts.items()
                        if name != "document.md" and text == TEXT_OF_A_MARKDOWN_FILE_OUTSIDE_THE_LIBRARY
                    ]
                )
                self.assertEqual((has_the_file_it_puts, untouched_per_page_markdown_file_count), (False, PAGE_COUNT))

    def test_should_fail_since_the_deleted_file_is_not_back_in_the_folder_that_it_looked_at(self) -> None:
        self.assertEqual(sorted(self.runs_on_a_swapped_folder), sorted(self.folder_swaps))
        for row, run_on_a_swapped_folder in self.runs_on_a_swapped_folder.items():
            with self.subTest(row):
                end_to_end_run = run_on_a_swapped_folder.end_to_end_run
                expected_failure = f"  FAIL  {PUT_BACK_CHECK}"
                started_failures = [check[: len(expected_failure)] for check in list_failed_checks(end_to_end_run)]
                self.assertEqual((end_to_end_run.returncode, started_failures), (1, [expected_failure]))


class WhenAPageSMarkdownIsNotAHardLinkIntoTheStore(InstallationTestCase):
    unlinked_publications: ClassVar[Mapping[str, Publication]] = MappingProxyType(
        {
            "a copy of the store's file": shutil.copyfile,
            "a symbolic link to the store's file": os.symlink,
        }
    )
    end_to_end_runs: ClassVar[dict[str, ScriptRun]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.end_to_end_runs = {
            row: run_end_to_end_test(cls, FakeLibrary(publish_markdown=publish_markdown))
            for row, publish_markdown in cls.unlinked_publications.items()
        }

    def test_should_fail_since_the_store_no_longer_holds_what_the_document_shows(self) -> None:
        self.assertEqual(sorted(self.end_to_end_runs), sorted(self.unlinked_publications))
        for row, end_to_end_run in self.end_to_end_runs.items():
            with self.subTest(row):
                self.assertEqual(end_to_end_run.returncode, 1)

    def test_should_name_each_markdown_and_fail_no_other_check(self) -> None:
        self.assertEqual(sorted(self.end_to_end_runs), sorted(self.unlinked_publications))
        for row, end_to_end_run in self.end_to_end_runs.items():
            with self.subTest(row):
                failed_checks = "\n".join(list_failed_checks(end_to_end_run))
                self.assertRegex(
                    failed_checks,
                    rf"\A  FAIL  {STORE_CHECK}\S+ \(not links: \['pages/[^']+\.md', 'pages/[^']+\.md'\]\)\Z",
                )


if __name__ == "__main__":
    unittest.main()
