"""The filter builds the index of the owner's roles only from the roles a posting of its run could be one of
(`same_role.known_roles_for`), and trains the classifier only when a posting is first to be rated (docs/PRD.md 28.10;
the owner, 2026-12-10: no cache, and exactly the same verdicts). Synthetic data only."""

import random
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select

from app import db
from app.jobsearch.employers import core as employers
from app.jobsearch.fit import classifier
from app.jobsearch.gating import sift
from app.jobsearch.models import ADDED_LINK, ORIGIN_OWNER, Employer, JobPosting, Opportunity
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import same_role
from app.jobsearch.profile import store as profile_store
from tests.jobsearch.test_sift import PlacesPage, _fetcher, _wd
from tests.jobsearch.text_layers import enter_texts, holding
from tests.support import EXAMPLE_SYSTEM, NO_SCREEN, OWNER, PROFILE, load_profile

NOW = datetime(2026, 12, 10, 5, 30, tzinfo=UTC)
LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _nothing_kept():
    classifier.clear_cache()
    yield
    classifier.clear_cache()


# --- the world: roles written every way the index knows, and writings of them ---------------------------------------


def _role(owner, n, company, title, created=None, **more):
    return Opportunity(**{
        "owner": owner, "slug": f"{owner}-{n}", "company": company, "title": title,
        "match_key": f"{company or ''} | {title}".lower(), "fit": 3, "origin": "scout",
        "created_at": created or LONG_AGO + timedelta(minutes=n), **more})


async def _seed_roles(session, owner, filler: int = 120) -> dict:
    """Roles for every rule, and filler roles of other companies. Returns the ids by name."""
    fab = await employers.find_or_make(session, owner, "Fabrikam")
    north = await employers.find_or_make(session, owner, "Northwind Traders")
    north.aliases = ["NW Trading"]
    muller = await employers.find_or_make(session, owner, "Müller GmbH")
    piped = await employers.find_or_make(session, owner, "Pipe|Co")
    roles = {
        "plain": _role(owner, 1, "Fabrikam", "Director, Programs", employer_id=fab.id,
                       url="https://jobs.example.test/fab/48213"),
        "other_writing": _role(owner, 2, "Fabrikam, Inc.", "Director - Programs (Remote)", employer_id=fab.id),
        "stale_key": _role(owner, 3, "Acme", "Lead", match_key="old name|old title"),
        "north": _role(owner, 4, "Northwind Traders", "Senior Manager, Delivery", employer_id=north.id),
        "same_id_other_firm": _role(owner, 5, "Other Firm", "Chef", url="https://jobs.example.test/fab/48213"),
        "added": _role(owner, 6, ADDED_LINK, "Added", origin=ORIGIN_OWNER, url="https://jobs.example.test/p/99887766"),
        "empty_company": _role(owner, 8, "", "Blank Role", match_key="|blank role"),
        "pipe": _role(owner, 9, "Pipe|Co", "Analyst", employer_id=piped.id),
        "umlaut": _role(owner, 10, "Müller GmbH", "Leiter Programme", employer_id=muller.id),
        # two roles that hold one writing, made at one instant, with the ids set so the lower one is the first adder
        "tie_low": _role(owner, 11, "Tiefirm", "Head of Programs", created=LONG_AGO),
        "tie_high": _role(owner, 12, "Tiefirm", "Head - Programs", created=LONG_AGO),
    }
    base = uuid.uuid4().int & ~0xFFFF  # the lower id is made first, whatever the owner
    roles["tie_low"].id, roles["tie_high"].id = uuid.UUID(int=base + 5), uuid.UUID(int=base + 9)
    session.add_all(roles.values())
    session.add_all([_role(owner, 100 + n, f"Filler {n % 40}", f"Filler Role {n}", employer_id=fab.id if n % 200 == 0
                           else None, url=f"https://jobs.example.test/filler/{700000 + n}") for n in range(filler)])
    await session.flush()
    return {name: role.id for name, role in roles.items()}


