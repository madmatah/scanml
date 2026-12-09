"""The api's service (compose.yaml): the time Docker gives the api to stop before it kills it.

Standard library only:
    python3 -m unittest discover -s scripts/tests
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: Room for a copy of the database in progress and the last copy, which the api takes when it stops.
LEAST_STOP_GRACE_SECONDS = 60
DURATION_PATTERN = re.compile(r"(?:(?P<minutes>\d+)m)?(?:(?P<seconds>\d+)s)?")


def read_service_setting(compose_text: str, service: str, setting: str) -> str | None:
    lines = compose_text.splitlines()
    start = lines.index(f"  {service}:")
    for line in lines[start + 1 :]:
        if line.strip() and not line.startswith("    "):
            return None
        match = re.fullmatch(rf"    {re.escape(setting)}: (\S+)", line)
        if match is not None:
            return match[1]
    return None


def measure_duration_seconds(duration: str | None) -> int | None:
    match = DURATION_PATTERN.fullmatch(duration or "")
    if not duration or match is None:
        return None
    return int(match["minutes"] or 0) * 60 + int(match["seconds"] or 0)


class TheStopGracePeriodOfTheApiService(unittest.TestCase):
    def setUp(self) -> None:
        compose_text = (ROOT / "compose.yaml").read_text()
        stop_grace_period = read_service_setting(compose_text, "api", "stop_grace_period")
        self.stop_grace_seconds = measure_duration_seconds(stop_grace_period)

    def test_should_last_a_minute_at_least_so_that_the_last_copy_of_the_database_reaches_the_library_at_a_stop(
        self,
    ) -> None:
        self.assertGreaterEqual(self.stop_grace_seconds or 0, LEAST_STOP_GRACE_SECONDS)


if __name__ == "__main__":
    unittest.main()
