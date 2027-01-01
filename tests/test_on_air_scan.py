"""Tests of the on-air scan: a station that never answers is not contacted every round."""

# ruff: noqa: SLF001 - the scan is internal to the provider

import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest

from music_assistant.mass import MusicAssistant
from tests import DOMAIN

DEAD = {"stationuuid": "dead", "name": "Dead", "url": "http://dead.invalid/", "clickcount": 2}
ALIVE = {"stationuuid": "alive", "name": "Alive", "url": "http://alive.invalid/", "clickcount": 1}
DAY = 24 * 3600


class Scan:
    """The on-air scan of a loaded provider, with a fake clock, station pool and network."""

    def __init__(self, provider: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Replace what the scan reads from outside."""
        self.provider = provider
        self.module = sys.modules[type(provider).__module__]
        self.now = time.time()
        self.probed: list[str] = []
        self.dead_answers = False

        async def pool() -> list[dict[str, Any]]:
            return [DEAD, ALIVE]

        async def probe(_session: Any, url: str, *_args: Any, **_kwargs: Any) -> Any:
            self.probed.append(url)
            ok = url == ALIVE["url"] or self.dead_answers
            return self.module.ProbeResult(ok, "test", url, checked_at=self.now)

        monkeypatch.setattr(provider, "_get_pool", pool)
        monkeypatch.setattr(self.module, "probe_stream", probe)
        monkeypatch.setattr(self.module, "time", SimpleNamespace(time=lambda: self.now))

    async def run(self, seconds: int) -> tuple[int, int]:
        """Scan for a while and return how often the dead and the live station were probed."""
        self.probed.clear()
        for _ in range(seconds // self.module.ON_AIR_INTERVAL):
            await self.provider._on_air_round()
            self.now += self.module.ON_AIR_INTERVAL
        return self.probed.count(str(DEAD["url"])), self.probed.count(str(ALIVE["url"]))


@pytest.fixture
async def scan(mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch) -> Scan:
    """Load the provider and take control of its scan."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    return Scan(mass.get_provider(step.result["instance_id"]), monkeypatch)


async def test_scan_is_off_by_default(scan: Scan) -> None:
    """A new installation opens no stream on its own."""
    assert scan.provider._background is None


async def test_dead_station_is_left_alone(scan: Scan) -> None:
    """A dead station is tried less and less, down to once a day; a live one every round."""
    dead, alive = await scan.run(DAY)
    assert alive == 144
    assert dead == 6  # after 0, 45 min, then 1.5, 3, 6 and 12 hours more
    dead, _ = await scan.run(5 * DAY)
    assert dead <= 5


async def test_wait_survives_a_restart(scan: Scan) -> None:
    """The count of failures is read back from the cache when memory is empty."""
    await scan.run(3 * 3600)
    scan.provider._probes.clear()
    dead, _ = await scan.run(3600)
    assert dead == 0


async def test_station_that_returns_is_scanned_again(scan: Scan) -> None:
    """One good answer ends the wait and clears the count."""
    await scan.run(DAY)
    scan.dead_answers = True
    await scan.run(DAY)
    assert scan.provider._probes["dead"].failures == 0
    dead, _ = await scan.run(3600)
    assert dead == 6


async def test_retries_of_a_user_count_once(scan: Scan) -> None:
    """Pressing play again and again on a dead station does not lengthen its wait."""
    for _ in range(5):
        await scan.provider._probe(DEAD, fresh=True)
    assert scan.provider._probes["dead"].failures == 1


async def test_lists_still_retry_after_45_minutes(scan: Scan) -> None:
    """Opening a list tries a dead station again after 45 minutes, whatever the scan waits."""
    await scan.run(DAY)
    scan.now = scan.provider._probes["dead"].checked_at + scan.module.PROBE_FAIL_TTL
    scan.probed.clear()
    await scan.provider._probe(DEAD)
    assert scan.probed == [DEAD["url"]]
