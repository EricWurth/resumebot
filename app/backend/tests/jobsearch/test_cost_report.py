"""The nightly cost benchmark (`cost_report.py`): fixture transcripts with known tokens give known dollars, the join to
the database gives the units and what each role came to, the summary prints, and the Agents page's route lists the
nights. Made-up sessions and roles only."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app import db
from app.jobsearch import stages
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import BrowserAttempt, BrowserItem, CostNight, Opportunity, Packet, StageMove
from app.jobsearch.pool import cost_report
from app.jobsearch.profile.schema import NETWORK_MISSIONS, Settings, grid_of
from app.models.work import TrailEvent
from app.settings import settings
from tests.builders import rank_roles
from tests.support import OWNER, save_settings

NIGHT = date(2026, 10, 18)
#: 01:00 to 07:00 in New York on that date.
START = datetime(2026, 10, 18, 5, 0, tzinfo=UTC)
INSIDE = START + timedelta(minutes=30)


@pytest.fixture(autouse=True)
def owner_in_new_york(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "America/New_York")


def _line(kind: str, at: datetime | None = None, **more) -> str:
    body = {"type": kind, **more}
    if at:
        body["timestamp"] = at.isoformat().replace("+00:00", "Z")
    return json.dumps(body)


def _assistant(mid: str, model: str, *, inp=0, out=0, read=0, w5m=0, w1h=0, at=INSIDE, content=None, searches=0):
    usage = {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": read,
             "cache_creation_input_tokens": w5m + w1h, "cache_creation": {
                 "ephemeral_5m_input_tokens": w5m, "ephemeral_1h_input_tokens": w1h}}
    if searches:
        usage["server_tool_use"] = {"web_search_requests": searches}
    return _line("assistant", at, message={"id": mid, "model": model, "usage": usage, "content": content or []})


def _session(data, lane: str, name: str, lines: list[str]):
    folder = data / "claude" / lane / "projects" / "work"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _prompt(text: str, at=INSIDE) -> str:
    return _line("user", at, message={"role": "user", "content": text})


def _tool_use(name: str) -> list[dict]:
    return [{"type": "tool_use", "id": "t1", "name": name, "input": {}}]


def _tool_result(text: str, at=INSIDE) -> str:
    return _line("user", at, message={"content": [{"type": "tool_result", "tool_use_id": "t1", "content": text}]})


SONNET, HAIKU = "claude-sonnet-5-5", "claude-haiku-5-5"
ANALYST_PROMPT = "This run was started by: more work: analysis. Call jobs.analysis for the role waiting."

PRICED = Settings()  # the owner's prices at their defaults (Agent Settings)


# --- prices and sessions ----------------------------------------------------------------------------------------------


def test_a_message_is_priced_by_its_model_and_its_cache_write_by_its_lifetime():
    usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000,
             "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000, "ephemeral_1h_input_tokens": 1_000_000},
             "cache_creation_input_tokens": 2_000_000}
    assert cost_report.message_usd(SONNET, usage, PRICED) == pytest.approx(2 + 0.2 + 2.5 + 4 + 10)
    assert cost_report.message_usd(HAIKU, usage, PRICED) == pytest.approx(0.1 + 0.01 + 0.125 + 0.2 + 0.5)
    # No split given: the whole write is a 5-minute one. A web search is a cent.
    plain = {"cache_creation_input_tokens": 1_000_000, "server_tool_use": {"web_search_requests": 2}}
    assert cost_report.message_usd(SONNET, plain, PRICED) == pytest.approx(2.5 + 0.02)


def test_a_session_counts_each_message_once_and_prices_what_it_has(tmp_path):
    path = _session(tmp_path, "analysis-1", "s1", [
        _prompt(ANALYST_PROMPT),
        _assistant("m1", SONNET, inp=10, out=100, read=1000, w1h=5000),
        _assistant("m1", SONNET, inp=10, out=300, read=1000, w1h=5000),  # the same message again: the last copy counts
        _assistant("m2", HAIKU, out=1000, read=10_000),
    ])
    s = cost_report.read_session(path, PRICED)
    assert (s["kind"], s["turns"], s["models"]) == ("analyst", 2, {"sonnet": 1, "haiku": 1})
    assert s["tokens"] == {"input": 10, "cache_read": 11_000, "output": 1300, "write_5m": 0, "write_1h": 5000}
    expected = (10 * 2 + 300 * 10 + 1000 * 0.2 + 5000 * 4) / 1e6 + (1000 * 0.5 + 10_000 * 0.01) / 1e6
    assert s["usd"] == pytest.approx(expected)


def test_claude_codes_own_figure_wins_when_the_transcript_has_one(tmp_path):
    path = _session(tmp_path, "analysis-1", "s1", [
        _prompt(ANALYST_PROMPT), _assistant("m1", SONNET, out=1000), _line("cost-state", totalCostUSD=0.5)])
    s = cost_report.read_session(path, PRICED)
    assert s["usd"] == 0.5 and s["computed_usd"] == pytest.approx(0.01)


@pytest.mark.parametrize("prompt, tools, kind", [
    (ANALYST_PROMPT, set(), "analyst"),
    ("Call jobs.packet for the packet waiting", set(), "writer"),
    ("Call jobs.employer for one", set(), "employer"),
    ("Call jobs.titles_next for ten", set(), "titles"),
    ("Call jobs.profile for your task, then jobs.read the postings", set(), "reader"),
    ("find job boards for the owner", set(), "scout"),
    ("Work the owner's browser items", set(), "browser_reader"),
    ("anything", {"resumebot-browser__browser_next_item"}, "browser_reader"),
    ("Map the owner's site", set(), "pathfinder"),
    ("anything", {"jobsearch__task_next"}, "site"),
    ("This run was started by: a claim. Review one site project: call work.next", {"jobsearch__task_next"},
     "site_review"),
    ("This run was started by: scheduled check-in. Call jobs.parse_next for the posting or resume the owner gave, "
     "split it into its fields", {"jobsearch__jobs_parse_next"}, "parser"),
    ("hello", set(), "other"),
])
def test_the_kind_of_a_session_comes_from_what_it_was_told(prompt, tools, kind):
    assert cost_report.kind_of(prompt, tools) == kind


def test_the_night_is_one_calendar_day_in_the_owners_zone():
    """Was the off-hours window (01:00 to 07:00, or past midnight); now a night is one calendar day, midnight to
    midnight in the owner's zone (the owner, 2026-11-28; PRD 25.10)."""
    midnight = START - timedelta(hours=1)  # 00:00 in New York (EDT)
    assert cost_report.window(NIGHT) == (midnight, midnight + timedelta(hours=24))
    # The newest finished night is the newest day whose last ticked block has ended: the grids tick 1 to 7 AM, so at
    # 06:00 New York time on the 19th the 19th's block is still running and the 18th is the one.
    s = Settings(run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    assert cost_report.last_finished_night(s, datetime(2026, 10, 19, 10, 0, tzinfo=UTC)) == NIGHT
    noon = datetime(2026, 10, 19, 12, 0, tzinfo=UTC)
    assert cost_report.last_finished_night(s, noon) == date(2026, 10, 19)


async def test_only_sessions_that_started_in_a_ticked_hour_are_the_days(js, tmp_path):
    """Was: the sessions that started in the off-hours window. A session of the day counts when it began in a ticked
    hour of the grids of the missions that read the network (`report_night`); the owner's own at another hour is not
    the night's."""
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    for name, at in (("in", INSIDE), ("early", START - timedelta(minutes=30)), ("late", START + timedelta(hours=7))):
        _session(tmp_path, "analysis-1", name, [_prompt(ANALYST_PROMPT, at), _assistant("m", SONNET, out=1, at=at)])
    async with db.session_factory()() as session:
        report = await cost_report.report_night(session, OWNER, NIGHT, tmp_path, store=False)
    assert report is not None and report["total"]["sessions"] == 1


async def test_a_session_outside_the_ticked_hours_shows_its_cost_in_the_outside_figure(js, tmp_path):
    """2.58.5 (the owner, 2026-12-08): the headline holds the ticked hours' sessions only, and what ran at another
    hour is booked to `outside_ticked` with its dollars (it was always 0)."""
    from app.jobsearch.owner_actions.reads import _outside_usd
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    early = START - timedelta(minutes=30)
    _session(tmp_path, "analysis-1", "in", [_prompt(ANALYST_PROMPT, INSIDE), _assistant("m", SONNET, out=1, at=INSIDE)])
    _session(tmp_path, "analysis-1", "early",
             [_prompt(ANALYST_PROMPT, early), _assistant("m", SONNET, out=1_000_000, at=early)])
    async with db.session_factory()() as session:
        report = await cost_report.report_night(session, OWNER, NIGHT, tmp_path, store=False)
    assert report is not None and report["total"]["sessions"] == 1
    outside = sum(b["usd"] for b in report["outside_ticked"].values())
    assert outside > 1.0 and _outside_usd(report) == pytest.approx(outside, abs=1e-3)


async def test_a_night_with_only_sessions_outside_the_ticked_hours_is_still_reported(js, tmp_path):
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    early = START - timedelta(minutes=30)
    _session(tmp_path, "analysis-1", "early",
             [_prompt(ANALYST_PROMPT, early), _assistant("m", SONNET, out=1_000_000, at=early)])
    async with db.session_factory()() as session:
        report = await cost_report.report_night(session, OWNER, NIGHT, tmp_path, store=False)
    assert report is not None and report["total"]["sessions"] == 0
    assert sum(b["usd"] for b in report["outside_ticked"].values()) > 1.0


def test_only_sessions_that_started_in_the_window_are_the_nights(tmp_path):
    for name, at in (("in", INSIDE), ("early", START - timedelta(hours=2)), ("late", START + timedelta(hours=7))):
        _session(tmp_path, "analysis-1", name, [_prompt(ANALYST_PROMPT, at), _assistant("m", SONNET, out=1, at=at)])
    got = cost_report.read_night(tmp_path, START, START + timedelta(hours=6), PRICED)
    assert [s["id"] for s in got] == ["in"]


# --- the join to the database -----------------------------------------------------------------------------------------


def _role(slug: str, status: str, **more) -> Opportunity:
    return Opportunity(owner=OWNER, slug=slug, company="Acme", title=f"Analyst {slug}", status=status, origin="scout",
                       match_key=match_key("Acme", f"Analyst {slug}"), **more)


def _read_at(at: datetime) -> dict:
    """A role's stored gate facts after Haiku answered its header-lines read at `at` (as `gate_facts` writes them)."""
    return {"state": "settled", "at": at.isoformat(), "haiku": {"answered": at.isoformat()}}


async def _world(tmp_path):
    """Three analysed roles (one reached Ready to Apply with a packet, one gated out on place, one on the way), a packet
    written, two gate-fact reads in the night and one before it, a browser item handed back and two scout
    reports; the transcripts that cost them."""
    async with db.session_factory()() as session:
        ready = _role("ready", stages.READY_TO_LAUNCH, gate_facts=_read_at(INSIDE))
        gated = _role("gated", stages.GATED_OUT, screened_out_step="gate", screened_out_by="location",
                      gate_facts=_read_at(START - timedelta(hours=6)))  # read the day before: not counted
        found = _role("found", stages.SECOND_IMPRESSION, gate_facts=_read_at(INSIDE))
        session.add_all([ready, gated, found])
        await session.flush()
        packet = Packet(owner=OWNER, role_id=ready.id, version=1, status="ready", written_at=INSIDE)
        session.add(packet)
        await session.flush()
        every = [ready.id, gated.id, found.id]
        await session.execute(update(StageMove).where(StageMove.role_id.in_(every)).values(at=INSIDE))
        await session.execute(update(StageMove).where(StageMove.role_id == ready.id, StageMove.from_status.is_(None))
                              .values(to_status=stages.READY_TO_LAUNCH))
        for role in (ready, gated, found):
            session.add(TrailEvent(owner=OWNER, at=INSIDE, actor="agent", who="Analyst", event="analysed",
                                   sentence="x", link_kind="opportunity", link_id=role.id))
        session.add(TrailEvent(owner=OWNER, at=INSIDE, actor="agent", who="Writer", event="packet_ready", sentence="x",
                               link_kind="opportunity", link_id=ready.id))
        for text in ("The scout reported 23 roles.", "The scout reported 17 roles."):
            session.add(TrailEvent(owner=OWNER, at=INSIDE, actor="agent", who="Reader", event="scout_reported",
                                   sentence=text))
        item = BrowserItem(owner=OWNER, kind="source", target="https://example.test/job", domain="example.test",
                           next_at=INSIDE)
        session.add(item)
        await session.flush()
        session.add(BrowserAttempt(owner=OWNER, item_id=item.id, kind="source", at=INSIDE, outcome="found",
                                  session_id="worker-1a2b"))
        # The app's own code handed back items too (a code-first worker): no Claude, so not the unit.
        for outcome, kind in (("found", "source"), ("done", "map")):
            session.add(BrowserAttempt(owner=OWNER, item_id=item.id, kind=kind, at=INSIDE, outcome=outcome,
                                       session_id="code-9f8e"))
        session.add(BrowserAttempt(owner=OWNER, item_id=item.id, kind="source", at=INSIDE, outcome="no_result"))
        await session.commit()
        ids = {"ready": ready.id, "gated": gated.id, "packet": packet.id}

    def analyst(name, role_id, **usage):
        _session(tmp_path, "analysis-1", name, [
            _prompt(ANALYST_PROMPT),
            _assistant("m1", SONNET, content=_tool_use("jobsearch__jobs_analysis"), **usage),
            _tool_result('{"ok":true,"role":{"id":"' + str(role_id) + '","title":"t"}}'),
        ])
    analyst("a-ready", ids["ready"], out=100_000)  # $1.00
    analyst("a-gated", ids["gated"], out=50_000)  # $0.50
    _session(tmp_path, "writer", "w1", [
        _prompt("Call jobs.packet for the packet waiting"),
        _assistant("m1", SONNET, content=_tool_use("jobsearch__jobs_packet"), w1h=500_000),  # $2.00
        _tool_result('{"ok":true,"packet":"' + str(ids["packet"]) + '","version":1}'),
    ])
    _session(tmp_path, "scout", "b1", [
        _prompt("Work the owner's browser items"), _assistant("m1", SONNET, out=20_000)])  # $0.20
    _session(tmp_path, "scout", "t1", [
        _prompt("Call jobs.titles_next for ten"), _assistant("m1", HAIKU, out=2_000_000)])  # $1.00
    return ids


async def test_the_night_is_priced_by_kind_and_per_unit_and_per_role(js, tmp_path):
    await _world(tmp_path)
    async with db.session_factory()() as session:
        report = await cost_report.report_night(session, OWNER, NIGHT, tmp_path, store=False)
    assert report["total"]["usd"] == pytest.approx(4.7)
    assert report["total"]["sessions"] == 5 and report["total"]["turns"] == 5
    kinds = report["kinds"]
    assert [k for k in kinds] == ["analyst", "browser_reader", "writer", "titles"]
    assert kinds["analyst"]["usd"] == pytest.approx(1.5) and kinds["analyst"]["units"] == 3
    assert kinds["analyst"]["per_unit_usd"] == pytest.approx(0.5)
    assert kinds["writer"]["units"] == 1 and kinds["writer"]["per_unit_usd"] == pytest.approx(2.0)
    assert kinds["writer"]["cache_write_1h"] == 500_000
    assert kinds["browser_reader"]["units"] == 1 and kinds["browser_reader"]["per_unit_usd"] == pytest.approx(0.2)
    assert kinds["titles"]["haiku_turns"] == 1
    assert (kinds["titles"]["unit"], kinds["titles"]["units"]) == ("role read", 2)
    assert kinds["titles"]["per_unit_usd"] == pytest.approx(0.5)  # the $1.00 session over the two reads in the night
    roles = report["roles"]
    assert (roles["analysed"], roles["ready"]) == (3, 1)
    assert roles["usd_per_ready"] == pytest.approx(4.7)
    assert roles["direct_usd_per_ready"] == pytest.approx(3.0)  # the analyst's $1.00 and the writer's $2.00
    assert roles["gated_usd"] == pytest.approx(0.5) and roles["gated_roles"] == 1
    assert roles["gated_by_stage"] == [{"stage": "gate", "gate": "location", "roles": 1, "usd": 0.5}]
    assert "reader" not in kinds  # no reader session that night


async def test_the_reader_is_counted_in_postings_read(js, tmp_path):
    await _world(tmp_path)
    _session(tmp_path, "scout", "r1", [
        _prompt("Call jobs.profile for your task, then jobs.read the postings"), _assistant("m1", HAIKU, out=400_000)])
    async with db.session_factory()() as session:
        report = await cost_report.report_night(session, OWNER, NIGHT, tmp_path, store=False)
    reader = report["kinds"]["reader"]
    assert reader["units"] == 40 and reader["per_unit_usd"] == pytest.approx(0.005)


async def test_a_night_is_stored_once_and_worked_out_again_replaces_it(js, tmp_path):
    await _world(tmp_path)
    for _ in range(2):
        async with db.session_factory()() as session:
            await cost_report.report_night(session, OWNER, NIGHT, tmp_path)
            await session.commit()
    async with db.session_factory()() as session:
        rows = (await session.execute(select(CostNight))).scalars().all()
        assert len(rows) == 1 and rows[0].total_usd == pytest.approx(4.7) and rows[0].sessions == 5
        assert (await cost_report.listing(session, OWNER))[0]["night"] == "2026-10-18"


async def test_a_night_with_no_session_stores_nothing(js, tmp_path):
    async with db.session_factory()() as session:
        assert await cost_report.report_night(session, OWNER, NIGHT, tmp_path) is None
        assert (await session.execute(select(CostNight))).first() is None


async def test_the_newest_finished_night_is_worked_out_once_and_only_with_transcripts(js, tmp_path, monkeypatch):
    monkeypatch.setattr(cost_report, "utc_now", lambda: datetime(2026, 10, 19, 10, 0, tzinfo=UTC))
    await _world(tmp_path)
    async with db.session_factory()() as session:
        assert await cost_report.note_night(session, OWNER, None) is None
        assert await cost_report.note_night(session, OWNER, tmp_path / "nowhere") is None
        first = await cost_report.note_night(session, OWNER, tmp_path)
        await session.commit()
        assert first and first["night"] == "2026-10-18"
        assert await cost_report.note_night(session, OWNER, tmp_path) is None


async def test_the_night_report_waits_until_no_session_is_working(js, tmp_path, monkeypatch):
    """PRD 17.11: the day's cost report is built once no Claude session is writing (its own clock, not the backup's)."""
    from app.models.agent import AgentRunner

    monkeypatch.setattr(cost_report, "utc_now", lambda: datetime(2026, 10, 19, 10, 0, tzinfo=UTC))
    await _world(tmp_path)
    async with db.session_factory()() as session:
        going = AgentRunner(owner=OWNER, name="session-1", state="working", kind="scout",
                            since=datetime(2026, 10, 19, 9, 30, tzinfo=UTC),
                            seen_at=datetime(2026, 10, 19, 9, 59, tzinfo=UTC))
        session.add(going)
        await session.commit()
        assert await cost_report.note_night(session, OWNER, tmp_path) is None
        assert (await session.execute(select(CostNight))).first() is None
        assert OWNER not in cost_report._EXAMINED
        going.state = "idle"
        await session.commit()
        built = await cost_report.note_night(session, OWNER, tmp_path)
        await session.commit()
        assert built and built["night"] == "2026-10-18"


async def test_only_the_last_seven_nights_are_listed_newest_first(js):
    async with db.session_factory()() as session:
        for n in range(9):
            day = NIGHT - timedelta(days=n)
            session.add(CostNight(owner=OWNER, night=day, total_usd=n, sessions=1, data={"night": day.isoformat()}))
        await session.commit()
        nights = await cost_report.listing(session, OWNER)
    assert [n["night"] for n in nights] == [(NIGHT - timedelta(days=n)).isoformat() for n in range(7)]


async def test_the_page_route_lists_the_nights(js, client):
    async with db.session_factory()() as session:
        session.add(CostNight(owner=OWNER, night=NIGHT, total_usd=4.7, sessions=5, data={"night": "2026-10-18"}))
        await session.commit()
    assert (await client.get("/api/v1/cost-nights")).json() == [{"night": "2026-10-18"}]


# --- the summary ------------------------------------------------------------------------------------------------------


async def test_a_dry_run_works_out_the_night_and_stores_nothing(js, tmp_path):
    await _world(tmp_path)
    async with db.session_factory()() as session:
        report = await cost_report.report_night(session, OWNER, NIGHT, tmp_path, store=False)
    out = cost_report.summary(report)
    assert "total $4.70: 5 sessions, 5 turns" in out
    assert "analyst: $1.50, 2 sessions" in out and "3 role analysed, $0.500 each" in out
    assert "1 reached Ready to Apply" in out and "gated out at gate/location: 1 roles, $0.50" in out
    async with db.session_factory()() as session:
        assert (await session.execute(select(CostNight))).first() is None


# --- 47.6: what went wrong in the night, by kind ----------------------------------------------------------------------


def _answer(name: str, ok: bool) -> list:
    """A session that calls `name` and is answered ok or refused."""
    call = _assistant("m1", SONNET, out=1, content=_tool_use(name))
    refusal = '{"ok":false,"reason":"already held","how_to_fix":"x"}'
    return [call, _tool_result('{"ok":true,"taken":true}' if ok else refusal)]


def test_a_session_that_handed_nothing_back_found_nothing_and_a_refused_answer_is_counted(tmp_path):
    empty = cost_report.read_session(_session(tmp_path, "analysis-1", "e", [
        _prompt("Call jobs.titles_next for ten"),
        _assistant("m0", SONNET, out=1, content=_tool_use("jobsearch__jobs_titles_next"))]), PRICED)
    worked = cost_report.read_session(_session(tmp_path, "analysis-1", "w", [
        _prompt("Call jobs.titles_next for ten"), *_answer("jobsearch__jobs_titles_report", True)]), PRICED)
    refused = cost_report.read_session(_session(tmp_path, "analysis-1", "r", [
        _prompt("Call jobs.titles_next for ten"), *_answer("jobsearch__jobs_titles_report", False)]), PRICED)
    assert (empty["found_nothing"], empty["refused"]) == (True, 0)
    assert (worked["found_nothing"], worked["refused"]) == (False, 0)
    assert (refused["found_nothing"], refused["refused"]) == (False, 1)  # it did try to answer


def test_a_refusal_of_a_call_that_is_not_an_answer_is_not_counted(tmp_path):
    s = cost_report.read_session(_session(tmp_path, "analysis-1", "x", [
        _prompt("hello"), *_answer("jobsearch__jobs_profile", False)]), PRICED)
    assert s["refused"] == 0


def test_the_kinds_total_their_empty_and_refused_sessions():
    base = {"turns": 1, "tokens": {}, "models": {}, "usd": 0.0}
    got = cost_report._kind_totals([
        {**base, "kind": "titles", "found_nothing": True, "refused": 0},
        {**base, "kind": "titles", "found_nothing": False, "refused": 2},
        {**base, "kind": "analyst", "found_nothing": False, "refused": 0}])
    assert (got["titles"]["found_nothing"], got["titles"]["refused"]) == (1, 2)
    assert (got["analyst"]["found_nothing"], got["analyst"]["refused"]) == (0, 0)


def _lane_log(data, lane: str, lines: list[str]):
    folder = data / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"runs-{lane}.log").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _stamp(at: datetime) -> str:
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def test_asks_that_timed_out_are_counted_from_the_lane_logs_inside_the_window_only(tmp_path):
    slow = "asking for work failed: The operation was aborted due to timeout"
    _lane_log(tmp_path, "owner", [
        f"{_stamp(INSIDE)} {slow}", f"{_stamp(INSIDE)} {slow}",
        f"{_stamp(INSIDE)} heartbeat alive failed: The operation was aborted due to timeout",  # not an ask
        f"{_stamp(INSIDE)} nothing waiting (scheduled check-in)",
        f"{_stamp(START - timedelta(minutes=1))} {slow}",  # the minute before the window
        f"{_stamp(START + timedelta(hours=6))} {slow}",  # the window's end is outside it
        "not a log line"])
    _lane_log(tmp_path, "writer", [f"{_stamp(INSIDE)} {slow}"])
    assert cost_report.asks_timed_out(tmp_path, START, START + timedelta(hours=6)) == 3
    assert cost_report.asks_timed_out(tmp_path / "none", START, START + timedelta(hours=6)) == 0


