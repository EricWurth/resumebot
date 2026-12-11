"""The step that reads the texts of owed postings (PRD 39.6; the owner, 2026-12-08, after the bug hunt): a posting the
plain read cannot read (its job system is read only in the page browser) is neither stamped tried nor cleared of its
stale mark nor counted as a page with no text, since no request was made; a posting of a role that has ended (Gone
Quiet, Withdrew, Rejected, closed) is not owed a text, and is again when the role comes back; and postings with no
usable text are read before re-reads of postings that already hold text, the likeliest first inside each, the re-reads
counted apart in the night's `texts.end` line. Stand-ins for the readers; no network. Everything is made up."""

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import actions, adapters, stages
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import polite
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import JobPosting, Opportunity
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import list_text, texts_first
from tests.jobsearch.quiet_support import _role
from tests.jobsearch.text_layers import enter_texts, holding
from tests.support import EXAMPLE_SYSTEM, OWNER, load_profile

SEEN = datetime.now(UTC) - timedelta(days=2)
WHOLE = "The whole posting, as the job system gave it. " * 20
PAGE_ONLY = "page-only-system"


@dataclass
class Reader:
    order: list[str] = field(default_factory=list)
    page_only: bool = False

    async def detail(self, fetch, board, posting):
        self.order.append(posting["ext_id"])
        return {"text": WHOLE}


@pytest.fixture
def readers(monkeypatch):
    plain, browser_only = Reader(), Reader(page_only=True)
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: plain, PAGE_ONLY: browser_only})
    monkeypatch.setattr(list_text, "carries", lambda system: False)
    monkeypatch.setattr(polite, "make", lambda: Fetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0))
    return plain, browser_only


async def _posting(session, employer, ext_id: str, *, system: str = EXAMPLE_SYSTEM, role=None, text: str | None = None,
                   stale: bool = False, fit: float | None = None) -> JobPosting:
    row = holding(JobPosting(
        owner=OWNER, employer_id=employer.id, ext_id=ext_id, company="Acme", title=ext_id, ats=system,
        match_key=match_key("Acme", ext_id), first_seen=SEEN, last_seen=SEEN, links=[], filtered_at=SEEN,
        route="titles", url=f"https://jobs.example.test/{ext_id}", fit_prob=fit,
        opportunity_id=role.id if role else None, text_stale_at=SEEN if stale else None), text)
    session.add(row)
    return row


async def _employer(session, system: str = EXAMPLE_SYSTEM):
    await load_profile(session, OWNER)
    made = await employers.find_or_make(session, OWNER, "Acme")
    made.ats, made.board = system, {"slug": "acme"}
    await session.flush()
    return made


async def _owed_ids() -> set[str]:
    async with db.session_factory()() as session:
        rows = (await session.scalars(select(JobPosting).where(*postings.needing_text(OWNER)))).all()
        return {r.ext_id for r in rows}


async def test_a_page_only_posting_is_not_owed_a_plain_read(js, readers):
    async with db.session_factory()() as session:
        acme = await _employer(session, PAGE_ONLY)
        await _posting(session, acme, "page-only", system=PAGE_ONLY)
        await _posting(session, acme, "plain")
        await enter_texts(session)
        await session.commit()
    assert await _owed_ids() == {"plain"}


async def test_a_page_only_posting_a_read_was_asked_for_is_not_stamped_cleared_or_counted_no_text(js, readers):
    """Old: no request was made, yet the posting got `detail_at`, lost its stale mark and was counted `no_text`. New:
    the posting is as it was and the tally says `no_reader`."""
    async with db.session_factory()() as session:
        acme = await _employer(session, PAGE_ONLY)
        row = await _posting(session, acme, "page-only", system=PAGE_ONLY, text=WHOLE, stale=True)
        await enter_texts(session)
        await session.commit()
        told = await postings.fill_details_told(session, polite.make(), [row])
        await session.commit()
        await session.refresh(row)
        assert row.detail_at is None and row.text_stale_at is not None
    assert told.unfilled.get("no_text", 0) == 0 and told.unfilled["no_reader"] == 1


async def _with_role(status: str):
    async with db.session_factory()() as session:
        acme = await _employer(session)
        role = _role("r1", status)
        session.add(role)
        await session.flush()
        await _posting(session, acme, "of-a-role", role=role)
        await _posting(session, acme, "of-no-role")
        await enter_texts(session)
        await session.commit()


@pytest.mark.parametrize("status", [stages.GONE_QUIET, stages.WITHDREW, stages.REJECTED, stages.GATED_OUT])
async def test_the_posting_of_an_ended_role_is_not_owed_a_text(js, readers, status):
    await _with_role(status)
    assert await _owed_ids() == {"of-no-role"}


@pytest.mark.parametrize("status", [stages.APPLIED, stages.FIRST_IMPRESSION, stages.READY_TO_LAUNCH])
async def test_the_posting_of_a_role_in_play_is_owed_a_text(js, readers, status):
    await _with_role(status)
    assert await _owed_ids() == {"of-a-role", "of-no-role"}


async def test_a_revived_role_is_owed_its_posting_text_again(js, readers):
    await _with_role(stages.GONE_QUIET)
    assert await _owed_ids() == {"of-no-role"}
    async with db.session_factory()() as session:
        (role,) = (await session.scalars(select(Opportunity))).all()
        role.status = stages.FIRST_IMPRESSION
        await session.commit()
    assert await _owed_ids() == {"of-a-role", "of-no-role"}


async def _mixed() -> None:
    """A re-read with the best fit, never-read ones with worse fits, a thin snippet and a never-read with none."""
    async with db.session_factory()() as session:
        acme = await _employer(session)
        await _posting(session, acme, "reread", text=WHOLE, stale=True, fit=0.9)
        await _posting(session, acme, "never-low", fit=0.2)
        await _posting(session, acme, "snippet", text="short", fit=0.1)
        await _posting(session, acme, "never-high", fit=0.8)
        await _posting(session, acme, "never-none")
        await enter_texts(session)
        await session.commit()


async def test_never_read_postings_go_before_re_reads_the_likeliest_first_in_each(js, readers):
    """Old: ordered by fit alone, so a re-read with the best fit went first. New: those with no usable text first."""
    plain, _ = readers
    await _mixed()
    async with db.session_factory()() as session:
        await actions.read_descriptions(session, None, {"owner": OWNER, "details_per_night": -1})
    assert plain.order == ["never-high", "never-low", "snippet", "never-none", "reread"]


async def test_the_next_slice_of_a_group_puts_never_read_postings_before_re_reads(js, readers):
    await _mixed()
    work = texts_first.Worker(OWNER, polite.make(), None)
    slice_, _ = await work.next_slice(EXAMPLE_SYSTEM, set())
    assert [p.ext_id for p in slice_] == ["never-high", "never-low", "snippet", "never-none", "reread"]


async def test_the_texts_end_line_counts_re_reads_apart(js, readers, caplog):
    await _mixed()
    async with db.session_factory()() as session:
        with caplog.at_level(logging.INFO, logger="app.night"):
            await actions.read_descriptions(session, None, {"owner": OWNER, "details_per_night": -1})
    (end,) = [r.getMessage() for r in caplog.records if "texts.end" in r.getMessage()]
    assert "owed=5" in end and "rereads=1" in end
