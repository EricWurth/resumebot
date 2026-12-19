"""The filter builds the owner's rules from the employers its postings need (`gating.rules_for`) and the screen of
employers whose own board is read with an index that works out no group boards (docs/PRD.md 28.10; the owner,
2026-12-10: no cache, and exactly the same verdicts). The answers are tested against the rules built from every
employer's whole record (`gating.rules` with a profile), which they must equal. Synthetic data only."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import event, select

from app import db
from app.jobsearch import ats
from app.jobsearch.employers import core as employers
from app.jobsearch.fit import classifier
from app.jobsearch.gating import check as gating
from app.jobsearch.gating import employer_screen, sift
from app.jobsearch.models import Employer, JobPosting
from app.jobsearch.postings import group_board
from app.jobsearch.profile import store as profile_store
from tests.jobsearch.test_sift_known_keys import BODY, _outcome, _posting
from tests.jobsearch.text_layers import enter_texts
from tests.support import EXAMPLE_SYSTEM, NO_SCREEN, OWNER, PROFILE, load_profile

NOW = datetime(2026, 12, 10, 5, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _nothing_kept():
    classifier.clear_cache()
    yield
    classifier.clear_cache()


async def _employers(session, owner, filler=40) -> dict[str, Employer]:
    """Employers for every rule the index has: a plain one with facts, a gated one, one known by an alias, a member of a
    group's board (its board names its parent), the parent, and filler records with facts of their own."""
    made = {}
    for name in ("Fabrikam", "Acme", "Initech", "Northwind Traders", "Holdingco", "Meridian Labs"):
        made[name] = await employers.find_or_make(session, owner, name)
    made["Fabrikam"].industry, made["Fabrikam"].employees, made["Fabrikam"].founded = "software", 900, 1999
    made["Initech"].gated, made["Initech"].gated_reason = True, "no"
    made["Northwind Traders"].aliases = ["NW Trading"]
    made["Meridian Labs"].ats, made["Meridian Labs"].board = EXAMPLE_SYSTEM, {"slug": "holdingco"}
    for n in range(filler):
        e = await employers.find_or_make(session, owner, f"Filler {n}")
        e.industry, e.events = "services", [{"kind": "layoff", "date": "2025-01-01"}]
        e.ats, e.board = EXAMPLE_SYSTEM, {"slug": f"filler{n}"}
    await session.flush()
    return made


def _asks(made) -> list[tuple]:
    """What postings ask the index by: (employer id, company)."""
    fab, mer, hold, nw, init = (made[n] for n in ("Fabrikam", "Meridian Labs", "Holdingco", "Northwind Traders",
                                                  "Initech"))
    return [(fab.id, "Fabrikam"), (fab.id, "NW Trading"), (None, "Acme"), (None, "Initech"), (init.id, "Initech"),
            (mer.id, "Meridian Labs"), (mer.id, "Holdingco"), (mer.id, "Nobody At All"), (None, None),
            (hold.id, "Meridian Labs"), (nw.id, "Northwind Traders"), (None, "nw  trading")]


async def _both(session, asks):
    profile = await profile_store.current(session, OWNER)
    old = await gating.rules(session, OWNER, profile, today=NOW.date())
    new = await gating.rules_for(session, OWNER, profile, today=NOW.date(), at=asks)
    return old, new


async def test_the_rules_for_the_employers_asked_answer_as_the_rules_of_every_record_do(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria={**PROFILE["criteria"], **NO_SCREEN})
        made = await _employers(session, OWNER)
        asks = _asks(made)
        old, new = await _both(session, asks)
        assert new.gated == old.gated and new.avoided == old.avoided and new.today == old.today
        assert (new.hard_pass, new.criteria, new.title_words) == (old.hard_pass, old.criteria, old.title_words)
        assert new.profile == old.profile and new.gates == old.gates
        for employer_id, company in asks:
            got, want = new.index.of(employer_id, company), old.index.of(employer_id, company)
            assert (got.id if got else None) == (want.id if want else None), (employer_id, company)
            got, want = new.index.find(company), old.index.find(company)
            assert (got.id if got else None) == (want.id if want else None), company
            if want is not None:
                assert new.facts(want) == old.facts(want)
        # every name the owner's employers go by finds the same employer
        for e in old.index.rows:
            for name in (e.name, e.key, *(e.aliases or [])):
                got, want = new.index.find(name), old.index.find(name)
                assert (got.id if got else None) == (want.id if want else None), name
        # the group's member asked for under its parent's name is the parent's, as the whole records say
        assert new.index.of(made["Meridian Labs"].id, "Holdingco").name == "Holdingco"


