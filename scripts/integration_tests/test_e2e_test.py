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

from fake_library_api import Publication, start_fake_library_api
from installation_support import InstallationTestCase, ScriptRun, make_installation, start_fake_api

PAGE_COUNT = 2
#: A page's Markdown, raw OCR result, scan and illustration, as fake_library_api.py writes them.
FILES_PER_PAGE = 4
STORE_CHECK = f"{PAGE_COUNT * FILES_PER_PAGE} per-page files and illustrations are hard links into "


@dataclass(frozen=True)
class RefusedApiUrl:
    url_template: str
    refusal: str


def run_end_to_end_test(test_case: type[InstallationTestCase], publish_markdown: Publication) -> ScriptRun:
    """The end-to-end test's run on a development stack of its own installation, whose fake api publishes each
    page's Markdown with `publish_markdown`."""
    installation = make_installation(test_case)
    (installation.worktree / ".env").write_text(installation.build_development_env())
    token_file = installation.development_data / "state" / "token"
    token_file.parent.mkdir(parents=True)
    token_file.write_text("development-token\n")
    library = installation.development_data / "library"
    library.mkdir()
    fake_api = start_fake_library_api(test_case, library, "development-token", publish_markdown)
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
        cls.end_to_end_run = run_end_to_end_test(cls, os.link)

    def test_should_pass(self) -> None:
        self.assertEqual((self.end_to_end_run.returncode, list_failed_checks(self.end_to_end_run)), (0, []))

    def test_should_count_the_files_it_found_linked_so_that_an_empty_document_never_passes(self) -> None:
        self.assertIn(f"  ok    {STORE_CHECK}", self.end_to_end_run.stdout)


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
            row: run_end_to_end_test(cls, publish_markdown)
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
