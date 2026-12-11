"""A runbook may set a brisker natural pace for its own domains (the owner, 2026-12-02: "split the difference. 30-70"):
the default profile is today's constants, the draws follow the owning runbook's profile (and the default for every other
domain), the loader refuses a profile under the floors, and the scroll follows the profile. Every site is made up."""

import random
from datetime import timedelta

import pytest
from pydantic import ValidationError

from app.jobsearch.browser import dwell
from app.jobsearch.browser import pace as bp
from app.jobsearch.fetch import natural
from app.sites import registry
from app.sites.registry import Registry
from app.sites.schema import Runbook

BRISK = {"gap": [30, 70], "break_every": [6, 9], "break": [120, 300], "dwell_steps": [3, 6], "dwell_pause": [1.5, 4]}
FAST, OTHER = "fastsystem.test", "otherboard.test"


def _doc(key: str, host: str, **over) -> dict:
    doc = {"schema": 1, "key": key, "name": key.title(), "kind": "board", "hosts": [host]}
    doc.update(over)
    return doc


@pytest.fixture
def world():
    reg = Registry([Runbook.model_validate(_doc("fast", FAST, natural=BRISK)),
                    Runbook.model_validate(_doc("other", OTHER))], (), restricted_present=True, terms=())
    with registry.replaced(reg):
        yield reg


@pytest.fixture(autouse=True)
def real_pace(monkeypatch):
    monkeypatch.setattr(natural, "GAP_SECONDS", (45.0, 150.0))
    monkeypatch.setattr(natural, "BREAK_EVERY", (4, 7))


def test_the_default_profile_is_todays_constants():
    got = natural.default_profile()
    assert (got.gap, got.break_every, got.break_seconds, got.dwell_steps, got.dwell_pause) == (
        natural.GAP_SECONDS, natural.BREAK_EVERY, natural.BREAK_SECONDS, natural.DWELL_STEPS, natural.DWELL_PAUSE)
    assert got.board_gap == natural.BOARD_GAP_SECONDS


def test_a_draw_without_a_profile_is_the_default_draw():
    assert natural.next_gap(natural.State(), random.Random(5)) == natural.next_gap(
        natural.State(), random.Random(5), natural.default_profile())
    assert natural.dwell_steps(random.Random(5)) == natural.dwell_steps(random.Random(5), natural.default_profile())
    assert natural.board_gap(random.Random(5)) == natural.board_gap(random.Random(5), natural.default_profile())


def test_a_domain_no_runbook_sets_a_pace_for_has_no_profile(world):
    assert registry.natural_for(OTHER) is None and registry.natural_for("nobody.test") is None
    assert registry.natural_for("jobs." + FAST) is not None


def test_the_brisk_runbooks_domain_draws_within_its_ranges_and_another_domain_within_the_default(world):
    for domain, gap, brk, every in ((FAST, (30, 70), (120, 300), (6, 9)), (OTHER, (45, 150), (180, 480), (4, 7))):
        pace = bp.BrowserDomain()
        rng, since, breaks = random.Random(11), 0, 0
        for _ in range(200):
            seconds = bp.natural_gap(pace, domain, rng).total_seconds()
            if seconds >= brk[0] and (seconds > gap[1]):
                assert brk[0] <= seconds <= brk[1] and every[0] <= since <= every[1]
                since, breaks = 0, breaks + 1
            else:
                assert gap[0] <= seconds <= gap[1]
                since += 1
        assert breaks > 10


def test_the_runbooks_own_slower_pace_is_never_undercut(world):
    reg = Registry([Runbook.model_validate(_doc("fast", FAST, natural=BRISK, pace_seconds=200.0))], (),
                   restricted_present=True, terms=())
    with registry.replaced(reg):
        got = bp.natural_gap(bp.BrowserDomain(), FAST, random.Random(1))
    assert got == timedelta(seconds=200.0)


def test_the_board_gap_follows_the_profile(world):
    rng = random.Random(2)
    brisk = [natural.board_gap(rng, registry.natural_for(FAST)) for _ in range(100)]
    assert all(10 <= s <= 20 for s in brisk) and max(brisk) > 15
    default = [natural.board_gap(rng, registry.natural_for(OTHER)) for _ in range(100)]
    assert all(15 <= s <= 30 for s in default)


def test_dwell_steps_follow_the_profile(world):
    rng = random.Random(4)
    for _ in range(100):
        brisk = natural.dwell_steps(rng, registry.natural_for("jobs." + FAST))
        assert 3 <= len(brisk) <= 6 and all(1.5 <= pause <= 4 for _, pause in brisk)
        other = natural.dwell_steps(rng, registry.natural_for(OTHER))
        assert 4 <= len(other) <= 8 and all(2 <= pause <= 6 for _, pause in other)


async def test_the_scroll_pauses_follow_the_given_profile():
    slept: list[float] = []

    class Tools:
        async def call(self, method, params, sid):
            if method == "Runtime.evaluate":
                return {"result": {"value": '{"w": 800, "h": 600, "bottom": false}'}}
            return {}

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    profile = natural.Profile((30, 70), (6, 9), (120, 300), (3, 3), (1.5, 4))
    made = await dwell.scroll(Tools(), "s", random.Random(3), sleep, profile)
    assert made == 3
    pauses = [s for s in slept if s >= 1.0]
    assert len(pauses) == 2 and all(1.5 <= s <= 4 for s in pauses)


@pytest.mark.parametrize("bad", [
    {**BRISK, "gap": [19, 70]},
    {**BRISK, "break": [59, 300]},
    {**BRISK, "dwell_pause": [0.5, 4]},
    {**BRISK, "gap": [70, 30]},
    {**BRISK, "break_every": [9, 6]},
    {**BRISK, "dwell_steps": [0, 3]},
    {**BRISK, "extra": 1},
    {**{k: v for k, v in BRISK.items() if k != "gap"}},
])
def test_the_loader_rejects_a_profile_under_the_floors_or_malformed(bad):
    with pytest.raises(ValidationError):
        Runbook.model_validate(_doc("fast", FAST, natural=bad))


def test_a_profile_at_the_floors_loads():
    ok = {"gap": [20, 20], "break_every": [1, 1], "break": [60, 60], "dwell_steps": [1, 1], "dwell_pause": [1, 1]}
    assert Runbook.model_validate(_doc("fast", FAST, natural=ok)).natural is not None
