"""Every reader of a role's text reaches it through the one door (docs/PRD.md 58, wave 3 lane 3): a role that holds its
text as the copy of a posting it names (`text_posting_id`, no description of its own) answers every question the same as
the same role holding that text as its description. The cleared role's posting is not linked to it and is not a job
system's, so the answer comes from the pointer and from nothing else. Everything here is made up."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import ats, stages
from app.jobsearch.browser import go_checks
from app.jobsearch.browser import reader as browser_reader
from app.jobsearch.browser.posting_match import MATCH
from app.jobsearch.gaps import runs as gap_runs
from app.jobsearch.gaps import sample as gap_sample
from app.jobsearch.gating import gate_facts
from app.jobsearch.models import JobPosting, Opportunity
from app.jobsearch.postings import cleansed, raw_copies, role_postings, sourced, unbuilt
from app.jobsearch.postings import text as posting_text
from app.jobsearch.work.queue import watch
from app.timeutil import owner_today
from tests.jobsearch.test_role_text_door import _posting
from tests.support import OWNER

TEXT = " ".join(f"Line {i} of the whole posting says what the work is and who does it." for i in range(12))
LINK = "https://careers.employer1.example.test/jobs/1001"
TARGET = "builders"


async def _role(session, slug: str, *, words: str | None, cleared: bool = False) -> Opportunity:
    """A Sourced role in `stage` holding `words` as its description, or (`cleared`) as the copy of a posting that is not
    linked to it; None `words`: the role holds no text."""
    role = Opportunity(owner=OWNER, slug=slug, company=f"Firm {slug}", title=f"Lead {slug}", origin="scout",
                       match_key=f"firm {slug}|lead {slug}", status=stages.LANDING_ZONE, found=owner_today(),
                       sourced_at=datetime.now(UTC), source_url=LINK, source_kind="employer", target_role=TARGET,
                       description=None if cleared else words, description_at=datetime.now(UTC) if words else None)
    session.add(role)
    await session.flush()
    if cleared:
        posting = await _posting(session, f"copy-{slug}", words)
        role.text_posting_id = posting.id
        await session.flush()
    return role


async def _worlds(session) -> dict[str, Opportunity]:
    return {"plain": await _role(session, "plain", words=TEXT),
            "cleared": await _role(session, "cleared", words=TEXT, cleared=True),
            "bare": await _role(session, "bare", words=None)}


async def _thin(session, role):
    return watch._thin(role, None)


async def _unbuilt(session, role):
    role.status = stages.APPLIED
    await session.flush()
    return role.id in {r.id for r in await unbuilt.roles(session, OWNER)}


async def _held(session, role):
    return (await posting_text.held(session, role)).text


async def _judged(session, role):
    pairs = await role_postings.of_role_texts(session, role)
    return gate_facts._reads_text(role), gate_facts.judged(role, pairs) if gate_facts._reads_text(role) else ""


async def _not_sourced_reads_text(session, role):
    role.sourced_at = None  # a role not Sourced is judged on its listing alone, unless it holds a text
    await session.flush()
    return gate_facts._reads_text(role)


async def _sourced(session, role):
    role.source_url = role.source_kind = role.sourced_at = None
    await session.flush()
    return await sourced.accept_source(session, role, LINK, "employer", None, False, "owner", fetch=False)


async def _writer_takes(session, role):
    """The packet writer asks `has_text` before it takes a text from the postings: a role with a text is left."""
    return posting_text.has_text(role)


async def _take_from_postings(session, role):
    told = await posting_text.take(session, role, posting_text.FromPostings())
    return told, posting_text.has_text(role)


async def _holds_without_read(session, role):
    return await posting_text.holds_without_read(session, role)


async def _go_compares(session, role):
    await posting_text.stash_texts(session, [role])
    found = go_checks.compared(role, LINK, TEXT)
    return None if found is None else found.verdict


async def _browser_lists_it(session, role):
    return str(role.id) in {r["role_id"] for r in await browser_reader.to_read_at_source(session, OWNER, -1)}


async def _picker(session, role):
    return str(role.id) in {j["id"] for j in await gap_runs.picker(session, OWNER)}


async def _stored_sample(session, role):
    return {s.source_id: s.text for s in await gap_sample.stored(session, OWNER, TARGET)}.get(str(role.id))


async def _sql(session, role):
    row = (await session.execute(select(
        posting_text.role_has_text_sql().label("has"), posting_text.role_thin_sql().label("thin")
    ).where(Opportunity.id == role.id))).one()
    return bool(row.has), bool(row.thin), posting_text.has_text(role), posting_text.role_is_thin(role)


READERS = {
    "the queue's thin check": _thin,
    "the roles to build out": _unbuilt,
    "the text held": _held,
    "the text the gates judge": _judged,
    "a role not Sourced is judged on its text": _not_sourced_reads_text,
    "the source stays Sourced": _sourced,
    "the writer's ask": _writer_takes,
    "a take from the postings": _take_from_postings,
    "a take that needs no read": _holds_without_read,
    "Go's compare with the page": _go_compares,
    "the browser's list of roles to read": _browser_lists_it,
    "the gap picker": _picker,
    "the gap sample": _stored_sample,
    "the door in SQL and in Python": _sql,
}


@pytest.mark.parametrize("reader", READERS)
async def test_a_reader_answers_the_same_for_a_cleared_role_as_for_one_holding_its_text(js, reader):
    async with db.session_factory()() as session:
        roles = await _worlds(session)
        await session.commit()
    answers = {}
    for name, role in roles.items():
        async with db.session_factory()() as session:
            answers[name] = await READERS[reader](session, await session.get(Opportunity, role.id))
    assert answers["cleared"] == answers["plain"], reader
    assert answers["bare"] != answers["plain"], f"{reader}: a role with no text must answer differently"


async def test_a_take_leaves_a_cleared_role_as_it_is(js):
    """A packet or a sweep that asks the postings for the role's text never writes the description back (the clear is
    not undone), and a role with a pointer holds its text."""
    async with db.session_factory()() as session:
        roles = await _worlds(session)
        await session.commit()
        pointer = roles["cleared"].text_posting_id
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, roles["cleared"].id)
        assert await posting_text.take(session, role, posting_text.FromPostings()) == posting_text.HELD
        assert await posting_text.take(session, role) == posting_text.HELD
        await session.commit()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, roles["cleared"].id)
        assert role.description is None and role.text_posting_id == pointer
        assert (await posting_text.held(session, role)).text == TEXT


async def test_go_compares_a_cleared_roles_posting_with_the_page_and_a_page_that_lacks_it_is_missing(js):
    async with db.session_factory()() as session:
        roles = await _worlds(session)
        await session.commit()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, roles["cleared"].id)
        await posting_text.stash_texts(session, [role])
        assert go_checks.compared(role, LINK, TEXT).verdict == MATCH
        assert go_checks.compared(role, LINK, " ".join(f"Nothing here word{i}." for i in range(60))).verdict != MATCH
        assert go_checks.compared(role, "https://elsewhere.example.test/x", TEXT) is None, "not the page it came from"


async def test_a_posting_with_no_copy_answers_no_text(js):
    """Old: it answered from its `text` column. The column is gone (migration 0196): a posting's text is its copy."""
    async with db.session_factory()() as session:
        posting = await _posting(session, "bare", None)
        posting.detail_at, posting.ats = datetime.now(UTC), ats.OWN_SITE
        role = await _role(session, "from-column", words=None)
        posting.opportunity_id = role.id
        await session.flush()
        assert posting.current_cleansed_id is None
        assert (await posting_text.held(session, role)).text == "", "no copy: no text"
        pairs = await role_postings.of_role_texts(session, role)
        assert [words for _, words in pairs] == [""]


