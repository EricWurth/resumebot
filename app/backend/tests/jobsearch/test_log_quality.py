"""The night log's data-quality lines: a role closed by code (`closure`, the first 20 of a pass and then "and N
more"), a re-gate (`regate.run`, with its cause, rule versions and gates), an employer merge (`employer.merge`, a
WARNING when roles moved and the hard pass gated some out) and rows deleted through the session (`rows.deleted`: counts
by class, ids and caller only, a WARNING from 25). Everything is made up."""

import logging
import uuid

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import records as employer_records
from app.jobsearch.gating import regate, sift
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import live, quiet
from app.jobsearch.profile import store as profile_store
from app.models.work import Notification
from tests.employer_builders import make_employer, make_posting, make_role
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_regate import NOW, TODAY, posting, role
from tests.support import OWNER, load_profile

NIGHT = "app.night"
assert live  # its session hooks (the delete audit) are registered when it is imported


def _lines(caplog, prefix: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name.startswith(NIGHT) and r.getMessage().startswith(prefix)]


def _noise_role(n: int, employer: uuid.UUID) -> Opportunity:
    return Opportunity(owner=OWNER, slug=f"c{n}", company="Acme", title=f"Analyst {n}", status=stages.FOLLOWUP_NEEDED,
                       match_key=f"acme|analyst {n}", origin="scout", fit=3, employer_id=employer)


async def test_a_pass_says_its_first_twenty_closures_and_then_how_many_more(js, caplog):
    caplog.set_level(logging.INFO, logger=NIGHT)
    async with db.session_factory()() as session:
        employer = (await make_employer(session, "Acme")).id
        rows = [_noise_role(n, employer) for n in range(23)]
        session.add_all(rows)
        await session.flush()
        quiet.begin_pass()
        for row in rows:
            await quiet.end_role(
                session, OWNER, row, reason=stages.NOISE, event="noise_closed", sentence="Closed.", detail="why",
                path="page_gone", evidence={"host": "jobs.example.test", "why": "gone"})
        quiet.end_pass()
    said = _lines(caplog, "closure ")
    assert len(said) == quiet.CLOSURE_LINES
    first = said[0].getMessage()
    assert "was=followup_needed" in first and "to=gone_quiet" in first and "path=page_gone" in first
    assert "reason=noise" in first and "host=jobs.example.test" in first and "employer8=" in first
    assert "Analyst" not in first and "Acme" not in first, "no title or employer name on an INFO line"
    (more,) = _lines(caplog, "closure.more")
    assert "n=3" in more.getMessage()


async def test_a_closure_with_no_named_path_is_told_by_its_end_reason(js, caplog):
    caplog.set_level(logging.INFO, logger=NIGHT)
    async with db.session_factory()() as session:
        row = _noise_role(99, (await make_employer(session, "Acme")).id)
        session.add(row)
        await session.flush()
        quiet.begin_pass()
        await quiet.end_role(session, OWNER, row, reason=stages.POSTING_GONE, event="posting_removed",
                             sentence="Gone.", detail=None)
        quiet.end_pass()
    (said,) = _lines(caplog, "closure ")
    assert "path=posting_gone" in said.getMessage()
    assert not _lines(caplog, "closure.more")


async def test_a_regate_says_every_cause_with_its_rule_versions_and_what_each_gate_stopped(js, caplog):
    caplog.set_level(logging.INFO, logger=NIGHT)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates={
            "location": {"remote": {"on": True}}, "compensation": {"amount": 95_000, "against": "maximum"}})
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add_all([posting(fab, "low", 80_000), role("low", stages.SECOND_IMPRESSION, 80_000),
                         role("ok", stages.SECOND_IMPRESSION, 200_000)])
        await session.flush()
        await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
        await regate.run(session, OWNER, cause="Hard pass was saved", today=TODAY)
    (said,) = _lines(caplog, "regate.run")
    text = said.getMessage()
    assert 'cause="Hard pass was saved"' in text and "hard_pass=1" in text and "criteria=" in text
    assert "roles_stopped=1" in text and "by_gate=compensation:1" in text and "locked=0" in text