def _writings() -> list[tuple]:
    """What postings of that world ask by: (company, title, stored key, links)."""
    return [
        ("Fabrikam", "Director, Programs", "fabrikam|director, programs", ()),
        ("Fabrikam", "Director Programs", None, ()),
        ("Fabrikam LLC", "Director - Programs (Remote)", "stale|key", ()),
        ("Fabrikam", "Chef", None, ("https://www.jobs.example.test/fab/48213?utm=x",)),
        ("Fabrikam", "Unrelated Title", "fabrikam|chef", ()),
        ("Other Firm", "Cook", None, ("https://jobs.example.test/fab/48213",)),
        ("Acme", "Lead", "old name|old title", ()),
        ("Acme", "Another Lead", "old name|old title", ()),
        ("Zeta", "Lead", "acme|lead", ()),
        ("NW Trading", "Senior Manager, Delivery", None, ()),
        ("Northwind", "Senior Manager Delivery", None, ()),
        ("Anyone", "Added", None, ("https://jobs.example.test/p/99887766",)),
        (None, "Nameless Role", None, ()),
        ("", "Blank Role", "|blank role", ()),
        ("Pipe|Co", "Analyst", None, ()),
        ("Pipe", "Co|Analyst", None, ()),
        ("Müller GmbH", "Leiter Programme", None, ()),
        ("Muller GmbH", "Leiter Programme", None, ()),
        ("Tiefirm", "Head of Programs", None, ()),
        ("Tiefirm", "Head - Programs", None, ()),
        ("Filler 3", "Filler Role 3", None, ("https://jobs.example.test/filler/700003",)),
        ("Nobody", "Nothing At All", None, ("https://jobs.example.test/none/1234567",)),
        ("Fabrikam", "Filler Role 7", None, ()),
    ]


async def _whole(session, owner) -> same_role.Known[uuid.UUID]:
    """The index of every role the owner has and every name its employer goes by, as the answer to compare with."""
    rows = (await session.execute(select(*same_role._ROLE_COLUMNS).where(Opportunity.owner == owner).order_by(
        Opportunity.created_at, Opportunity.id))).all()
    called = {row.id: [str(name) for name in (row.name, *(row.aliases or [])) if name] for row in (
        await session.execute(select(Employer.id, Employer.name, Employer.aliases).where(Employer.owner == owner)))}
    known: same_role.Known[uuid.UUID] = same_role.Known()
    await same_role._put_in(known, rows, called)
    return known


async def _both(session, asked) -> tuple[same_role.Known, same_role.Known]:
    return await _whole(session, OWNER), await same_role.known_roles_for(session, OWNER, asked)


async def test_the_narrowed_index_answers_every_writing_as_the_whole_index_does(js):
    async with db.session_factory()() as session:
        ids = await _seed_roles(session, OWNER)
        pool = _writings()
        rng = random.Random(7)
        subsets = [pool] + [rng.sample(pool, rng.randint(1, 8)) for _ in range(60)]
        found = set()
        for subset in subsets:
            whole, narrow = await _both(session, subset)
            for company, title, key, links in subset:
                got = narrow.find(company, title, links, key=key)
                assert got == whole.find(company, title, links, key=key), (company, title, key, links)
                found.add(got)
        assert {ids[name] for name in ("plain", "other_writing", "stale_key", "north", "added",
                                       "empty_company", "pipe", "umlaut", "tie_low")} <= found, (
            "the world does exercise each rule")


async def test_the_first_of_two_roles_made_at_one_instant_keeps_the_key_they_share(js):
    async with db.session_factory()() as session:
        ids = await _seed_roles(session, OWNER, filler=0)
        asked = [("Tiefirm", "Head of Programs", None, ())]
        whole, narrow = await _both(session, asked)
        assert narrow.find(*asked[0][:2], (), key=None) == whole.find("Tiefirm", "Head of Programs") == ids["tie_low"]


async def test_a_role_that_is_known_only_by_another_name_of_its_employer_is_in_the_narrowed_index(js):
    async with db.session_factory()() as session:
        ids = await _seed_roles(session, OWNER, filler=0)
        asked = [("NW Trading", "Senior Manager, Delivery", None, ())]
        whole, narrow = await _both(session, asked)
        assert whole.find("NW Trading", "Senior Manager, Delivery") == ids["north"]
        assert narrow.find("NW Trading", "Senior Manager, Delivery") == ids["north"]


async def test_a_posting_the_index_was_not_made_for_is_not_answered_but_the_one_it_was_made_for_is(js):
    async with db.session_factory()() as session:
        ids = await _seed_roles(session, OWNER)
        narrow = await same_role.known_roles_for(session, OWNER, [("Fabrikam", "Director, Programs", None, ())])
        assert narrow.find("Fabrikam", "Director, Programs") == ids["plain"]
        assert narrow.find("Acme", "Lead", key="old name|old title") is None, "the roles of the pass only"