async def test_the_night_report_carries_the_47_6_counts_and_the_summary_prints_them(js, tmp_path):
    _session(tmp_path, "analysis-1", "empty", [
        _prompt("Call jobs.titles_next for ten"), _assistant("m0", SONNET, out=1)])
    _session(tmp_path, "analysis-1", "refused", [
        _prompt("Call jobs.titles_next for ten"), *_answer("jobsearch__jobs_titles_report", False)])
    _lane_log(tmp_path, "owner", [f"{_stamp(INSIDE)} asking for work failed: The operation was aborted due to timeout"])
    async with db.session_factory()() as session:
        report = await cost_report.report_night(session, OWNER, NIGHT, tmp_path, store=False)
    out = cost_report.summary(report)
    assert "titles: $0.00, 2 sessions, 2 turns; 1 found nothing, 1 answers refused" in out
    assert "asks timed out: 1" in out


async def test_a_stored_night_from_before_47_6_still_prints():
    old = {"night": "2026-10-01", "from": "a", "to": "b",
           "total": {"usd": 1.0, "sessions": 1, "turns": 1, "input": 1, "cache_write": 1, "cache_read": 1, "output": 1},
           "kinds": {"titles": {"usd": 1.0, "sessions": 1, "turns": 1}},
           "roles": {"analysed": 0, "ready": 0, "usd_per_ready": None, "gated_usd": 0.0, "gated_roles": 0,
                     "gated_by_stage": []}}
    assert "titles: $1.00, 1 sessions" in cost_report.summary(old)


