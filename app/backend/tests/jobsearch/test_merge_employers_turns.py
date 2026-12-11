"""How the employer merge pass reads and when it takes the writer's turn: the candidates are
read once when nothing is to be merged, the counts of roles are read from a covering index, and a pass with nothing to
merge and no question to close takes no turn. Every name here is made up."""


from sqlalchemy import event, select, text

from app import db
from app.inbox import service as inbox
from app.jobsearch import actions
from app.jobsearch.employers import pairs as employer_pairs
from app.jobsearch.employers import records as employer_records
from app.jobsearch.models import Employer, Opportunity
from app.models.work import Task
from tests.employer_builders import make_employer, make_role
from tests.support import OWNER, load_profile

NAME = "ix_js_opportunities_owner_employer_company"


async def _fixture(session) -> None:
    """One pair kept as two (alike names, no site), a via-tagged role, and nothing to merge."""
    await load_profile(session, OWNER)
    bright = await make_employer(session, "Brightwater")
    await make_employer(session, "Brightwater Insurance")
    other = await make_employer(session, "Hooli")
    session.add_all([make_role(bright, "Lead A"), make_role(other, "Lead B"),
                     make_role(other, "Lead C", company="Hooli (via Staffco)")])


def _spy_statements() -> tuple[list[str], object]:
    seen: list[str] = []

    def noted(_conn, _cursor, statement, _parameters, _context, _many):
        seen.append(statement)

    engine = db.engine().sync_engine
    event.listen(engine, "before_cursor_execute", noted)
    return seen, lambda: event.remove(engine, "before_cursor_execute", noted)


async def test_a_pass_with_nothing_to_merge_reads_the_candidates_once(js):
    async with db.session_factory()() as session:
        await _fixture(session)
        await session.commit()
    async with db.session_factory()() as session:
        assert await employer_pairs.settle(session, OWNER) == {"merged": 0}
        await session.commit()
    seen, stop = _spy_statements()
    try:
        async with db.session_factory()() as session:
            assert await employer_pairs.settle(session, OWNER) == {"merged": 0}
            await session.commit()
    finally:
        stop()
    counts = [s for s in seen if "GROUP BY" in s and "js_opportunities.employer_id" in s]
    tags = [s for s in seen if s.lstrip().upper().startswith("SELECT DISTINCT") and "js_opportunities" in s]
    assert len(counts) == 1, f"{len(counts)} counts of roles by employer"
    assert len(tags) == 1, f"{len(tags)} reads of the via-tagged roles"


async def test_the_counts_and_the_via_read_use_the_covering_index(js):
    async with db.session_factory()() as session:
        await _fixture(session)
        await session.commit()
        await session.execute(text("ANALYZE"))
        plans = []
        for statement in (
                select(Opportunity.employer_id, Opportunity.company).where(
                    Opportunity.owner == OWNER, Opportunity.employer_id.is_not(None),
                    Opportunity.company.ilike("%via%")).distinct(),
                select(Opportunity.employer_id, text("count(*)")).where(
                    Opportunity.owner == OWNER, Opportunity.employer_id.is_not(None))
                .group_by(Opportunity.employer_id)):
            compiled = statement.compile(compile_kwargs={"literal_binds": True})
            rows = (await session.execute(text("EXPLAIN QUERY PLAN " + str(compiled)))).all()
            plans.append("\n".join(str(r[-1]) for r in rows))
    via, counts = plans
    assert f"COVERING INDEX {NAME}" in via, via  # it reads the company: only this index holds it
    # The count reads no company, so the index made later for the status (migration 0187) covers it as well; which of
    # the two the planner takes on a tiny table is a tie its statistics decide.
    assert "COVERING INDEX ix_js_opportunities_owner_employer_" in counts, counts