async def test_a_posting_whose_text_was_let_go_answers_from_its_column_alone(js):
    async with db.session_factory()() as session:
        role = await _role(session, "let-go", words=TEXT, cleared=True)
        pointed = await session.get(JobPosting, role.text_posting_id)
        pointed.opportunity_id = role.id
        await session.flush()
        await posting_text.let_go(session, role, TEXT)
        assert role.description is None and role.text_posting_id is None, "the role gave the text up"
        assert pointed.text_let_go_at is not None
        assert not posting_text.has_text(role)
        assert (await posting_text.held(session, role)).text == "", "its copy is the text that was let go"
        assert [words for _, words in await role_postings.of_role_texts(session, role)] == [""]


async def test_held_is_unchanged_for_a_role_whose_description_equals_the_copy_it_points_at(js):
    async with db.session_factory()() as session:
        plain = await _role(session, "plain", words=TEXT)
        both = await _role(session, "both", words=TEXT, cleared=True)
        both.description, both.description_at = TEXT, plain.description_at
        await session.flush()
        assert await posting_text.held(session, both) == await posting_text.held(session, plain)
        assert both.text_posting_id is not None and cleansed.MIN_TEXT <= len(TEXT)


async def test_a_postings_working_text_is_its_copy_and_none_when_it_has_no_copy_or_its_text_was_let_go(js):
    async with db.session_factory()() as session:
        posting = await _posting(session, "layers", TEXT)
        assert role_postings.working_text(posting, TEXT) == TEXT
        assert role_postings.working_text(posting, None) == ""
        assert role_postings.working_text(posting, "  ") == ""
        posting.text_let_go_at = datetime.now(UTC)
        assert role_postings.working_text(posting, TEXT) == "", "its copy is the text that was let go"
        assert posting.id is not None and isinstance(posting.id, uuid.UUID)


