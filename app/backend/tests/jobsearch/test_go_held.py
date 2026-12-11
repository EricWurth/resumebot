"""Launch in Browser on an app started held (`stack.py start --hold`: the schedule and the lanes are off, docs/PRD.md
path 15.1). No dispatcher runs and no writer comes, so Go asks for no turn of the pipeline, opens what is built, and
skips the rest at once with the reason. Not held, it asks for its turn as before. Everything here is made up; the fake
window and the made-up roles are those of `test_apply_go_tabs.py`."""

import pytest

from app.jobsearch.browser import go as apply_go
from app.jobsearch.loops import schedule
from app.settings import settings
from tests.jobsearch.test_apply_go_tabs import _go, _link, _packet, _roles, _world, role
from tests.support import OWNER, fake_open_links


def _count_turns(monkeypatch, held: bool) -> list[str]:
    asked: list[str] = []

    async def turn(owner=None, *, wait=0.0) -> bool:
        asked.append("turn")
        return True

    monkeypatch.setattr(schedule, "pipeline_turn", turn)
    monkeypatch.setattr(apply_go, "_turn", apply_go._turn.real)  # the real one, which asks `schedule.pipeline_turn`
    monkeypatch.setattr(settings, "run_schedule", not held)
    return asked


async def test_a_held_app_opens_what_is_built_and_skips_the_rest_with_the_reason(js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    _count_turns(monkeypatch, held=True)
    await _world(role("a", fit=9), role("b", fit=8), role("c", fit=7))
    await _packet("a", "ready")
    await _packet("c", "writing")
    done = await apply_go.go(OWNER, poll=0, wait=60)
    assert opened == [_link("a")]
    assert [s["title"] for s in done["skipped"]] == ["Product Lead b", "Product Lead c"]
    assert all(s["why"] == apply_go.HELD_WHY for s in done["skipped"])
    assert "started held" in apply_go.HELD_WHY and "press Launch in Browser again" in apply_go.HELD_WHY
    assert done["notes"].count(apply_go.HELD_NOTE) == 1, "one note says the app is held"
    assert done["total"] == 1 and done["done"] is True
    roles = await _roles()
    assert roles["b"].go_skip == apply_go.HELD_WHY and roles["a"].go_skip is None


@pytest.mark.parametrize("held", [True, False], ids=["held", "not_held"])
async def test_a_held_app_asks_for_no_turn_and_one_not_held_asks_for_its_turn(js, monkeypatch, held):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    asked = _count_turns(monkeypatch, held=held)
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    await _go()
    assert bool(asked) is (not held), "a held app asks for none; one not held asks, the first turn and the hand-over's"
