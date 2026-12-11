"""Hard pass rows carry their own tick (docs/PRD.md 30.4, the owner 2026-11-17): an unticked row stops nothing, a
document stored without the ticks loads ticked, and a section switch and the row ticks give the same verdict.
No database; everything here is made up."""

from app.jobsearch.profile import gates as pg
from app.jobsearch.profile import views as pv
from app.jobsearch.profile.schema import Profile
from tests.support import PROFILE

PLACE = {"remote": {"on": True}, "in_person": {"on": True, "locations": ["Oakfield"]}}
LINES = [
    {"id": "age", "kind": "posting_age", "days": 30},
    {"id": "no-pe", "kind": "employer_fact", "fact": "ownership", "op": "!=", "value": "pe"},
    {"id": "travel", "kind": "rule", "section": "responsibilities", "text": "Travel of 20% or more."},
]


def gates(**over) -> pg.GateSet:
    base = {"location": PLACE, "compensation": {"amount": 90_000}, "other": LINES, "employer_names": ["globex"]}
    return pg.GateSet.model_validate({**base, **over})


def test_an_old_document_loads_every_row_ticked():
    g = gates()
    assert g.location.on and g.compensation.on and g.employers_on and all(x.on for x in g.other)
    assert g.checks_location() and g.checks_pay() and g.checks_employers() and g.limits_employers()
    assert [x.id for x in g.lines_for(None)] == ["age", "no-pe", "travel"]


def test_an_unticked_location_stops_nothing_and_keeps_its_places():
    g = gates(location={**PLACE, "on": False})
    assert not g.checks_location() and g.location.in_person.locations == ["Oakfield"]
    assert pg.gate_lines(g)[0]["on"] is False


def test_an_unticked_pay_row_stops_nothing_and_keeps_its_amount():
    g = gates(compensation={"amount": 90_000, "on": False})
    assert not g.checks_pay() and g.compensation.amount == 90_000
    assert pv.pay_floor(profile_with(g)) == 0


def test_an_unticked_employers_row_drops_the_employers_and_the_names_but_not_the_limit():
    g = gates(employers_on=False)
    assert not g.checks_employers() and g.limits_employers()
    assert pv.engine_gates(profile_with(g)).excluded_employers == []


def test_the_open_application_limit_has_its_own_tick():
    assert not gates(employer_limit=False).limits_employers()


def test_an_unticked_line_is_not_checked_for_all_or_for_a_role():
    off = [{**x, "on": False} if x["id"] == "travel" else x for x in LINES]
    off.append({"id": "role-age", "kind": "posting_age", "days": 10, "roles": ["builders"], "on": False})
    g = gates(other=off)
    assert [x.id for x in g.lines_for(None)] == ["age", "no-pe"]
    assert [x.id for x in g.lines_for("builders")] == ["age", "no-pe"]
    assert [x.id for x in g.checked_lines()] == ["age", "no-pe"]
    assert {x["id"]: x["on"] for x in pg.gate_lines(g) if x["group"] == "other"}["travel"] is False
    assert pv.engine_gates(profile_with(g)).stale_days == 30


def test_a_section_switch_and_the_row_ticks_give_the_same_verdict():
    by_switch = gates(sections_off=["company", "posting", "compensation", "description"])
    off = [{**x, "on": False} if x["id"] in ("age", "no-pe") else x for x in LINES]
    by_ticks = gates(location={**PLACE, "on": False}, compensation={"amount": 90_000, "on": False},
                     employers_on=False, other=off)
    for g in (by_switch, by_ticks):
        assert not (g.checks_location() or g.checks_pay() or g.checks_employers())
        assert [x.id for x in g.lines_for(None)] == ["travel"]
        e = pv.engine_gates(profile_with(g))
        assert (e.comp_floor, e.places_gated, e.excluded_employers) == (0, False, [])


def test_the_tick_is_stored_with_the_document():
    dumped = gates(compensation={"amount": 1, "on": False}).model_dump(mode="json")
    assert dumped["compensation"]["on"] is False and dumped["location"]["on"] is True
    assert pg.GateSet.model_validate(dumped).compensation.on is False


def profile_with(g: pg.GateSet) -> Profile:
    return Profile.model_validate({**PROFILE, "gates": g.model_dump(mode="json")})