async def test_a_role_made_between_two_passes_is_in_the_second_pass_index(js):
    async with db.session_factory()() as session:
        asked = [("Latecomer", "Staff Engineer", None, ())]
        await _seed_roles(session, OWNER, filler=0)
        assert (await same_role.known_roles_for(session, OWNER, asked)).find("Latecomer", "Staff Engineer") is None
        late = _role(OWNER, 500, "Latecomer", "Staff Engineer")
        session.add(late)
        await session.flush()
        assert (await same_role.known_roles_for(session, OWNER, asked)).find("Latecomer", "Staff Engineer") == late.id


async def test_more_postings_than_a_statement_takes_give_the_whole_indexs_answers(js, monkeypatch):
    monkeypatch.setattr(same_role, "AT_ONCE", 7)
    async with db.session_factory()() as session:
        await _seed_roles(session, OWNER, filler=60)
        asked = _writings() + [(f"Filler {n % 40}", f"Filler Role {n}", None, ()) for n in range(60)]
        whole, narrow = await _both(session, asked)
        sizes = []

        def noted(_conn, _cursor, statement, parameters, _context, _many):
            if "js_opportunities" in statement:
                sizes.append(len(parameters))

        engine = db.engine().sync_engine
        event.listen(engine, "before_cursor_execute", noted)
        try:
            narrow = await same_role.known_roles_for(session, OWNER, asked)
        finally:
            event.remove(engine, "before_cursor_execute", noted)
        assert max(sizes) <= 8, sizes
        for company, title, key, links in asked:
            assert narrow.find(company, title, links, key=key) == whole.find(company, title, links, key=key)


def test_every_key_the_index_makes_has_a_tag_the_narrowing_has_a_rule_for():
    for company, title, key, links in _writings():
        for made in same_role.Known._keys(company, title, list(links), key):
            assert made[:2] in same_role._KEY_TAGS, made


async def test_a_pass_of_five_postings_reads_a_small_fraction_of_a_large_table_of_roles(js):
    async with db.session_factory()() as session:
        await _seed_roles(session, OWNER, filler=3000)
        asked = [("Fabrikam", "Director, Programs", None, ()), ("Acme", "Lead", "old name|old title", ()),
                 ("Nobody", "Nothing At All", None, ()), ("Filler 3", "Filler Role 3", None, ()),
                 ("Zeta", "Lead", None, ())]
        rows = []
        real = same_role._put_in

        async def put_in(known, got, called):
            rows.append(len(got))
            return await real(known, got, called)

        same_role._put_in = put_in
        try:
            await same_role.known_roles_for(session, OWNER, asked)
        finally:
            same_role._put_in = real
        total = len((await session.scalars(select(Opportunity.id).where(Opportunity.owner == OWNER))).all())
    assert total > 3000 and rows[0] < total / 20, f"{rows[0]} of {total} roles were built into the index"


# --- the filter, whole, old path and new ----------------------------------------------------------------------------


def _posting(owner, employer, ext_id, title, company=None, **more):
    more = {"location": "Remote", "work_mode": "remote", "links": [], **more}
    text = more.pop("text", None)
    return holding(JobPosting(owner=owner, employer_id=employer.id, ats=EXAMPLE_SYSTEM, ext_id=ext_id,
                              company=company or employer.name, title=title, first_seen=NOW, last_seen=NOW, **more),
                   text)


LIKED = ["Director of Governance and Risk", "Governance Risk Program Lead", "Risk and Compliance Program Director",
         "Head of Risk Governance", "Compliance Program Manager, Governance", "Governance Lead, Enterprise Risk"]
DISLIKED = ["Warehouse Packing Associate", "Payroll Specialist", "Forklift Operator", "Packing Line Associate",
            "Retail Sales Associate", "Warehouse Forklift Lead"]
BODY = "You will lead the work with partners across the business and report to the leadership team."


