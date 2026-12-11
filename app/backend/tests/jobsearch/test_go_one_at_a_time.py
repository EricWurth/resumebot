"""Launch checks the day's roles one at a time, top of the queue first, then opens them together (the owner, 2026-11-24:
"IN order of highest to lowest in teh queue", changed on 2026-12-01 by "yes, go with prepare then open"; docs/PRD.md
15.1.7): each role's mail and posting are checked in turn, every role before any tab opens, and the active roles open in
one window of the owner's browser, one tab each, in queue order. A closed posting opens no tab and builds nothing. The
page browser is asked only for a posting code cannot tell. Made-up roles, a launch stand-in that logs each open, a page
browser stand-in that logs each page it is asked for; nothing real is opened."""

import asyncio
from datetime import UTC, datetime, timedelta

from app.jobsearch import stages
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import go as apply_go
from app.jobsearch.browser import go_checks
from app.jobsearch.fetch import polite
from tests.builders import counted
from tests.jobsearch.test_apply_go_tabs import (
    GONE_AT_ENTRY,
    _go,
    _has_packets,
    _packets_of,
    _roles,
    _set_packets,
    _until,
    _world,
)
from tests.jobsearch.test_go_checks import (  # noqa: F401  (mailbox is a fixture)
    PAGES,
    TODAY,
    _mail,
    _packet,
    fixture_internet,
    mailbox,
    role,
)
from tests.support import OPEN_GO_PAGE, OWNER

CLOSED_PAGE = "<html><body><p>This job is no longer accepting applications.</p></body></html>"


def _slug(link: str) -> str:
    return link.rsplit("/", 1)[-1]


class Log:
    """What Launch did, in order: `page x` for each page the page browser was asked for, `open x` for each link the
    owner's browser was given (and `window` or `tab` for how)."""

    def __init__(self, monkeypatch, pages: dict | None = None) -> None:
        self.events: list[str] = []
        self.windows: list[str] = []
        self.pages = pages or {}

        async def browser_page(link: str):
            self.events.append(f"page {_slug(link)}")
            return browser_code.Page(url=link, status=200, html=self.pages.get(link, OPEN_GO_PAGE))

        async def launch(links, pause=None, browser="chrome", new_window=True):
            for link in links:
                self.events.append(f"open {_slug(link)}")
            self.windows.append("window" if new_window else "tab")

        monkeypatch.setattr(go_checks, "browser_page", browser_page)
        monkeypatch.setattr(apply_go, "go_launch", launch)


async def test_roles_are_all_checked_top_of_the_queue_first_and_then_opened_together(js, monkeypatch):
    log = Log(monkeypatch)
    await _world(role("c", fit=7), role("a", fit=9), role("b", fit=8))
    for slug in ("a", "b", "c"):
        await _packet(slug, "ready")
    done = await _go()
    assert log.events == ["page a", "page b", "page c", "open a", "open b", "open c"], (
        "the highest first; every role is checked before any is opened (the opens are one launch, in the same order)")
    assert [o["title"] for o in done["opened"]] == ["Product Lead a", "Product Lead b", "Product Lead c"]
    assert done["total"] == 3 and done["built"] == 3 and done["done"] is True


async def test_one_launch_opens_a_new_window_with_every_role_as_a_tab_and_a_later_go_opens_its_own(js, monkeypatch):
    log = Log(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8), role("c", fit=7))
    for slug in ("a", "b", "c"):
        await _packet(slug, "ready")
    await _go()
    assert log.windows == ["window"], "one launch call: a new window, the three links its tabs"
    await _go()  # a later Go begins its own window again
    assert log.windows == ["window", "window"]


