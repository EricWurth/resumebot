"""The raw and the cleansed copy of a read, in shadow: every
read of a posting keeps exactly what was fetched, with its source, time and hash, and a cleansed copy stamped with the
cleaner's version; a cleaner version bump rebuilds the copies from raw with no fetch. Nothing reads them. Real
adapters over a mock transport; synthetic data only."""

import hashlib
import json
import zlib
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.adapters import _posting
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.models import CleansedPosting, Employer, JobPosting, Opportunity, RawPosting
from app.jobsearch.postings import cleanse, cleansed, raw_copies, role_postings
from app.jobsearch.postings import index as postings
from tests.builders import browser_card, browser_world, scan_hand_in
from tests.jobsearch.text_layers import list_carries_texts
from tests.support import EXAMPLE_SYSTEM, OWNER, POSTING_WORDS

NIGHT = datetime(2026, 10, 8, 5, 0, tzinfo=UTC)
ITEM = {"id": 11, "title": "Director of Programs", "location": {"name": "Remote"},
        "absolute_url": "https://boards.example.test/acme/jobs/11", "first_published": "2026-10-01T00:00:00Z",
        "content": "<p>Lead the programs team.</p><p>Pay range: $120,000 - $150,000 per year</p>"
                   "<p>Acme is an equal opportunity employer and does not discriminate against anyone.</p>"}


@pytest.fixture(autouse=True)
def _a_list_that_carries_its_texts(monkeypatch):
    list_carries_texts(monkeypatch, EXAMPLE_SYSTEM)


def _fetcher(board: dict, detail: dict | None = None) -> Fetcher:
    """Feedone's list answers `board`; the posting's own address answers `detail`; nothing else is there."""

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/boards/acme/jobs":
            return httpx.Response(200, json=board)
        if detail is not None and request.url.path == "/v1/boards/acme/jobs/11":
            return httpx.Response(200, json=detail)
        return httpx.Response(404)

    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(route)), per_host_seconds=0)


async def _acme(session):
    acme = await employers.find_or_make(session, OWNER, "Acme")
    acme.ats, acme.board = EXAMPLE_SYSTEM, {"slug": "acme"}
    await session.flush()
    return acme


async def _raw(session, kind: str | None = None) -> list[RawPosting]:
    q = select(RawPosting).order_by(RawPosting.seq)
    return list((await session.scalars(q.where(RawPosting.kind == kind) if kind else q)).all())


async def _cleansed(session) -> list[CleansedPosting]:
    """The cleansed copies, oldest first: by when each was made, then by its raw copy's place (copies made at one
    instant, in one test's clock, come in the order their raw copies were kept)."""
    return list((await session.scalars(select(CleansedPosting).outerjoin(
        RawPosting, RawPosting.id == CleansedPosting.raw_id).order_by(
        CleansedPosting.cleaned_at, RawPosting.seq.nulls_first()))).all())


# --- the raw copy ---------------------------------------------------------------------------------------------------


async def test_a_read_keeps_each_item_as_it_came_with_its_source_time_and_hash(js):
    async with db.session_factory()() as session:
        acme = await _acme(session)
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT)
        (raw,) = await _raw(session)
        body = raw_copies.body_of(ITEM)[0]
        assert raw.body == b"", "the page's bytes are not stored (W5): only their hash and size"
        assert raw.body_sha256 == hashlib.sha256(body).hexdigest() and raw.body_bytes == len(body)
        assert (raw.kind, raw.reader, raw.ext_id, raw.source_id) == ("item", f"adapter:{EXAMPLE_SYSTEM}", "11", acme.id)
        assert (raw.fetched_at, raw.http_status, raw.content_type) == (NIGHT, 200, "application/json")
        assert raw.url == ITEM["absolute_url"] and not raw.no_raw


async def test_the_same_bytes_again_write_nothing_and_a_changed_posting_adds_a_second_row(js):
    changed = {**ITEM, "title": "Head of Programs"}
    async with db.session_factory()() as session:
        await _acme(session)
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT)
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT + timedelta(days=1))
        assert len(await _raw(session)) == 1 and len(await _cleansed(session)) == 1
        await postings.refresh(session, OWNER, _fetcher({"jobs": [changed]}), now=NIGHT + timedelta(days=2))
        rows = await _raw(session)
        assert [r.parsed["title"] for r in rows] == [
            "Director of Programs", "Head of Programs"], "the history is kept"
        assert (await _cleansed(session))[-1].title == "Head of Programs"