async def test_a_stronger_agents_review_is_its_own_kind_beside_site_and_the_total_is_the_sum_of_the_kinds(js, tmp_path):
    """The review of a site project (`oversight`) costs more than a site session: it shows as `site_review` beside
    `site`, never inside it, and the night's total is still the sum of every kind (the owner, 2026-12-01)."""
    _session(tmp_path, "scout", "s1", [
        _prompt("Work one site project: call work.next"),
        _assistant("m1", SONNET, content=_tool_use("jobsearch__task_next"), out=100_000)])  # $1.00
    _session(tmp_path, "scout", "s2", [
        _prompt("This run was started by: a claim. Review one site project: call work.next"),
        _assistant("m1", SONNET, content=_tool_use("jobsearch__task_next"), out=200_000)])  # $2.00
    async with db.session_factory()() as session:
        report = await cost_report.report_night(session, OWNER, NIGHT, tmp_path, store=False)
    kinds = report["kinds"]
    assert list(kinds) == ["site", "site_review"]
    assert (kinds["site"]["sessions"], kinds["site"]["usd"]) == (1, pytest.approx(1.0))
    assert (kinds["site_review"]["sessions"], kinds["site_review"]["usd"]) == (1, pytest.approx(2.0))
    assert report["total"]["usd"] == pytest.approx(sum(k["usd"] for k in kinds.values()))
    assert "  site_review: $2.00, 1 sessions" in cost_report.summary(report)