async def _world(session, owner, *, history=True, n_extra=0):
    """The roles, a history the classifier learns from, and postings that are duplicates, stopped or rated."""
    await load_profile(session, owner, criteria={**PROFILE["criteria"], **NO_SCREEN},
                       settings={**PROFILE["settings"], "classifier_min_examples": 6})
    await _seed_roles(session, owner)
    if history:
        for i, title in enumerate(LIKED * 2):
            session.add(_role(owner, 900 + i, f"Liked {i}", title, status="applied", description=BODY))
        for i, title in enumerate(DISLIKED * 2):
            session.add(_role(owner, 950 + i, f"Disliked {i}", title, status="withdrew", ended_reason="i_passed",
                              description=BODY))
    fab = await employers.find_or_make(session, owner, "Fabrikam")
    session.add_all([
        _posting(owner, fab, "dup1", "Director, Programs"),
        _posting(owner, fab, "dup2", "Director Programs"),
        _posting(owner, fab, "dup3", "Chef", links=["https://www.jobs.example.test/fab/48213?x=1"]),
        _posting(owner, fab, "stopped", "Governance Risk Director", location="Greater Gotham", work_mode="onsite"),
        _posting(owner, fab, "rated1", "Director of Governance and Risk Programs", text=BODY),
        _posting(owner, fab, "rated2", "Payroll Clerk", text=BODY),
        _posting(owner, fab, "alias", "Senior Manager, Delivery", company="NW Trading"),
        _posting(owner, fab, "stale", "Lead", company="Acme", match_key="old name|old title"),
        _posting(owner, fab, "tie", "Head of Programs", company="Tiefirm"),
        *[_posting(owner, fab, f"x{n}", f"Governance Fellow {n}", text=BODY) for n in range(n_extra)]])
    await enter_texts(session)
    await session.flush()


def _to_nine(prob):
    """A rating to nine places: the model's sums are taken in the order of the postings' random ids, and two worlds with
    ids of their own differ in the last digit or two."""
    return None if prob is None else round(prob, 9)


def _outcome(result, rows) -> dict:
    return {"looked_at": result["looked_at"], "stopped": result["stopped"], "routes": result["routes"],
            "candidates": sorted((c["posting"].ext_id, c["why"], c["route"], _to_nine(c["prob"]))
                                 for c in result["candidates"]),
            "rows": {p.ext_id: (p.filtered_by, p.route, _to_nine(p.fit_prob), p.route_why,
                                p.opportunity_id is not None) for p in rows}}


async def _sifted(session, owner, chunk=None, monkeypatch=None):
    if chunk:
        monkeypatch.setattr(sift, "CHUNK", chunk)
    profile = await profile_store.current(session, owner)
    result = await sift.sift(session, owner, profile, now=NOW)
    rows = (await session.scalars(select(JobPosting).where(JobPosting.owner == owner))).all()
    return _outcome(result, rows)


async def _old_and_new(monkeypatch, chunk=None, **world):
    """The same world for two owners: the first filtered as built now, the second with the whole index of roles and
    the model trained at the start (the chunk made small, for the second, so it always trains first)."""
    async with db.session_factory()() as session:
        await _world(session, OWNER, **world)
        await _world(session, "other-owner", **world)
        await session.commit()
        new = await _sifted(session, OWNER, chunk, monkeypatch)

        async def whole(session, owner, asked):
            return await _whole(session, owner)

        monkeypatch.setattr(same_role, "known_roles_for", whole)
        old = await _sifted(session, "other-owner", chunk, monkeypatch)
    return new, old


async def test_the_filter_gives_the_verdicts_the_whole_index_gave_with_a_model(js, monkeypatch):
    new, old = await _old_and_new(monkeypatch)
    assert new == old
    assert new["stopped"]["already a role"] == 6 and new["candidates"], "duplicates, a stop and rated postings"
    assert any(prob is not None for *_x, prob in new["candidates"]), "the model rated them"


async def test_the_filter_gives_the_verdicts_the_whole_index_gave_with_no_history(js, monkeypatch):
    new, old = await _old_and_new(monkeypatch, history=False)
    assert new == old and all(prob is None for *_x, prob in new["candidates"])


async def test_a_run_of_several_slices_gives_the_same_verdicts_as_one_slice(js, monkeypatch):
    new, old = await _old_and_new(monkeypatch, chunk=3, n_extra=6)
    assert new == old
    async with db.session_factory()() as session:
        await _world(session, "third-owner", n_extra=6)
        await session.commit()
        monkeypatch.undo()
        one = await _sifted(session, "third-owner")
    assert one == new, "a run of one slice, which trains when it first rates, and runs of several, which train first"