async def test_a_posting_the_reader_gave_no_item_for_keeps_no_raw_copy(js):
    async with db.session_factory()() as session:
        acme = await _acme(session)
        plain = {"ext_id": "1", "title": "A", "location": None, "work_mode": None, "comp": None, "comp_min": None,
                 "comp_max": None, "posted": None, "url": None, "apply_url": None, "text": None, "department": None}
        counts = dict.fromkeys(("seen", "new", "closed", "reopened"), 0)
        listing = type("L", (), {"postings": [plain], "truncated": False, "note": None, "asked": None})()
        await postings.store(session, OWNER, listing, source_id=acme.id, ats_name=EXAMPLE_SYSTEM, company="Acme",
                             now=NIGHT, counts=counts)
        assert await _raw(session) == [] and counts["new"] == 1


async def test_a_recipes_item_says_which_recipe_version_read_it(js):
    async with db.session_factory()() as session:
        acme = await _acme(session)
        item = {"slug": "x-1", "name": "Programs Lead"}
        listed = _posting(raw=item, ext_id="x-1", title="Programs Lead", text="Lead programs.")
        counts = dict.fromkeys(("seen", "new", "closed", "reopened"), 0)
        listing = type("L", (), {"postings": [listed], "truncated": False, "note": None, "asked": None})()
        await postings.store(session, OWNER, listing, source_id=acme.id, ats_name="own_site", company="Acme",
                             now=NIGHT, counts=counts, reader="recipe:request", reader_version=3)
        (raw,) = await _raw(session)
        assert (raw.reader, raw.reader_version, raw.body_sha256) == (
            "recipe:request", 3, hashlib.sha256(raw_copies.body_of(item)[0]).hexdigest())


async def test_a_detail_answer_is_kept_as_the_bytes_the_site_sent_and_joins_the_item_in_the_cleansed_copy(js):
    listed = {k: v for k, v in ITEM.items() if k != "content"}
    detail = {**ITEM, "content": "<p>The whole description of the programs job.</p>"}
    async with db.session_factory()() as session:
        await _acme(session)
        await postings.refresh(session, OWNER, _fetcher({"jobs": [listed]}), now=NIGHT)
        posting = (await session.scalars(select(JobPosting))).one()
        assert (await postings.fill_details_told(session, _fetcher({"jobs": []}, detail), [posting], NIGHT)).filled == 1
        (answer,) = await _raw(session, "detail")
        sent = json.dumps(detail, ensure_ascii=False, separators=(",", ":")).encode()  # as httpx wrote the reply
        assert (answer.body, answer.body_sha256, answer.body_bytes) == (
            b"", hashlib.sha256(sent).hexdigest(), len(sent))
        assert answer.http_status == 200
        assert answer.url.endswith("/v1/boards/acme/jobs/11") and answer.reader == f"adapter:{EXAMPLE_SYSTEM}"
        current = (await _cleansed(session))[-1]
        assert current.raw_id == answer.id and len(current.from_raw) == 2
        assert current.title == "Director of Programs"
        assert current.text_clean == "The whole description of the programs job."


#: An employer's own career page that shows the whole posting: a line to each paragraph, past what a page must show.
OWN_PAGE = "https://careers.example.test/jobs/programs-lead"
OWN_PARAGRAPHS = [f"Paragraph {i} of the posting says one thing about the work and nothing else." for i in range(1, 21)]
OWN_WHOLE = "\n".join(OWN_PARAGRAPHS)
OWN_HTML = ("<html><head><title>Programs Lead - Acme Careers</title></head><body><main>"
            + "".join(f"<p>{p}</p>" for p in OWN_PARAGRAPHS) + "</main></body></html>")


async def test_a_detail_answer_that_came_with_no_reply_keeps_its_text_as_a_raw_copy_and_the_copy_holds_it_at_once(js):
    """Found when a role's own-site posting read whole stayed a snippet in the copy the stages read: an answer made of
    plain data (an employer's own page, a site recipe's detail) kept its text on the posting and no raw row, so the
    posting's newest raw copy was still the listing's snippet and a repair in the stage turn pushed the text across."""
    snippet = "Programs Lead\n6 Locations"

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "text/html"}, text=OWN_HTML)

    async with db.session_factory()() as session:
        employer = Employer(owner=OWNER, key="acme", name="Acme", ats="own_site", board={})
        role = Opportunity(owner=OWNER, slug="p", company="Acme", title="Programs Lead", match_key="acme|programs lead")
        session.add_all([employer, role])
        await session.flush()
        posting = JobPosting(owner=OWNER, employer_id=employer.id, ats="own_site", ext_id="own-1", company="Acme",
                             title="Programs Lead", match_key="acme|programs lead", url=OWN_PAGE,
                             first_seen=NIGHT, last_seen=NIGHT, links=[], opportunity_id=role.id)
        session.add(posting)
        await session.flush()
        await raw_copies._keep_report(session, posting, {"title": "Programs Lead", "text": snippet},
                                     reader="recipe:request", text=snippet, kind=raw_copies.ITEM, now=NIGHT)
        assert len((await cleansed.copy_of(session, OWNER, role.id)).text_clean) < cleansed.MIN_TEXT
        fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(route)), per_host_seconds=0)
        assert (await postings.fill_details_told(session, fetch, [posting], NIGHT)).filled == 1
        assert await raw_copies.raw_text(session, posting) == OWN_WHOLE, "the raw rows' text"
        assert (await cleansed.copy_of(session, OWNER, role.id)).text_clean == OWN_WHOLE
        newest = (await _raw(session, "detail"))[-1]
        assert newest.reader == "code:text" and newest.text == OWN_WHOLE and newest.body == b""
        assert newest.body_sha256 == hashlib.sha256(OWN_WHOLE.encode()).hexdigest()