async def test_working_a_night_out_again_keeps_the_tunnel_figures_the_engine_counted(js, tmp_path):
    await _world(tmp_path)
    tunnel = {"rx_bytes": 5, "tx_bytes": 2, "total_bytes": 7, "total_gb": 0.0, "shares": None, "measured_from": "x"}
    async with db.session_factory()() as session:
        session.add(CostNight(owner=OWNER, night=NIGHT, total_usd=0.0, sessions=0, data={"tunnel": tunnel}))
        await session.commit()
    async with db.session_factory()() as session:
        await cost_report.report_night(session, OWNER, NIGHT, tmp_path)
        await session.commit()
    async with db.session_factory()() as session:
        row = (await session.execute(select(CostNight))).scalar_one()
        assert row.data["tunnel"] == tunnel and row.sessions == 5 and "total" in row.data


async def test_the_day_is_worked_out_again_once_at_its_end_and_marked_final(js, tmp_path, monkeypatch):
    """A row built early is replaced once by the day's last word (`note_final`), then left alone (found 2026-12-03)."""
    monkeypatch.setattr(cost_report, "utc_now", lambda: datetime(2026, 10, 19, 10, 0, tzinfo=UTC))
    monkeypatch.setattr(cost_report, "_FINALISED", set())
    await _world(tmp_path)
    async with db.session_factory()() as session:
        assert await cost_report.note_night(session, OWNER, tmp_path)
        await session.commit()
        early = (await session.execute(select(CostNight))).scalar_one()
        assert "final" not in early.data
    _session(tmp_path, "writer", "late", [
        _prompt("Call jobs.packet for the packet waiting"), _assistant("m9", SONNET, w1h=250_000)])  # $1.00 more
    async with db.session_factory()() as session:
        again = await cost_report.note_final(session, OWNER, NIGHT, tmp_path, datetime(2026, 10, 19, 10, 0, tzinfo=UTC))
        await session.commit()
        assert again and again["final"] is True and again["total"]["usd"] == pytest.approx(5.7)
        row = (await session.execute(select(CostNight))).scalar_one()
        assert row.data["final"] is True and row.total_usd == pytest.approx(5.7)
        assert await cost_report.note_final(
            session, OWNER, NIGHT, tmp_path, datetime(2026, 10, 19, 10, 5, tzinfo=UTC)) is None, "once"