async def test_the_classifier_learns_a_cleared_role_from_its_copy_and_rates_a_posting_on_the_same_kind_of_text(js):
    """A pursued role that holds its text as a posting's copy is a lesson on that copy's words, and a posting is rated
    on its copy's words too (the working layer)."""
    from app.jobsearch.fit import classifier

    async with db.session_factory()() as session:
        role = await _role(session, "learned", words="Treasury analyst cash forecasting " * 20, cleared=True)
        role.status = stages.APPLIED
        pointed = await session.get(JobPosting, role.text_posting_id)
        learned = await classifier.examples(session, OWNER)
        assert any("Treasury analyst cash forecasting" in text for text, *_ in learned)
        assert "Treasury analyst" not in classifier.posting_text(pointed), "its copy is not read until stashed"
        await role_postings.stash_copies(session, [pointed])
        assert "Treasury analyst cash forecasting" in classifier.posting_text(pointed)


async def test_an_item_with_boilerplate_does_not_rewrite_the_raw_row_when_read_again(js, monkeypatch):
    """A comparison of a read with what is held is made on the raw layer: a read whose cleaned text differs from its raw
    one (an equal opportunity line the cleaner takes out) is the same read the second time, so it writes nothing."""
    from datetime import timedelta

    from app.jobsearch.models import CleansedPosting, RawPosting
    from app.jobsearch.postings import index as postings
    from tests.jobsearch.test_raw_and_cleansed import ITEM, NIGHT, _acme, _fetcher
    from tests.jobsearch.text_layers import list_carries_texts
    from tests.support import EXAMPLE_SYSTEM

    list_carries_texts(monkeypatch, EXAMPLE_SYSTEM)  # an item whose list gave its text (PRD 28.8a)
    async with db.session_factory()() as session:
        await _acme(session)
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT)
        posting = (await session.scalars(select(JobPosting))).one()
        copy = (await session.scalars(select(CleansedPosting))).one()
        assert copy.text_clean != await raw_copies.raw_text(session, posting), "the layers differ: boilerplate out"
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT + timedelta(days=1))
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT + timedelta(days=2))
        assert len((await session.scalars(select(RawPosting))).all()) == 1
        assert len((await session.scalars(select(CleansedPosting))).all()) == 1


async def test_the_tab_check_reads_a_cleared_roles_text_without_the_caller_loading_it(js):
    """Go's tab check (`checked_verdict`) is given a role with no description: it finds the posting's copy itself and
    the verdict is the one the same role holding its description gets."""
    from datetime import date
    from types import SimpleNamespace

    other = "<main>" + " ".join(f"Nothing about it word{i} here." for i in range(60)) + "</main>"
    async with db.session_factory()() as session:
        roles = await _worlds(session)
        await session.commit()
    verdicts = {}
    for page_name, html in (("the posting", f"<html><body><main>{TEXT}</main></body></html>"),
                            ("another page", f"<html><body>{other}</body></html>")):
        page = SimpleNamespace(html=html, url=LINK, status=200)
        for name in ("plain", "cleared", "bare"):
            async with db.session_factory()() as session:
                role = await session.get(Opportunity, roles[name].id)
            verdicts[page_name, name] = await go_checks.checked_verdict(page, LINK, date(2026, 11, 25), role)
        assert verdicts[page_name, "cleared"] == verdicts[page_name, "plain"], page_name
    assert verdicts["the posting", "plain"][0] == go_checks.OPEN
    assert verdicts["another page", "plain"] != verdicts["the posting", "plain"]
