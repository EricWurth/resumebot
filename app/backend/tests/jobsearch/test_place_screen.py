"""The one place screen (docs/PRD.md 30.3a neighbour): does the owner's own place rule CLEARLY rule out this place?
True only when the work location gate's own line FAILS; anything unclear is read as now. Made-up places only."""

import pytest

from app.jobsearch.gating.place_screen import PlaceScreen
from app.jobsearch.profile.schema import Profile

#: Remote in the United States only; hybrid and in person only in an invented town.
GATES = {"location": {"remote": {"on": True, "locations": ["United States"]},
                      "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                      "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}


def screen(gates: dict = GATES) -> PlaceScreen | None:
    return PlaceScreen.of(Profile.model_validate({"gates": gates}))


def test_no_place_gate_means_no_screen():
    assert screen({}) is None
    assert screen({"location": {"on": False}}) is None


@pytest.mark.parametrize("place", ["Budapest Hungary", "Client Site, IDN, Nongsa Batam", "Toronto, Canada"])
def test_a_place_abroad_is_a_clear_mismatch(place):
    assert screen().fails(place) is True


@pytest.mark.parametrize("place", [
    "Oakfield OH",  # unlisted US town: the way of working decides, so unknown
    "Remote", "Remote, USA", "3 Locations", "", None, "Not stated",
    "Berlin Germany; Oakfield, OH",  # one place of several passes
    "United States",
])
def test_anything_unclear_is_read_as_now(place):
    assert screen().fails(place) is False


@pytest.mark.parametrize("place", ["Budapest Hungary or Remote", "Remote - Toronto, Canada",
                                   "Toronto, Canada (Remote)"])
def test_a_place_that_says_remote_with_no_way_stated_is_read_as_now(place):
    """The word says the role may be done from anywhere the rule allows: the screen never closes on it, as the
    one-time pass over Followup needed never does."""
    assert screen().fails(place) is False


def test_a_remote_role_abroad_with_the_way_stated_fails():
    assert screen().fails("Budapest Hungary", "remote") is True


def test_a_town_the_owner_never_listed_fails_when_no_way_can_rescue_it():
    only_town = {"location": {"remote": {"on": False}, "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                              "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}
    assert screen(only_town).fails("Pinecrest, TX") is True
    assert screen(only_town).fails("Oakfield, OH") is False


def test_the_reason_is_the_gates_own_sentence():
    text = screen().reason("Budapest Hungary", None)
    assert "Budapest Hungary" in text