# --- the cleansed copy ----------------------------------------------------------------------------------------------


async def test_the_cleansed_copy_is_stamped_with_the_cleaner_version_and_names_what_it_took_out(js):
    async with db.session_factory()() as session:
        await _acme(session)
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT)
        (c,) = await _cleansed(session)
        assert c.cleaner_version == cleanse.CLEANER_VERSION and c.employer == "Acme" and c.locations == ["Remote"]
        assert "equal opportunity" not in c.text_clean and "Lead the programs team." in c.text_clean
        assert [(r["rule"], r["lines"]) for r in c.removed] == [("equal_opportunity", 1)]
        assert "Pay range: $120,000" in c.text_clean and (c.pay_min, c.pay_max) == (120000, 150000)
        assert c.marks["pay"]["source"] == "code" and c.marks["pay"]["quote"].startswith("Pay range")


def test_a_line_with_a_pay_figure_is_never_taken_out_and_a_text_of_only_boilerplate_stays_whole():
    pay = ("We are an equal opportunity employer. The pay range is $91,000 - $108,000 a year, with health, dental "
           "and 401k.")
    text = "Lead the work.\n" + pay
    clean, removed = cleanse.strip_boilerplate(text)
    assert clean == text and removed == []
    only = "We are an equal opportunity employer and do not discriminate."
    assert cleanse.strip_boilerplate(only) == (only, [])


def test_benefits_and_how_to_apply_lines_are_named_and_the_duties_stay():
    text = ("Run the weekly review.\nWe offer health insurance, dental, vision and a 401k plan to every employee.\n"
            "To apply, send your resume to the careers page.\nOwn the budget.")
    clean, removed = cleanse.strip_boilerplate(text)
    assert clean == "Run the weekly review.\nOwn the budget."
    assert [r["rule"] for r in removed] == ["benefits", "how_to_apply"]


# --- what the owner's browser and the scout report ------------------------------------------------------------------


async def test_a_listing_the_browser_reported_is_kept_as_it_was_reported(js):
    await browser_world()
    card = browser_card(1, description=POSTING_WORDS)
    await scan_hand_in([card], now=NIGHT)
    async with db.session_factory()() as session:
        (raw,) = await _raw(session)
        assert (raw.reader, raw.kind, raw.no_raw) == ("browser", "item", False)
        assert raw.body == b"" and raw.body_bytes > 0, "kept as reported: its hash and size, not its bytes"
        assert raw.parsed["title"] == card["title"] and raw.text == POSTING_WORDS
        (c,) = await _cleansed(session)
        assert c.title == card["title"] and c.text_clean.startswith("Programs Lead")


async def test_a_later_list_read_that_gives_a_posting_its_whole_text_makes_a_copy_that_holds_it_at_once(js):
    """The copy the stages read follows a posting's text with no repair after the fact (the retired `keep_whole_text`
    and the `thin_roles` block of `lifecycle.settle` did that): a read of the list keeps the raw item it wrote the text
    from, so the newest copy holds the text the posting does."""
    whole_item = {**ITEM, "content": "<p>" + POSTING_WORDS.replace("\n", "</p><p>") + "</p>"}
    async with db.session_factory()() as session:
        await _acme(session)
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT)
        assert len((await _cleansed(session))[-1].text_clean) < cleansed.MIN_TEXT, "the listing gave a snippet"
        await postings.refresh(session, OWNER, _fetcher({"jobs": [whole_item]}), now=NIGHT + timedelta(days=1))
        (posting,) = (await session.scalars(select(JobPosting))).all()
        assert len(await raw_copies.raw_text(session, posting)) >= cleansed.MIN_TEXT
        assert len((await _cleansed(session))[-1].text_clean) >= cleansed.MIN_TEXT