async def test_the_gate_lines_of_a_posting_are_the_same_on_either_rules(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria={**PROFILE["criteria"], **NO_SCREEN})
        made = await _employers(session, OWNER)
        asks = _asks(made)
        old, new = await _both(session, asks)
        for employer_id, company in asks:
            posting = JobPosting(owner=OWNER, employer_id=employer_id, company=company, title="Director, Programs",
                                 location="Remote", work_mode="remote", links=[], first_seen=NOW, last_seen=NOW)
            lines = []
            for rules in (old, new):
                employer = rules.index.of(posting.employer_id, posting.company)
                subject = gating.posting_subject(posting, employer)
                lines.append(([(x.id, x.result, x.fact) for x in gating.results(subject, rules)],
                              gating.check(subject, rules)))
            assert lines[0] == lines[1], (employer_id, company)


async def test_a_record_no_posting_asks_about_is_not_loaded_whole(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria={**PROFILE["criteria"], **NO_SCREEN})
        made = await _employers(session, OWNER)
        await session.commit()
        profile = await profile_store.current(session, OWNER)
        session.expunge_all()
        new = await gating.rules_for(session, OWNER, profile, today=NOW.date(),
                                     at=[(made["Fabrikam"].id, "Fabrikam")])
        whole = [e for e in new.index.rows if "events" in e.__dict__ or "industry" in e.__dict__]
        assert [e.name for e in whole] == ["Fabrikam"], "only the employer asked about is read whole"
        assert new.index.by_id[made["Fabrikam"].id].industry == "software"


async def test_the_screen_of_employers_read_works_out_no_group_boards(js, monkeypatch):
    async with db.session_factory()() as session:
        made = await _employers(session, OWNER)
        rows = (await session.scalars(select(Employer).where(Employer.owner == OWNER))).all()
        whole = gating.EmployerIndex(rows)
        assert made["Meridian Labs"].id in whole.group_boards, "the world has a group's member"

        def never(*_a, **_k):
            raise AssertionError("a group's board was looked for")

        monkeypatch.setattr(group_board, "parent_of", never)
        read = employer_screen.ReadEmployers(rows)
        for e in rows:
            for name in (e.name, *(e.aliases or []), "nobody"):
                got, want = read.find(name), whole.find(name)
                assert (got.id if got else None) == (want.id if want else None), name
        assert read.screens(JobPosting(ats=ats.JOB_SITE, company="Fabrikam", employer_id=None))


# --- the filter, whole: the same verdicts on the keyed rules as on the rules of every record -------------------------


def _board_posting(owner, employer):
    posting = _posting(owner, employer, "board", "Governance Lead", company="Acme")
    posting.ats = ats.JOB_SITE
    return posting


async def _world(session, owner):
    await load_profile(session, owner, criteria={**PROFILE["criteria"], **NO_SCREEN})
    made = await _employers(session, owner)
    fab, mer, init = made["Fabrikam"], made["Meridian Labs"], made["Initech"]
    session.add_all([
        _posting(owner, fab, "plain", "Director of Governance and Risk Programs", text=BODY),
        _posting(owner, fab, "gated", "Governance Lead", company="Initech"),
        _posting(owner, init, "gated_by_id", "Governance Lead"),
        _posting(owner, mer, "member", "Governance Lead", text=BODY),
        _posting(owner, mer, "parents", "Governance Lead", company="Holdingco", text=BODY),
        _posting(owner, fab, "alias", "Governance Lead", company="NW Trading", text=BODY),
        _posting(owner, fab, "by_name", "Governance Lead", company="Meridian Labs"),
        _board_posting(owner, fab),
        _posting(owner, fab, "unknown", "Governance Lead", company="Nobody At All", text=BODY),
        _posting(owner, fab, "no_company", "Governance Lead", company=" ")])
    await enter_texts(session)
    await session.flush()
    return made


async def _sifted(session, owner):
    profile = await profile_store.current(session, owner)
    result = await sift.sift(session, owner, profile, now=NOW)
    rows = (await session.scalars(select(JobPosting).where(JobPosting.owner == owner))).all()
    return _outcome(result, rows) | {"stops": {p.ext_id: (p.stop_gate_id, p.filtered_by) for p in rows}}


async def test_the_filter_gives_the_verdicts_the_rules_of_every_record_gave(js, monkeypatch):
    async with db.session_factory()() as session:
        await _world(session, OWNER)
        await _world(session, "other-owner")
        await session.commit()
        new = await _sifted(session, OWNER)

        async def every_record(session, owner, profile, *, today, at):
            return await gating.rules(session, owner, profile, today=today)

        monkeypatch.setattr(gating, "rules_for", every_record)
        old = await _sifted(session, "other-owner")
    assert new == old
    assert new["stopped"]["an employer you never work for"] == 3 and new["candidates"]


