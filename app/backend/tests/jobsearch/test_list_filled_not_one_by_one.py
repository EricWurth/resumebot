"""A posting of a job system whose list carries the texts waits for its board's read, and is not read one by one
(docs/PRD.md 28.8a; the owner, 2026-12-08: "yes, A and B"). The one-by-one read of a text (the worker beside the boards,
`texts_first`, and the step after them) leaves such a posting alone until its board has been read with the list that
carries the texts; one that read left without a text is read one by one as before, and a system whose list carries
none is unchanged. The stand-in job system of the tests; nothing is asked of the network."""

import asyncio

import pytest

from app import db
from app.jobsearch import actions
from app.jobsearch.fetch import groups, polite
from app.jobsearch.postings import list_text, texts_first
from tests.jobsearch.test_list_carries_texts import FIRST, Host, _acme, _passed_the_gates, _read, _row
from tests.support import OWNER


@pytest.fixture(autouse=True)
def _clean_groups():
    groups._READY.clear()
    yield
    groups._READY.clear()


async def _held_before_the_list_carried_texts(session, host: Host):
    """A posting that passed the gates and has no text, whose board was read before the list carried texts: no mark
    of such a read is on the employer."""
    acme = await _acme(session)
    host.rows = [_row(FIRST, text=False)]
    await _read(session, host, acme, 0)
    await _passed_the_gates(session)
    acme.sources = {k: v for k, v in (acme.sources or {}).items() if k != list_text.MARK}
    await session.flush()
    return acme


async def test_the_worker_beside_the_boards_leaves_such_a_posting_to_its_board(js):
    host = Host()
    async with db.session_factory()() as session:
        await _held_before_the_list_carried_texts(session, host)
        await session.commit()
    assert await texts_first.owed_systems(OWNER) == {}, "it is not counted as owed by the one-by-one step"
    async with texts_first.alongside(OWNER, -1, host.fetcher()) as work:
        # a worker exists for every readable job system (PRD 28.5u) but finds nothing owed and reads nothing
        await asyncio.sleep(0.2)
        assert work is None or (work.tried == 0 and work.filled == 0)
    assert host.details() == []


async def test_the_step_after_the_boards_leaves_such_a_posting_to_its_board(js, monkeypatch):
    host = Host()
    monkeypatch.setattr(polite, "make", host.fetcher)
    async with db.session_factory()() as session:
        await _held_before_the_list_carried_texts(session, host)
        done = await actions.read_descriptions(session, None, {"owner": OWNER, "details_per_night": -1})
        assert done["filled"] == 0 and host.details() == []


async def test_after_its_board_was_read_without_its_text_it_is_read_one_by_one(js, monkeypatch):
    host = Host()
    monkeypatch.setattr(polite, "make", host.fetcher)
    async with db.session_factory()() as session:
        acme = await _held_before_the_list_carried_texts(session, host)
        await _read(session, host, acme, 1)  # the whole board again; its list gives this posting no text
        await session.commit()
    assert await texts_first.owed_systems(OWNER) != {}, "now owed one by one"
    async with texts_first.alongside(OWNER, -1, host.fetcher()):
        while not host.details():
            await asyncio.sleep(0.01)
    assert len(host.details()) == 1


async def test_the_step_after_the_boards_reads_it_once_its_board_was_read_without_its_text(js, monkeypatch):
    host = Host()
    monkeypatch.setattr(polite, "make", host.fetcher)
    async with db.session_factory()() as session:
        acme = await _held_before_the_list_carried_texts(session, host)
        await _read(session, host, acme, 1)
        done = await actions.read_descriptions(session, None, {"owner": OWNER, "details_per_night": -1})
        assert done["filled"] == 1 and len(host.details()) == 1


async def test_a_posting_first_seen_by_the_list_that_carries_texts_is_not_held_back(js, monkeypatch):
    host = Host()
    monkeypatch.setattr(polite, "make", host.fetcher)
    async with db.session_factory()() as session:
        acme = await _acme(session)
        host.rows = [_row(FIRST, text=False)]  # the list that carries texts gave this one none
        await _read(session, host, acme, 0)
        await _passed_the_gates(session)
        done = await actions.read_descriptions(session, None, {"owner": OWNER, "details_per_night": -1})
        assert done["filled"] == 1 and len(host.details()) == 1


async def test_a_job_system_whose_list_carries_no_texts_is_unchanged(js, monkeypatch):
    host = Host()
    monkeypatch.setattr(polite, "make", host.fetcher)
    monkeypatch.setattr(list_text, "carries", lambda system: False)
    async with db.session_factory()() as session:
        await _held_before_the_list_carried_texts(session, host)
        await session.commit()
        assert await texts_first.owed_systems(OWNER) != {}
        done = await actions.read_descriptions(session, None, {"owner": OWNER, "details_per_night": -1})
        assert done["filled"] == 1 and len(host.details()) == 1