async def test_a_later_browser_report_that_gives_a_posting_its_whole_text_makes_a_copy_that_holds_it_at_once(js):
    """The same for the owner's browser: a listing reported with its snippet, then reported with the page's text."""
    await browser_world()
    await scan_hand_in([browser_card(1)], now=NIGHT)
    async with db.session_factory()() as session:
        assert len((await _cleansed(session))[-1].text_clean) < cleansed.MIN_TEXT, "the listing gave a snippet"
    await scan_hand_in([browser_card(1, description=POSTING_WORDS)], now=NIGHT + timedelta(days=1))
    async with db.session_factory()() as session:
        (posting,) = (await session.scalars(select(JobPosting))).all()
        assert await raw_copies.raw_text(session, posting) == POSTING_WORDS and posting.detail_at is not None
        assert len((await _cleansed(session))[-1].text_clean) >= cleansed.MIN_TEXT


REPORT = {"owner": OWNER, "company": "Fabrikam", "title": "Lead", "match_key": "fabrikam|lead",
          "description": "Lead the programs team.", "url": "https://jobs.example.test/1"}


async def test_a_role_the_scout_reported_is_kept_as_it_was_reported(js):
    async with db.session_factory()() as session:
        role = Opportunity(owner=OWNER, slug="s", company="Fabrikam", title="Lead", match_key="fabrikam|lead")
        session.add(role)
        await session.flush()
        await role_postings.log_reported(session, {**REPORT, "id": role.id})
        (raw,) = await _raw(session)
        assert (raw.reader, raw.text, raw.body) == ("scout", REPORT["description"], b"")
        assert raw.body_bytes > 0
        assert (await _cleansed(session))[0].text_clean == REPORT["description"]


async def test_a_row_of_the_tracker_import_is_kept_as_it_was_read(js):
    async with db.session_factory()() as session:
        role = Opportunity(owner=OWNER, slug="t", company="Fabrikam", title="Lead", match_key="fabrikam|lead")
        session.add(role)
        await session.flush()
        await role_postings.log_imported(session, [{**REPORT, "id": role.id}])
        (raw,) = await _raw(session)
        assert (raw.reader, raw.parsed["title"], raw.body) == ("import", "Lead", b"")


# --- the rebuild ----------------------------------------------------------------------------------------------------


def _next_version(monkeypatch) -> int:
    monkeypatch.setattr(cleanse, "CLEANER_VERSION", cleanse.CLEANER_VERSION + 1)
    return cleanse.CLEANER_VERSION


async def test_a_new_cleaner_version_rebuilds_the_copies_from_raw_with_no_fetch(js, monkeypatch):
    async with db.session_factory()() as session:
        await _acme(session)
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT)
        raws = await _raw(session)

        def no_fetch(*a, **k):
            raise AssertionError("recleanse must not fetch")

        monkeypatch.setattr(Fetcher, "request", no_fetch)
        same = await raw_copies.recleanse(session, OWNER)
        assert (same["postings"], same["rebuilt"]) == (1, 0), "nothing to do at the same version"
        version = _next_version(monkeypatch)
        assert (await raw_copies.recleanse(session, OWNER))["rebuilt"] == 1
        assert (await raw_copies.recleanse(session, OWNER))["rebuilt"] == 0
        old, new = await _cleansed(session)
        assert (old.cleaner_version, new.cleaner_version) == (version - 1, version)
        assert new.raw_id == old.raw_id == raws[0].id and new.text_clean == old.text_clean
        assert await _raw(session) == raws, "the raw copies are not touched"


async def test_the_rebuild_of_a_legacy_row_starts_from_its_stored_parse(js, monkeypatch):
    async with db.session_factory()() as session:
        acme = await _acme(session)
        old = JobPosting(owner=OWNER, employer_id=acme.id, ats=EXAMPLE_SYSTEM, ext_id="old-1", company="Acme",
                         title="Programs Lead", location="Remote", first_seen=NIGHT, last_seen=NIGHT, links=[])
        session.add(old)
        await session.flush()
        await raw_copies.keep_text(session, old, "Lead programs.\nOwn the budget.")
        _next_version(monkeypatch)
        counts = await raw_copies.recleanse(session, OWNER)
        assert (counts["rebuilt"], counts["reparsed"], counts["stored"]) == (1, 0, {})
        old, new = await _cleansed(session)
        assert new.cleaner_version == old.cleaner_version + 1 and new.text_clean == old.text_clean == (
            "Lead programs.\nOwn the budget.")


