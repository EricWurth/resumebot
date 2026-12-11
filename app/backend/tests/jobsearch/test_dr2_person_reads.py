"""Deep review 2 (app 2.58.1, lane dr2-visit-reads): a marked board read like a person. A refusal part way through the
visit keeps the rows and texts already read (the refusal is still recorded and ends the board, `docs/PRD.md` 28.5j, the
owner, 2026-12-07), and a posting whose page names a clear mismatch place at its top is not scrolled or read
(`CLAUDE.md`, 2026-12-02). A fake tab stands in for the page browser; every host, title and number is made up."""

from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.browser.recipes import person
from app.jobsearch.fetch import host_stops
from app.jobsearch.gating import title_screen
from app.jobsearch.models import Employer
from app.jobsearch.postings import index as postings
from app.sites import skills
from tests.jobsearch import test_person_read as base
from tests.jobsearch.test_person_read import BASE, BODY, RECIPE, Adapter, FakeDriver, _fetch, _marked, _target, _texts
from tests.support import EXAMPLE_SYSTEM, OWNER

world = base.world


async def test_a_refusal_after_one_posting_keeps_the_rows_and_the_text_already_read(js, monkeypatch, world):
    """Old: the second posting's refusal raised out of the visit and the three rows and the first posting's text were
    lost, so the same postings were opened again after the pause. New: they are stored; the stop is recorded once."""
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    stops: list[int] = []

    async def recorded(host, code, why=None, via=None, path="page"):
        stops.append(code)

    monkeypatch.setattr(host_stops, "record_fetch_refusal", recorded)
    entered = world.enter

    def enter(state):
        entered(state)
        if state == "posting" and len(world.opened) == 2:  # the second posting's page is refused
            world.pending = 429

    world.enter = enter
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        done = await postings.refresh(session, OWNER, _fetch(), now=base.NIGHT)
        await session.commit()
    assert stops == [429], "the refusal is recorded under the existing rules, once"
    assert len(world.opened) == 2, "the third posting is never clicked"
    async with db.session_factory()() as session:
        texts = await _texts(session)
        employer = (await session.scalars(select(Employer))).one()
    assert texts["R1"] == BODY.strip() and not texts["R2"] and set(texts) == {"R1", "R2", "R3"}
    assert done["new"] == 3 and "refus" in (employer.fetch_note or "")


async def test_a_refusal_before_any_row_was_listed_is_still_raised(js, monkeypatch, world):
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})

    async def recorded(host, code, why=None, via=None, path="page"):
        return None

    monkeypatch.setattr(host_stops, "record_fetch_refusal", recorded)
    world.refuse["results"] = 429
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        done = await postings.refresh(session, OWNER, _fetch(), now=base.NIGHT)
    assert done["failed"] == 1 and done["new"] == 0


async def test_a_posting_whose_page_names_a_clear_mismatch_place_is_not_scrolled_or_read(monkeypatch, world):
    ld = ('<script type="application/ld+json">{"@context":"https://schema.org","@type":"JobPosting",'
          '"title":"Programs Lead","jobLocation":{"@type":"Place","address":{"@type":"PostalAddress",'
          '"addressLocality":"Budapest","addressCountry":"Hungary"}}}</script>')

    async def evaluate(self, tab, expression):
        return {"ld": [ld], "head": ""}

    monkeypatch.setattr(FakeDriver, "evaluate", evaluate, raising=False)
    world.results = {"Director of Programs": [("Programs Lead 3", f"{BASE}/job/x/Role-3_R3", "3 Locations", "R3")]}

    async def nothing_known(ids):
        return set()

    visit = await person.read(skills.parse_page(RECIPE), ["Director of Programs"], fetch=_fetch(),
                              title_words=title_screen.meaningful(["Director of Programs"]), known_text=nothing_known,
                              ext_id_of=lambda row: row["job_id"], place_screen=base._place_screen(),
                              place_of_row=lambda r: r["location"])
    assert world.opened == [f"{BASE}/job/x/Role-3_R3"]
    assert "scroll" not in world.events and "text" not in visit.rows[0]
    assert "Budapest" in (visit.rows[0]["location"] or ""), "the place the page names is on the row"