# --- 50.5 G3: dollars per site learned ----------------------------------------------------------------------------


async def test_site_sessions_are_priced_per_site_learned_and_the_review_shares_the_unit(js):
    from app.sites.models import Project, Site

    async with db.session_factory()() as session:
        sites = [Site(owner=OWNER, url=f"https://s{i}.example.test/", kind="employer", created_at=INSIDE)
                 for i in range(3)]
        session.add_all(sites)
        await session.flush()
        projects = [Project(owner=OWNER, site_id=s.id, title="t", outcome="o", finished_at=INSIDE) for s in sites]
        session.add_all(projects)
        await session.flush()
        for p in projects[:2]:  # two accepted, one given up
            session.add(TrailEvent(owner=OWNER, at=INSIDE, actor="app", who="resumebot", event="project_finished",
                                   sentence="done", link_kind="project", link_id=p.id))
        await session.commit()
        one = {"kind": "site", "turns": 1, "tokens": {}, "models": {}, "usd": 3.0, "seconds": 0.0, "id": "a",
               "packet_id": None, "role_id": None}
        two = {**one, "kind": "site_review", "usd": 1.0, "id": "b"}
        report = await cost_report.build(session, OWNER, NIGHT, [one, two], START, START + timedelta(hours=6))
    assert report["kinds"]["site"]["unit"] == "site learned" and report["kinds"]["site"]["units"] == 2
    assert report["kinds"]["site"]["per_unit_usd"] == 1.5
    assert report["kinds"]["site_review"]["unit"] == "site learned"
    assert report["kinds"]["site_review"]["per_unit_usd"] == 0.5