# --- no page body is stored, and the description is kept once (the database plan's W5) -------------------------------


async def test_a_new_row_stores_no_bytes_keeps_their_hash_and_size_and_holds_the_text_once(js):
    async with db.session_factory()() as session:
        await _acme(session)
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT)
        (raw,) = await _raw(session)
        sent = raw_copies.body_of(ITEM)[0]
        assert (raw.body, raw.body_sha256, raw.body_bytes) == (b"", hashlib.sha256(sent).hexdigest(), len(sent))
        assert "text" not in raw.parsed and "Lead the programs team." in (raw.text or ""), "the text is in the column"
        assert raw.parsed["title"] == "Director of Programs"
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT + timedelta(days=1))
        assert len(await _raw(session)) == 1, "the same bytes again make no second row: the key is the hash"


async def test_a_copy_made_from_a_new_row_equals_the_copy_made_from_an_old_row_with_the_same_text(js):
    """Text in `parsed` (a row written before) or in the column (a new row) gives the cleaner the same input."""
    parsed = {"title": "Programs Lead", "company": "Acme", "location": "Remote", "text": "Lead the programs team.\n"
              "Pay range: $120,000 - $150,000 per year"}
    async with db.session_factory()() as session:
        acme = await _acme(session)
        old = RawPosting(owner=OWNER, source_id=acme.id, reader="adapter:x", kind="item", ext_id="old",
                         fetched_at=NIGHT, body=zlib.compress(b"{}"), body_sha256="a" * 64, body_bytes=2,
                         parsed=dict(parsed))
        new = raw_copies._row(OWNER, acme.id, None, reader="adapter:x", reader_version=None, kind="item", ext_id="new",
                              url=None, now=NIGHT, status=200, content_type="application/json", body=b"{}",
                              parsed=dict(parsed))
        session.add_all([old, new])
        await session.flush()
        assert "text" in old.parsed and "text" not in new.parsed and new.text == parsed["text"] and old.text is None
        have = await raw_copies.held(session, OWNER, acme.id)
        a, b = (raw_copies.build(OWNER, have[ext], NIGHT) for ext in ("old", "new"))
        assert have["new"][0].parsed["text"] == parsed["text"], "the loader puts the column's text back"
        assert (a.title, a.text_clean, a.locations, a.pay_min, a.pay_max) == (
            b.title, b.text_clean, b.locations, b.pay_min, b.pay_max)
        assert a.text_clean and (a.marks, a.removed) == (b.marks, b.removed)
        assert raw_copies.same_inputs(raw_copies.cleaner_inputs(have["old"]), raw_copies.cleaner_inputs(have["new"]))


def test_a_reader_of_a_row_with_no_bytes_does_not_raise_and_a_damaged_one_is_not_one_either():
    with pytest.raises(zlib.error):
        raw_copies.inflate(b"")  # the reason the readers never reach it for an emptied body: not a ValueError
    assert raw_copies.page_read_out(b"", {"text": "kept"}, None) == {"text": "kept"}
    assert raw_copies.page_read_out(b"", {}, "in the column") == {"text": "in the column"}
    assert raw_copies.page_read_out(b"not deflated", {}, None) is None
    assert raw_copies.page_read_out(zlib.compress(b"[1]"), {}, None) is None
    assert raw_copies.page_read_out(zlib.compress(b'{"text": "from the bytes"}'), {"text": "other"}, None) == {
        "text": "from the bytes"}, "a row that holds its bytes reads from them, as before"
    read = {"text": None, "work_mode": "Remote"}
    assert raw_copies.page_read_out(b"", {"text": "the posting's", "read": read}, None) == read
    assert raw_copies.page_read_out(b"", {"read": {"work_mode": "Remote"}}, "the row's") == {
        "work_mode": "Remote", "text": "the row's"}


async def test_the_rebuild_reads_the_stored_parse_and_runs_no_reader_again(js, monkeypatch):
    async with db.session_factory()() as session:
        await _acme(session)
        await postings.refresh(session, OWNER, _fetcher({"jobs": [ITEM]}), now=NIGHT)
        reader = adapters.ADAPTERS[EXAMPLE_SYSTEM]

        def worse(*_a, **_k):
            raise AssertionError("a row with no bytes is never parsed again")

        monkeypatch.setattr(reader, "parse_item", worse)
        _next_version(monkeypatch)
        counts = await raw_copies.recleanse(session, OWNER)
        assert (counts["rebuilt"], counts["reparsed"], counts["stored"]) == (1, 0, {})
        new = (await _cleansed(session))[-1]
        assert new.title == "Director of Programs" and "Lead the programs team." in new.text_clean