async def test_a_posting_that_went_to_another_employer_after_its_ids_were_read_is_judged_as_it_is_then(js, monkeypatch):
    """The postings are read again as they are when their slice is judged: one moved to another employer meanwhile is
    judged on that employer's record, which the rules made from the postings' first reading did not hold whole."""
    async with db.session_factory()() as session:
        made = await _world(session, OWNER)
        made["Acme"].gated, made["Acme"].gated_reason = True, "no"
        await session.commit()
        init_id = made["Acme"].id
        real = sift._read

        async def read(session, ids, *, fresh):
            async with db.session_factory()() as other:
                posting = (await other.scalars(select(JobPosting).where(JobPosting.ext_id == "plain"))).one()
                posting.employer_id, posting.company = init_id, "Acme"
                await other.commit()
            return await real(session, ids, fresh=fresh)

        monkeypatch.setattr(sift, "_read", read)
        made_for = []
        real_rules = gating.rules_for

        async def rules_for(*args, at, **kw):
            made_for.append(set(at))
            return await real_rules(*args, at=at, **kw)

        monkeypatch.setattr(gating, "rules_for", rules_for)
        await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
        assert len(made_for) == 2 and (init_id, "Acme") in made_for[1] - made_for[0], "made again with it added"
        moved = (await session.scalars(select(JobPosting).where(JobPosting.ext_id == "plain"))).one()
    assert moved.filtered_by is not None and moved.stop_gate_id == gating.EMPLOYER


async def test_a_pass_reads_no_employer_record_whole_but_those_of_its_postings(js):
    async with db.session_factory()() as session:
        await _world(session, OWNER)
        await session.commit()
        wide = []

        def noted(_conn, _cursor, statement, parameters, _context, _many):
            if "FROM js_employers" in statement and "js_employers.events" in statement:
                wide.append((" IN (" in statement, len(parameters)))

        engine = db.engine().sync_engine
        event.listen(engine, "before_cursor_execute", noted)
        try:
            await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
        finally:
            event.remove(engine, "before_cursor_execute", noted)
    # the one read of every record is the screen's (`read_employers`, `sites/`); the rules read only those asked about
    assert [keyed for keyed, _n in wide].count(False) <= 1 and all(n <= 12 for _keyed, n in wide) and wide, wide


# --- the employers whose own board is read are read only for a pass that has a job board's posting ------------------


def _spy_screen(monkeypatch) -> list:
    calls = []
    real = employer_screen.read_employers

    async def read_employers(*args, **kw):
        calls.append(1)
        return await real(*args, **kw)

    monkeypatch.setattr(employer_screen, "read_employers", read_employers)
    return calls


async def test_a_pass_of_employers_own_postings_reads_no_screen_of_employers(js, monkeypatch):
    calls = _spy_screen(monkeypatch)
    async with db.session_factory()() as session:
        await _world(session, OWNER)
        rows = (await session.scalars(select(JobPosting).where(JobPosting.ats == ats.JOB_SITE))).all()
        for posting in rows:
            posting.ats = EXAMPLE_SYSTEM
        await session.commit()
        await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
    assert calls == []


async def test_a_pass_with_a_job_boards_posting_reads_the_screen_once(js, monkeypatch):
    calls = _spy_screen(monkeypatch)
    async with db.session_factory()() as session:
        await _world(session, OWNER)
        await session.commit()
        await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
    assert calls == [1]


async def test_a_posting_that_became_a_job_boards_after_its_ids_were_read_is_screened(js, monkeypatch):
    """Read again as it is when its slice is judged, a posting that is a job board's then is asked of the screen."""
    from tests.jobsearch.test_employer_screen import _card, _read_employer

    calls = _spy_screen(monkeypatch)
    async with db.session_factory()() as session:
        await _read_employer(session)
        session.add(_card("Northwind Cooperative", "1", system=EXAMPLE_SYSTEM))
        await session.commit()
        real = sift._read

        async def read(session, ids, *, fresh):
            async with db.session_factory()() as other:
                posting = (await other.scalars(select(JobPosting).where(JobPosting.ext_id == "1"))).one()
                posting.ats = ats.JOB_SITE
                await other.commit()
            return await real(session, ids, fresh=fresh)

        monkeypatch.setattr(sift, "_read", read)
        result = await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
    assert calls == [1] and result["stopped"] == {employer_screen.REASON: 1}


async def test_the_rules_kept_for_every_pass_see_a_groups_board_as_the_whole_records_do(js):
    """B18: regate, the deck gate and gate_facts use the kept rules; a posting a group's board holds that names the
    parent's company is the parent's on those rules as on sift's."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria={**PROFILE["criteria"], **NO_SCREEN})
        made = await _employers(session, OWNER)
        mer = made["Meridian Labs"]
        profile = await profile_store.current(session, OWNER)
        whole = await gating.rules(session, OWNER, profile, today=NOW.date())
        kept = await gating.rules(session, OWNER, today=NOW.date())
        assert kept.index.group_boards == whole.index.group_boards
        got, want = kept.index.of(mer.id, "Holdingco"), whole.index.of(mer.id, "Holdingco")
        assert want is not None and want.name == "Holdingco"
        assert got is not None and got.id == want.id