async def test_a_posting_renamed_after_its_ids_were_read_is_asked_about_by_its_new_name(js, monkeypatch):
    """The postings are read again as they are when their slice is judged: one retitled meanwhile is looked up under the
    title it has then, as the whole index would have."""
    async with db.session_factory()() as session:
        await _world(session, OWNER)
        await session.commit()
        real = sift._read

        async def read(session, ids, *, fresh):
            async with db.session_factory()() as other:
                posting = (await other.scalars(select(JobPosting).where(JobPosting.ext_id == "rated2"))).one()
                posting.company, posting.title, posting.match_key = "Acme", "Lead", "old name|old title"
                await other.commit()
            return await real(session, ids, fresh=fresh)

        monkeypatch.setattr(sift, "_read", read)
        result = await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
        renamed = (await session.scalars(select(JobPosting).where(JobPosting.ext_id == "rated2"))).one()
    assert renamed.opportunity_id is not None and result["stopped"]["already a role"] == 7


# --- the model is trained when a posting is first rated ---------------------------------------------------------------


def _counting(monkeypatch) -> list:
    trained: list = []
    real = classifier.train

    async def train(*args, **more):
        trained.append(1)
        return await real(*args, **more)

    monkeypatch.setattr(classifier, "train", train)
    return trained


async def test_a_run_whose_postings_are_all_roles_or_stopped_trains_no_model(js, monkeypatch):
    trained = _counting(monkeypatch)
    async with db.session_factory()() as session:
        await _world(session, OWNER)
        await session.execute(JobPosting.__table__.delete().where(JobPosting.ext_id.in_(["rated1", "rated2", "alias",
                                                                                         "stale", "tie"])))
        await session.commit()
        result = await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
    assert result["looked_at"] == 4 and result["routes"] == {"roles": 0} and trained == [] and result["model"] is None


async def test_a_run_with_one_posting_to_rate_trains_the_model_once(js, monkeypatch):
    trained = _counting(monkeypatch)
    async with db.session_factory()() as session:
        await _world(session, OWNER)
        await session.execute(JobPosting.__table__.delete().where(JobPosting.ext_id.in_(["rated2", "alias", "stale",
                                                                                         "tie", "stopped"])))
        await session.commit()
        result = await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
    assert trained == [1] and result["model"] is not None
    assert [c["posting"].ext_id for c in result["candidates"]] == ["rated1"]
    assert result["candidates"][0]["prob"] is not None


async def test_a_run_of_several_slices_trains_before_the_first_slice_writes(js, monkeypatch):
    monkeypatch.setattr(sift, "CHUNK", 3)
    events: list[str] = []
    real_train, real_write = classifier.train, sift._write

    async def train(*args, **more):
        events.append("train")
        return await real_train(*args, **more)

    def write(*args, **more):
        events.append("write")
        return real_write(*args, **more)

    monkeypatch.setattr(classifier, "train", train)
    monkeypatch.setattr(sift, "_write", write)
    async with db.session_factory()() as session:
        await _world(session, OWNER, n_extra=4)
        await session.commit()
        await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
    assert events[0] == "train" and events.count("train") == 1 and events.count("write") == 13


async def test_a_run_that_reads_places_trains_before_it_reads_them(js, monkeypatch):
    events: list[str] = []
    real_train, real_read = classifier.train, postings.read_places

    async def train(*args, **more):
        events.append("train")
        return await real_train(*args, **more)

    async def read_places(*args, **more):
        events.append("places")
        return await real_read(*args, **more)

    monkeypatch.setattr(classifier, "train", train)
    monkeypatch.setattr(postings, "read_places", read_places)
    page = PlacesPage({"far": {"location": "Gotham, NY", "work_mode": "onsite", "text": "Far text."}})
    from app.jobsearch import adapters
    monkeypatch.setattr(adapters, "ADAPTERS", {"tenantone": page})
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria={**PROFILE["criteria"], **NO_SCREEN})
        hooli = await employers.find_or_make(session, OWNER, "Hooli")
        session.add(_wd(hooli, "far", "2 Locations"))
        await session.flush()
        await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW, fetch=_fetcher(), reads=5)
    assert page.asked and events[:2] == ["train", "places"]