async def _open_question(session) -> None:
    """A merge question an earlier release raised about the Brightwater pair, still open."""
    keep = (await session.scalars(select(Employer).where(Employer.name == "Brightwater Insurance"))).one()
    away = (await session.scalars(select(Employer).where(Employer.name == "Brightwater"))).one()
    await inbox.raise_task(session, OWNER, key=employer_pairs.pair_key(keep.id, away.id),
                           kind=employer_pairs.KIND_MERGE, title="same?", link=(employer_records.LINK, keep.id))


async def test_a_pass_with_nothing_to_merge_and_no_question_to_close_takes_no_writer_turn(js):
    async with db.session_factory()() as session:
        await _fixture(session)
        await session.commit()
    turns: list[float] = []
    db.turn_watchers.append(turns.append)
    try:
        async with db.session_factory()() as session:
            assert await actions.merge_employers(session, None, {"owner": OWNER}) == {"merged": 0}
    finally:
        db.turn_watchers.remove(turns.append)
    assert turns == [], "a pass with nothing to do took the writer's turn"


async def test_an_open_question_from_an_older_release_takes_the_turn_and_is_closed(js):
    async with db.session_factory()() as session:
        await _fixture(session)
        await _open_question(session)
        await session.commit()
    turns: list[float] = []
    db.turn_watchers.append(turns.append)
    try:
        async with db.session_factory()() as session:
            assert await actions.merge_employers(session, None, {"owner": OWNER}) == {"merged": 0}
            await session.commit()
    finally:
        db.turn_watchers.remove(turns.append)
    assert turns, "closing the question is a write"
    async with db.session_factory()() as session:
        (task,) = (await session.scalars(select(Task).where(Task.kind == employer_pairs.KIND_MERGE))).all()
        assert (task.state, task.answer) == ("skipped", employer_pairs.WITHDRAWN)


async def test_a_website_changed_after_the_reader_looked_is_judged_on_the_fresh_values(js, monkeypatch):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        one = await make_employer(session, "Initech", website="https://one.example.test")
        two = await make_employer(session, "Initech Labs", website="https://two.example.test")
        session.add_all([make_role(one, "Lead A"), make_role(two, "Lead B")])
        await session.commit()
        await inbox.raise_task(session, OWNER, key=employer_pairs.pair_key(one.id, two.id),
                               kind=employer_pairs.KIND_MERGE, title="same?")
        await session.commit()
    real = employer_pairs.nothing_to_settle

    async def looked(reader, owner):
        said = await real(reader, owner)
        assert said is False, "a question is open about the pair, so the turn is needed"
        async with db.session_factory()() as other:  # a writer gets in between the look and the turn
            for employer in (await other.scalars(select(Employer))).all():
                employer.website = "https://shared.example.test"
            await other.commit()
        return said

    monkeypatch.setattr(employer_pairs, "nothing_to_settle", looked)
    async with db.session_factory()() as session:
        assert await actions.merge_employers(session, None, {"owner": OWNER}) == {"merged": 1}
        await session.commit()
    async with db.session_factory()() as session:
        assert len((await session.scalars(select(Employer))).all()) == 1


async def test_one_mergeable_pair_and_one_pair_kept_as_two_give_one_merge_and_no_question(js):
    async with db.session_factory()() as session:
        await _fixture(session)
        one = await make_employer(session, "Initech", website="https://shared.example.test")
        two = await make_employer(session, "Initech Labs", website="https://shared.example.test")
        session.add_all([make_role(one, "Lead D"), make_role(two, "Lead E")])
        await session.commit()
    async with db.session_factory()() as session:
        assert await actions.merge_employers(session, None, {"owner": OWNER}) == {"merged": 1}
        await session.commit()
    async with db.session_factory()() as session:
        names = sorted(e.name for e in (await session.scalars(select(Employer))).all())
        assert len(names) == 4 and "Brightwater" in names and "Brightwater Insurance" in names
        tasks = (await session.scalars(select(Task).where(Task.kind == employer_pairs.KIND_MERGE))).all()
        assert tasks == []