# --- the kinds that were `parser` or `other` (docs/PRD.md path 50.5, G12) ---------------------------------------------


@pytest.mark.parametrize("prompt,tools,kind", [
    ("Call jobs.match_next for the check the owner asked for, judge each item", set(), "checker"),
    ("This run was started by: a check. Call jobs.gaps for what is waiting: a line to draft", set(), "gaps"),
    ("This run was started by: mail. Call jobs.mail for the messages waiting to be classed", set(), "mail"),
    ("This run was started by: a prep. Call jobs.coach for the job waiting for you", set(), "coach"),
    ("Call jobs.parse_next for the posting or resume the owner gave", {"jobsearch__jobs_parse_next"}, "parser"),
    ("Call jobs.titles_next once for your batch of titles", {"jobsearch__jobs_titles_next"}, "titles"),
    ("something old nobody knows", set(), "other"),
])
def test_each_claude_kind_with_its_own_opening_has_its_own_cost_kind(prompt, tools, kind):
    assert cost_report.kind_of(prompt, tools) == kind


def test_a_parser_session_that_only_ranked_is_the_rank_kind_and_a_mixed_one_stays_the_parser():
    prompt, tools = "Call jobs.parse_next for the posting", {"jobsearch__jobs_parse_next"}
    assert cost_report.kind_of(prompt, tools, {"rank"}) == "rank"
    assert cost_report.kind_of(prompt, tools, {"rank", "recipe"}) == "parser"
    assert cost_report.kind_of(prompt, tools, set()) == "parser"