async def test_every_role_is_checked_while_a_packet_is_built_and_nothing_opens_until_it_is_done(js, monkeypatch):
    log = Log(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("b", "ready")
    task = asyncio.create_task(apply_go.go(OWNER, poll=0.01, wait=30))
    try:
        await _until(lambda: _has_packets("a"))
        await asyncio.sleep(0.15)
        assert log.events == ["page a", "page b"], "both are checked, a's packet is being built: no tab is opened"
        assert apply_go.progress(OWNER)["current"]["title"] == "Product Lead a"
        await _set_packets("a", "ready")
        done = await asyncio.wait_for(task, 30)
    finally:
        if not task.done():
            task.cancel()
    assert log.events == ["page a", "page b", "open a", "open b"] and done["built"] == 2


async def test_an_opened_role_comes_first_and_builds_nothing_when_its_packet_exists(js, monkeypatch):
    log = Log(monkeypatch)
    await _world(role("x", fit=3, go_opened_at=datetime.now(UTC)), role("y", fit=9))
    await _packet("x", "ready")
    await _packet("y", "ready")
    done = await _go()
    assert log.events == ["page x", "page y", "open x", "open y"], "x was opened before: it keeps coming first"
    assert len(await _packets_of("x")) == 1 and len(await _packets_of("y")) == 1, "no packet is built again"
    assert [o["title"] for o in done["opened"]] == ["Product Lead x", "Product Lead y"]


async def test_a_closed_posting_found_in_code_opens_no_tab_and_builds_nothing(js, monkeypatch):
    log = Log(monkeypatch)
    monkeypatch.setattr(polite, "make", fixture_internet())  # code finds a's posting closed: no page browser needed
    await _world(role("a", fit=9, **GONE_AT_ENTRY, **counted()), role("b", fit=8))
    await _packet("b", "ready")
    done = await _go()
    assert log.events == ["page b", "open b"], "nothing is opened for a, and the page browser is not asked about it"
    assert await _packets_of("a") == [], "no packet is built for a role whose posting is closed"
    roles = await _roles()
    assert roles["a"].status == stages.GONE_QUIET and roles["a"].go_opened_at is None
    assert roles["b"].go_opened_at is not None
    assert [s["title"] for s in done["skipped"]] == ["Product Lead a"] and "closed" in done["skipped"][0]["why"]


async def test_the_page_browser_is_asked_only_for_a_posting_code_cannot_tell(js, monkeypatch):
    log = Log(monkeypatch)
    assert PAGES["/live"][0] == 200 and PAGES["/open"][0] == 200  # a page with posting data, and one with none
    monkeypatch.setattr(polite, "make", fixture_internet())
    live = "https://careers.example.test/live"
    await _world(role("x", fit=9, apply_url=live), role("y", fit=8, apply_url="https://careers.example.test/open"))
    await _packet("x", "ready")
    await _packet("y", "ready")
    await _go()
    assert log.events == ["page open", "open live", "open open"], (
        "code read x's posting data and found it open; it could not tell y, so the page browser was asked once")


async def test_a_page_the_page_browser_cannot_load_counts_as_open_and_the_role_opens(js, monkeypatch):
    log = Log(monkeypatch)

    async def unavailable(link):
        log.events.append(f"page {_slug(link)}")
        raise browser_code.BrowserUnavailable("not now")

    monkeypatch.setattr(go_checks, "browser_page", unavailable)
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    done = await _go()
    assert log.events == ["page a", "open a"] and [o["title"] for o in done["opened"]] == ["Product Lead a"]


async def test_a_role_checked_within_the_freshness_hours_is_not_asked_of_the_page_browser_again(js, monkeypatch):
    log = Log(monkeypatch)

    async def no_turn(owner):  # the pipeline's turn would check a role that came into Ready again
        return None

    monkeypatch.setattr(apply_go, "_turn", no_turn)
    await _world(role("a", fit=9, go_check=go_checks.OPEN, go_checked_at=datetime.now(UTC)))
    await _packet("a", "ready")
    await _go()
    assert log.events == ["open a"]


async def test_the_status_says_the_real_step_with_counts(js, monkeypatch):
    seen: list[tuple] = []
    Log(monkeypatch)
    real = apply_go.save

    async def save(owner):
        shown = apply_go.progress(owner)
        seen.append((shown["phase"], shown["checked"], shown["check_total"], (shown["current"] or {}).get("step")))
        await real(owner)

    monkeypatch.setattr(apply_go, "save", save)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _packet("b", "ready")
    await _go()
    assert ("checking", 0, 2, apply_go.CHECKING) in seen and ("checking", 1, 2, apply_go.CHECKING) in seen
    assert ("opening", 2, 2, None) in seen, "every role is checked before the window opens"
    phases = [phase for phase, *_ in seen]
    assert phases.index("opening") > max(n for n, phase in enumerate(phases) if phase == "checking")


async def test_a_role_the_mail_confirms_in_pass_1_is_applied_and_its_posting_is_read_by_no_one(
        js, monkeypatch, mailbox):  # noqa: F811
    """R-LCH-02: the mail is looked at before the posting; a sure confirmation ends the role's turn at once."""
    log = Log(monkeypatch)
    asked: list[str] = []
    monkeypatch.setattr(polite, "make", fixture_internet(asked))
    packets: list = []
    real_ask = apply_go._ask_next

    async def ask(state, owner, role_id):
        packets.append(role_id)
        return await real_ask(state, owner, role_id)

    monkeypatch.setattr(apply_go, "_ask_next", ask)
    mailbox.messages = [_mail(1, "Thank you for applying to Product Lead a",
                              "Firm a Careers <no-reply@firma.example.test>",
                              "We received your application for Product Lead a at Firm a.", TODAY - timedelta(days=2))]
    await _world(role("a", fit=9, apply_url="https://careers.example.test/mailed-a"), role("b", fit=8))
    await _packet("b", "ready")
    async def no_turn(owner):  # the pipeline's turn would check a role that came into Ready in code, at entry
        return None

    monkeypatch.setattr(apply_go, "_turn", no_turn)
    done = await _go()
    roles = await _roles()
    assert roles["a"].status == stages.APPLIED and roles["a"].go_opened_at is None
    assert "/mailed-a" not in asked, "code never read the posting of a role the mail already confirmed"
    assert log.events == ["page b", "open b"], "the page browser was not asked about it, and no tab was opened"
    assert packets == [], "no packet was asked for it (b's is finished)"
    [skip] = done["skipped"]
    assert skip["title"] == "Product Lead a" and "already applied" in skip["why"]