async def test_a_dry_run_of_the_regate_says_nothing(js, caplog):
    caplog.set_level(logging.INFO, logger=NIGHT)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates={"location": {"remote": {"on": True}}})
        await regate.run(session, OWNER, cause="a plan", today=TODAY, dry_run=True)
    assert not _lines(caplog, "regate.run")


@pytest.mark.usefixtures("example_world")
async def test_a_merge_that_moved_roles_and_gated_some_out_is_a_warning(js, caplog):
    caplog.set_level(logging.INFO, logger=NIGHT)
    async with db.session_factory()() as session:
        keep = await make_employer(session, "Harbor Mutual")
        away = await make_employer(session, "Harbor Mutual Insurance", gated=True, gated_reason="never again")
        session.add_all([make_role(keep, "Director A"), make_role(away, "Director C"), make_posting(away, "p1")])
        await session.commit()
        keep_id, away_id = keep.id, away.id
    async with db.session_factory()() as session:
        await employer_records.merge(session, OWNER, keep_id, away_id, why="a test")
        await session.commit()
    (said,) = _lines(caplog, "employer.merge")
    text = said.getMessage()
    assert said.levelno == logging.WARNING
    assert f"keep={str(keep_id)[:8]}" in text and f"away={str(away_id)[:8]}" in text and "by=owner" in text
    assert "roles=1" in text and "postings=1" in text and "before=1/0/0" in text and "after=2/1/0" in text
    assert "gated_out=2" in text and "Harbor" not in text


@pytest.mark.usefixtures("example_world")
async def test_a_plain_merge_is_an_info_line(js, caplog):
    caplog.set_level(logging.INFO, logger=NIGHT)
    async with db.session_factory()() as session:
        keep = await make_employer(session, "Harbor Mutual")
        away = await make_employer(session, "Harbor Mutual Insurance")
        session.add(make_role(away, "Director C"))
        await session.commit()
        keep_id, away_id = keep.id, away.id
    async with db.session_factory()() as session:
        await employer_records.merge(session, OWNER, keep_id, away_id, why="a test")
        await session.commit()
    (said,) = _lines(caplog, "employer.merge")
    assert said.levelno == logging.INFO and "gated_out=0" in said.getMessage()


async def _delete(count: int) -> None:
    async with db.session_factory()() as session:
        session.add_all([Notification(owner=OWNER, kind="info", title=f"made up {n}") for n in range(count)])
        await session.commit()
    async with db.session_factory()() as session:
        for row in (await session.scalars(select(Notification))).all():
            await session.delete(row)
        await session.commit()


async def test_deleted_rows_are_counted_by_class_with_ids_and_the_caller_only(js, caplog):
    caplog.set_level(logging.INFO, logger=NIGHT)
    await _delete(7)
    (said,) = _lines(caplog, "rows.deleted")
    text = said.getMessage()
    assert said.levelno == logging.INFO and "cls=Notification" in text and "count=7" in text
    assert "caller=" in text and "sqlalchemy" not in text, "the caller is never the library's"
    ids = text.split("ids=")[1].split(" ")[0].split(",")
    assert len(ids) == 5 and all(len(i) == 8 for i in ids), "the first five ids, short"
    assert "made up" not in text, "no row content"


async def test_a_commit_that_deletes_25_rows_of_a_class_is_a_warning(js, caplog):
    caplog.set_level(logging.INFO, logger=NIGHT)
    await _delete(25)
    (said,) = _lines(caplog, "rows.deleted")
    assert said.levelno == logging.WARNING and "count=25" in said.getMessage()


async def test_a_rolled_back_delete_says_nothing(js, caplog):
    caplog.set_level(logging.INFO, logger=NIGHT)
    async with db.session_factory()() as session:
        session.add(Notification(owner=OWNER, kind="info", title="made up"))
        await session.commit()
    async with db.session_factory()() as session:
        for row in (await session.scalars(select(Notification))).all():
            await session.delete(row)
        await session.flush()
        await session.rollback()
    assert not _lines(caplog, "rows.deleted")