def test_a_title_session_that_only_tagged_roles_is_the_tags_kind():
    prompt, tools = "Call jobs.titles_next once for your batch", {"jobsearch__jobs_titles_next"}
    assert cost_report.kind_of(prompt, tools, {"role"}) == "tags"
    assert cost_report.kind_of(prompt, tools, {"role", "facts"}) == "titles"


def test_the_session_reader_finds_the_modes_a_parse_or_title_reply_was_handed(tmp_path):
    ranked = _session(tmp_path, "scout", "r1", [
        _prompt("Call jobs.parse_next for the posting"),
        _assistant("m1", HAIKU, out=10, content=_tool_use("mcp__jobsearch__jobs_parse_next")),
        _tool_result('{"ok":true,"id":"x","kind":"rank","text":"t"}'),
    ])
    tagged = _session(tmp_path, "scout", "t2", [
        _prompt("Call jobs.titles_next once for your batch"),
        _assistant("m1", HAIKU, out=10, content=_tool_use("mcp__jobsearch__jobs_titles_next")),
        _tool_result('{"ok":true,"postings":[{"id":"ab","kind": "role","title":"t"}]}'),
    ])
    assert cost_report.read_session(ranked, PRICED)["kind"] == "rank"
    assert cost_report.read_session(tagged, PRICED)["kind"] == "tags"


