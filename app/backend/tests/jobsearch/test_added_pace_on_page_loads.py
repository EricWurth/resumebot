"""An added site's strictest pace holds its page loads as it holds its plain reads (audit browser-07, PRD 28.5b).
Example hosts only; a seeded generator; no sleeps."""

import random
from datetime import timedelta

import pytest

from app.jobsearch.browser import pace
from app.jobsearch.models import BrowserDomain
from app.sites import added, registry

HOST = "careers.example-added.test"
DOMAIN = "example-added.test"


@pytest.fixture(autouse=True)
def _overlay():
    added.clear()
    yield
    added.clear()


def _register(seconds: float) -> None:
    added.replace({HOST: added.Added(pace_seconds=seconds)})


def test_page_gap_holds_an_added_sites_pace():
    _register(120.0)
    assert pace.page_gap(DOMAIN) >= timedelta(seconds=120)


def test_natural_gap_holds_an_added_sites_pace():
    _register(120.0)
    gap = pace.natural_gap(BrowserDomain(), DOMAIN, random.Random(1))
    assert gap >= timedelta(seconds=120)


def test_an_added_pace_is_capped():
    _register(900.0)
    assert added.floor_for_domain(DOMAIN) == added.MAX_PACE_SECONDS
    assert pace.page_gap(DOMAIN) == timedelta(seconds=added.MAX_PACE_SECONDS)


def test_a_runbook_floor_above_the_added_pace_still_wins(monkeypatch):
    _register(120.0)
    monkeypatch.setattr(registry, "pace_for_domain", lambda domain: 300.0)
    assert added.floor_for_domain(DOMAIN) == 300.0
    assert pace.page_gap(DOMAIN) >= timedelta(seconds=300)


def test_no_added_host_leaves_the_floor_at_the_runbooks():
    assert added.floor_for_domain(DOMAIN) == registry.pace_for_domain(DOMAIN)
