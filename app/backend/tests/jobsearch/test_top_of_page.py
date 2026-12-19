"""The top of a posting's page (the owner, 2026-12-02: "usually they put the location near the top. can we not grab that
quick and move on if its not a match"; docs/PRD.md 28.5b neighbour): the page's place is read as soon as it is drawn,
before it is scrolled, and the read ends there when the owner's own place rule CLEARLY rules it out. Anything unclear is
read as now. Made-up places and a made-up page browser; nothing reaches the network or a window."""

import contextlib
import json
import types

import pytest

from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import top_of_page
from app.jobsearch.browser.camoufox import Navigated
from app.jobsearch.gating.place_screen import PlaceScreen
from app.jobsearch.profile.schema import Profile

#: Remote in the United States only; hybrid and in person only in an invented town.
GATES = {"location": {"remote": {"on": True, "locations": ["United States"]},
                      "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                      "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}
SCREEN = PlaceScreen.of(Profile.model_validate({"gates": GATES}))
LINK = "https://careers.example.test/jobs/1"


def place(city, region=None, country=None):
    address = {"@type": "PostalAddress", "addressLocality": city}
    if region:
        address["addressRegion"] = region
    if country:
        address["addressCountry"] = country
    return {"@type": "Place", "address": address}


def block(where, remote=False):
    ld = {"@context": "https://schema.org", "@type": "JobPosting", "title": "Programs Director",
          "jobLocation": where}
    if remote:
        ld["jobLocationType"] = "TELECOMMUTE"
    return f'<script type="application/ld+json">{json.dumps(ld)}</script>'


def data(where=None, head="Programs Director", remote=False, blocks=None):
    return {"ld": blocks if blocks is not None else ([block(where, remote)] if where is not None else []),
            "head": head}


class Driver:
    def __init__(self, answer, went=None):
        self.answer, self.scrolls, self.asked = answer, 0, []
        self.events: list[str] = []  # one ordered record of every evaluate and scroll
        self.went = went or Navigated(status=200, url="", check=None)

    async def navigate(self, tab, url):
        return self.went

    async def evaluate(self, tab, script):
        self.asked.append(script)
        place = script == top_of_page.PAGE_PLACE_JS
        self.events.append("place" if place else "html" if "outerHTML" in script else "evaluate")
        if script == top_of_page.PAGE_PLACE_JS:
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        return "<html>a real posting</html>" if "outerHTML" in script else 5000

    async def scroll(self, tab, fraction, rng):
        self.scrolls += 1
        self.events.append("scroll")
        return False


ABROAD = place("Budapest", None, "Hungary")


async def asked(answer):
    return await top_of_page.read(Driver(answer), object(), SCREEN)


async def test_a_single_place_abroad_is_a_clear_mismatch_with_the_gates_reason():
    got = await asked(data(ABROAD))
    assert got is not None and got["location"] == "Budapest, Hungary"
    assert "Budapest, Hungary" in got["reason"]


@pytest.mark.parametrize("answer", [
    data(place("Oakfield", "OH", "United States")),  # the owner's own town
    data(ABROAD, remote=True),  # a remote posting is read as now
    data([ABROAD, place("Oakfield", "OH", "United States")]),  # several places, one of them allowed
    data([ABROAD, place("Lisbon", None, "Portugal")]),  # several places
    data(ABROAD, head="Programs Director\n3 Locations"),  # the page itself says several
    data(ABROAD, head="Multiple Locations"),
    data(place("Springdale")),  # a place that names no town the gate can fail
    data(None),  # no JobPosting at all
    data(blocks=['<script type="application/ld+json">{not json</script>']),
    {"ld": "not a list", "head": 5},
    "a string, not data",
    None,
])
async def test_anything_unclear_is_read_as_now(answer):
    assert await asked(answer) is None


async def test_a_page_that_cannot_be_asked_is_read_as_now():
    assert await top_of_page.read(Driver(RuntimeError("tab gone")), object(), SCREEN) is None


# --- the page's load: the place is read before the scroll -----------------------------------------------------------


class Shared:
    def __init__(self, driver):
        self.driver = driver

    def tab(self, name):
        @contextlib.asynccontextmanager
        async def tab():
            yield self.driver, object()

        return tab()


class Natural:
    @staticmethod
    def dwell_steps(rng, profile=None):
        return [(0.5, 1), (1.0, 1)]


def camoufox(driver):
    return types.SimpleNamespace(CLEARED="cleared", STAYS="stays", shared=lambda: Shared(driver),
                                 running=lambda tab, what: contextlib.nullcontext())


async def load(monkeypatch, driver, screen):
    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(browser_code, "sleep", no_sleep)
    shown = browser_code._place_screen.set(screen)
    try:
        return await browser_code._in_tab(LINK, camoufox(driver), Natural)
    finally:
        browser_code._place_screen.reset(shown)


async def test_a_clear_mismatch_at_the_top_ends_the_load_with_no_scroll(monkeypatch):
    driver = Driver(data(ABROAD))
    page = await load(monkeypatch, driver, SCREEN)
    assert driver.scrolls == 0, "the page is not scrolled"
    assert page.place_out is not None and page.place_out["location"] == "Budapest, Hungary"


@pytest.mark.parametrize("answer", [data(place("Oakfield", "OH", "United States")), data(ABROAD, remote=True),
                                    data([ABROAD, place("Lisbon", None, "Portugal")]), data(None)])
async def test_any_other_page_is_scrolled_and_read_exactly_as_before(monkeypatch, answer):
    driver = Driver(answer)
    page = await load(monkeypatch, driver, SCREEN)
    assert driver.scrolls == 2 and page.place_out is None and page.html == "<html>a real posting</html>"


async def test_a_posting_page_is_scrolled_before_its_html_is_read(monkeypatch):
    """R-PACE-03: the page is scrolled down first and read after; the place read may come before the scroll."""
    driver = Driver(data(place("Oakfield", "OH", "United States")))
    await load(monkeypatch, driver, SCREEN)
    scrolls = [i for i, e in enumerate(driver.events) if e == "scroll"]
    reads = [i for i, e in enumerate(driver.events) if e == "html"]
    assert scrolls and len(reads) == 1
    assert max(scrolls) < reads[0]


async def test_with_no_screen_the_page_is_not_asked_for_its_place(monkeypatch):
    driver = Driver(data(ABROAD))
    page = await load(monkeypatch, driver, None)
    assert top_of_page.PAGE_PLACE_JS not in driver.asked and driver.scrolls == 2 and page.place_out is None


def test_a_place_out_settlement_line_names_the_place_before_the_cut_note():
    got = {"result": top_of_page.PLACE_OUT, "location": "Madeup City, Nowhere", "work_mode": "onsite",
           "note": "x" * 300}
    text = browser_code._settled_note(got)
    assert text.startswith("place=Madeup City, Nowhere, work_mode=onsite: ") and len(text) < 200
    assert browser_code._settled_note({"result": "ok", "note": "y" * 300}) == "y" * 200