async def test_the_new_kinds_have_units_counted_from_the_rows_in_the_window(js, tmp_path):
    from app.jobsearch.models import CheckJob, GapCoachJob, GapRun, MailMessage, RoleRank, RoleTagJob
    async with db.session_factory()() as session:
        roles = [Opportunity(owner=OWNER, slug=f"role-{n}", match_key=f"role-{n}", title=f"Role {n}",
                             company="Acme Test", location="x") for n in range(2)]
        session.add_all(roles)
        await session.flush()
        await rank_roles(session, {r.id: 50 for r in roles})
        await session.flush()
        for role, at in zip(roles, (INSIDE, START - timedelta(days=1)), strict=True):  # one inside, one before
            (await session.execute(select(RoleRank).where(RoleRank.role_id == role.id))).scalar_one().created_at = at
        session.add(MailMessage(owner=OWNER, message_key="k1", sender="a", sender_key="a", subject="s", day=NIGHT,
                                state="classed", decided_by="model", read_at=INSIDE))
        session.add(MailMessage(owner=OWNER, message_key="k2", sender="a", sender_key="a", subject="s", day=NIGHT,
                                state="classed", decided_by="rules", read_at=INSIDE))
        session.add(CheckJob(owner=OWNER, scope="pursued", state="done", finished_at=INSIDE))
        run = GapRun(owner=OWNER, title="t", state="done", finished_at=INSIDE)
        session.add(run)
        await session.flush()
        session.add(GapCoachJob(owner=OWNER, run_id=run.id, mode="ask", state="done", finished_at=INSIDE))
        session.add(RoleTagJob(owner=OWNER, status="done", started_at=INSIDE, counts={"tagged": 7, "total": 9}))
        await session.commit()
    async with db.session_factory()() as session:
        units = await cost_report.unit_counts(session, OWNER, START, START + timedelta(hours=24))
    assert (units["rank"], units["mail"], units["checker"], units["gaps"], units["coach"], units["tags"]) == (
        1, 1, 1, 1, 1, 7)
    assert [cost_report.UNIT_NAMES[k] for k in ("rank", "mail", "coach", "gaps", "checker", "tags")] == [
        "role ranked", "message read", "gap coached", "gap run", "role checked", "role tagged"]


def test_each_new_kind_belongs_to_a_function():
    from app.jobsearch.work import functions
    assert cost_report.KIND_FUNCTION["mail"] == functions.MAIL
    assert cost_report.KIND_FUNCTION["coach"] == functions.COACHING
    assert cost_report.KIND_FUNCTION["rank"] == functions.PARSING
    assert cost_report.KIND_FUNCTION["tags"] == functions.SCREENING_TITLES
    assert cost_report.KINDS.index("rank") < cost_report.KINDS.index("other")


async def test_the_nights_look_takes_no_writer_turn_when_nothing_is_due(js, tmp_path, monkeypatch):
    """A built day is looked at on a reader every five minutes: the writer's turn is taken only to build a report."""
    from app.jobsearch.loops import schedule

    monkeypatch.setattr(cost_report, "utc_now", lambda: datetime(2026, 10, 19, 10, 0, tzinfo=UTC))
    await _world(tmp_path)
    assert await schedule.note_night_pass(OWNER, tmp_path) is True  # built: that takes a turn
    turns: list[float] = []
    db.turn_watchers.append(turns.append)
    try:
        assert await schedule.note_night_pass(OWNER, tmp_path) is False
    finally:
        db.turn_watchers.remove(turns.append)
    assert turns == []



async def test_the_nights_pass_looks_again_under_the_turn_and_keeps_a_final_report(js, tmp_path, monkeypatch):
    """The minute tick stores the day's final report after the pass looked and before it has the turn: it stays."""
    from app.jobsearch.loops import schedule
    from app.jobsearch.work import night_backup

    now = datetime(2026, 10, 19, 10, 0, tzinfo=UTC)
    monkeypatch.setattr(cost_report, "utc_now", lambda: now)
    monkeypatch.setattr(cost_report, "_FINALISED", set())

    async def nothing_working(*_):
        return True

    monkeypatch.setattr(night_backup, "nothing_working", nothing_working)
    await _world(tmp_path)
    look, looked = cost_report.night_due, []

    async def finalised_after_the_first_look(session, owner, data):
        night = await look(session, owner, data)
        looked.append(night)
        if len(looked) == 1:
            async with db.session_factory()() as other:
                assert await cost_report.note_final(other, OWNER, NIGHT, tmp_path, now)
                await other.commit()
        return night

    monkeypatch.setattr(cost_report, "night_due", finalised_after_the_first_look)
    built = await schedule.note_night_pass(OWNER, tmp_path)
    assert looked[0] == NIGHT
    async with db.read_session_factory()() as reader:
        row = (await reader.execute(select(CostNight).where(CostNight.night == NIGHT))).scalar_one()
    assert (built, row.data.get("final")) == (False, True)
