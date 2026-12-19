"""Where the app's reads leave from (docs/PRD.md 28.14): the two settings, the country guard before a run that reads
sites, and the proxy the app's own fetcher goes through. The exit-country check is a fake: no test reaches the network.
Everything is made up."""

import httpcore
import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app import db, egress
from app.jobsearch.browser import items as bd
from app.jobsearch.fetch import polite
from app.jobsearch.missions import boards_night
from app.jobsearch.missions import core as missions
from app.jobsearch.models import Mission, MissionRun
from app.jobsearch.profile.schema import Settings
from app.models.work import Notification
from tests.support import OWNER, load_profile

CONFIG = "C:/vpn/example.conf"
PROXY = "http://127.0.0.1:8630"


class Exit:
    """A fake of the exit-country check: the country it answers, or a failure, and how often it was asked."""

    def __init__(self, country: str | None = "DE", fail: bool = False) -> None:
        self.country, self.fail, self.asked = country, fail, 0

    async def __call__(self, proxy: str) -> str | None:
        self.asked += 1
        assert proxy == PROXY
        if self.fail:
            raise httpx.ConnectError("the tunnel is down")
        return self.country


@pytest.fixture
def tunnel(monkeypatch):
    """A tunnel the launcher started (its proxy is in the settings) and an exit that answers DE; no check made yet."""
    monkeypatch.setattr(egress.settings, "egress_proxy", PROXY)
    monkeypatch.setattr(egress, "_verdict", None)
    fake = Exit()
    monkeypatch.setattr(egress, "exit_country", fake)
    return fake


def _on(country: str = "DE", config: str = CONFIG) -> Settings:
    return Settings(wireguard_config=config, search_from=country)


# --- the two settings -------------------------------------------------------------------------------------------------


def test_both_settings_are_blank_by_default_and_the_country_is_a_two_letter_code_in_capitals():
    assert Settings().wireguard_config == "" and Settings().search_from == ""
    assert not egress.wanted(Settings())
    assert Settings(search_from=" de ").search_from == "DE"
    assert Settings(wireguard_config="  C:/a b/x.conf ").wireguard_config == "C:/a b/x.conf"
    for bad in ("GER", "D", "1A"):
        with pytest.raises(ValidationError):
            Settings(search_from=bad)


def test_the_trace_page_names_the_country_on_its_loc_line():
    assert egress.parse_country("fl=1\nip=192.0.2.1\nloc=de\ntls=TLSv1.3\n") == "DE"
    assert egress.parse_country("fl=1\nlocation=x\n") is None


# --- the guard --------------------------------------------------------------------------------------------------------


async def test_with_the_feature_off_nothing_is_checked_and_nothing_is_held(tunnel):
    await egress.verify(Settings())
    assert tunnel.asked == 0 and egress.blocked(Settings()) is None


async def test_reads_go_on_only_when_the_exit_is_the_chosen_country(tunnel):
    await egress.verify(_on("DE"))
    assert tunnel.asked == 1 and egress.blocked(_on("DE")) is None
    tunnel.country = "FR"
    await egress.verify(_on("DE"))
    assert "FR" in egress.blocked(_on("DE")) and "not DE" in egress.blocked(_on("DE"))


async def test_a_tunnel_that_is_down_or_was_never_started_holds_the_reads(tunnel, monkeypatch):
    tunnel.fail = True
    await egress.verify(_on())
    assert "does not answer" in egress.blocked(_on())
    monkeypatch.setattr(egress.settings, "egress_proxy", "")
    await egress.verify(_on())
    assert "not running" in egress.blocked(_on())
    assert tunnel.asked == 1, "with no proxy there is nothing to ask"


async def test_a_check_that_was_not_made_or_is_old_holds_the_reads_and_a_recent_one_is_reused(tunnel, monkeypatch):
    assert "not checked" in egress.blocked(_on())
    now = [1000.0]
    monkeypatch.setattr(egress, "clock", lambda: now[0])
    await egress.verify(_on())
    now[0] += 30
    await egress.verify(_on(), max_age=60)
    assert tunnel.asked == 1, "a verdict younger than max_age is kept"
    await egress.verify(_on())
    assert tunnel.asked == 2, "a run's own check is always made"
    now[0] += egress.FRESH_SECONDS + 1
    assert "not checked" in egress.blocked(_on())
    await egress.verify(_on("FR"))
    assert tunnel.asked == 3 and "not FR" in egress.blocked(_on("FR")), "another country is another check"


# --- a run that reads sites -------------------------------------------------------------------------------------------


async def _read_mission(session, **settings) -> Mission:
    await load_profile(session, OWNER, settings=settings)
    await missions.ensure(session, OWNER)
    return await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ))


async def test_a_run_whose_exit_is_the_wrong_country_reads_nothing_and_says_so_once_a_night(js, tunnel, monkeypatch):
    launched = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: launched.append(a))
    tunnel.country = "FR"
    async with db.session_factory()() as session:
        read = await _read_mission(session, wireguard_config=CONFIG, search_from="DE")
        await missions.verify_egress(session, OWNER, read.key)
        first = await missions.start(session, OWNER, read, by="schedule")
        await session.commit()
        await missions.verify_egress(session, OWNER, read.key)
        second = await missions.start(session, OWNER, read, by="you")
        await session.commit()
        runs = (await session.scalars(select(MissionRun).where(MissionRun.mission_id == read.id))).all()
        notices = await session.scalar(select(func.count()).select_from(Notification).where(
            Notification.owner == OWNER, Notification.kind == "egress_held"))
    # Edited on purpose (2.49.0, PRD 28.14): the schedule's own start now waits for the tunnel and writes no run, so it
    # stays due; before, it wrote a skipped run. A hand start still records the skipped run.
    assert first is None and second.outcome == "skipped" and len(runs) == 1
    assert "FR" in second.summary and second.ended_at is not None
    assert launched == [], "nothing was read"
    assert notices == 1, "one notice for the night, not one for each run"


@pytest.mark.parametrize("key", missions.EGRESS_GUARDED)
async def test_every_guarded_mission_is_held_when_the_exit_is_the_wrong_country(js, tunnel, monkeypatch, key):
    """R-NET-02: each mission that reads sites from this PC (`EGRESS_GUARDED`), not only the boards' read, is held."""
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: None)
    tunnel.country = "FR"
    async with db.session_factory()() as session:
        await _read_mission(session, wireguard_config=CONFIG, search_from="DE")
        mission = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == key))
        await missions.verify_egress(session, OWNER, key)
        entry = await missions.start(session, OWNER, mission, by="you")
        await session.commit()
        notices = await session.scalar(select(func.count()).select_from(Notification).where(
            Notification.owner == OWNER, Notification.kind == "egress_held"))
    assert tunnel.asked == 1
    assert entry.outcome == "skipped" and "FR" in entry.summary
    assert notices == 1


async def test_the_mail_mission_is_not_held_with_the_tunnel_wanted_and_down(js, tunnel, monkeypatch):
    """R-NET-03: the mail keeps statuses up to date, it does not search: no exit lookup, no skipped run, no notice."""
    monkeypatch.setattr(egress.settings, "egress_proxy", "")
    monkeypatch.setattr(egress.settings, "egress_wanted", True)
    async with db.session_factory()() as session:
        await _read_mission(session, wireguard_config=CONFIG, search_from="DE")
        mail = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ_MAIL))
        await missions.verify_egress(session, OWNER, mail.key)
        entry = await missions.start(session, OWNER, mail, by="you")
        await session.commit()
        notices = await session.scalar(select(func.count()).select_from(Notification).where(
            Notification.owner == OWNER, Notification.kind == "egress_held"))
    assert tunnel.asked == 0
    # With no mailbox set up the run is skipped for that reason alone, never for the tunnel.
    assert entry is None or entry.outcome != "skipped" or "No mailbox is connected" in entry.summary, entry.summary
    assert notices == 0


async def test_run_now_asks_the_exit_first_and_reads_when_it_is_right(js, tunnel, monkeypatch):
    launched = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: launched.append(a))
    async with db.session_factory()() as session:
        read = await _read_mission(session, wireguard_config=CONFIG, search_from="DE")
        ran = await missions.run_now(session, OWNER, read, by="you")
        await session.commit()
    assert tunnel.asked == 1 and ran.run["outcome"] == "running" and len(launched) == 1


async def test_a_run_with_the_feature_off_is_as_it_was_and_makes_no_check(js, tunnel, monkeypatch):
    launched = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: launched.append(a))
    async with db.session_factory()() as session:
        read = await _read_mission(session)
        ran = await missions.run_now(session, OWNER, read, by="you")
        await session.commit()
    assert tunnel.asked == 0 and ran.run["outcome"] == "running" and len(launched) == 1


async def test_a_mission_that_reads_no_sites_is_not_held(js, tunnel):
    tunnel.country = "FR"
    async with db.session_factory()() as session:
        await _read_mission(session, wireguard_config=CONFIG, search_from="DE")
        sweep = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.SWEEP))
        await missions.verify_egress(session, OWNER, sweep.key)
        entry = await missions.start(session, OWNER, sweep, by="you")
    assert tunnel.asked == 0
    assert entry is None or entry.outcome != "skipped"


# --- the browser's hand-outs ------------------------------------------------------------------------------------------


#: A fixed hour outside Claude's peak hours (they would answer first and hide the country check): 2 AM in Los Angeles.
OFF_PEAK = bd.datetime(2026, 11, 20, 10, 0, tzinfo=bd.UTC)


async def test_the_browser_is_handed_no_item_while_the_exit_is_the_wrong_country(js, tunnel):
    tunnel.country = "FR"
    async with db.session_factory()() as session:
        await _read_mission(session, wireguard_config=CONFIG, search_from="DE")
        browser = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.BROWSER))
        browser.state = "on"
        await session.commit()
        await bd._verify_egress(session, OWNER)
        why = await bd._why_not(session, OWNER, bd.WORKER, OFF_PEAK)
        assert why is not None and "FR" in why
        tunnel.country = "DE"
        await egress.verify(_on("DE"))
        assert await bd._why_not(session, OWNER, bd.WORKER, OFF_PEAK) is None


# --- the fetcher ------------------------------------------------------------------------------------------------------


def test_the_fetcher_goes_through_the_tunnels_proxy_when_there_is_one_and_checks_addresses_itself_when_not(monkeypatch):
    monkeypatch.setattr(egress.settings, "egress_proxy", "")
    assert isinstance(polite.default_transport(), polite.GuardedTransport)
    monkeypatch.setattr(egress.settings, "egress_proxy", PROXY)
    transport = polite.default_transport()
    assert not isinstance(transport, polite.GuardedTransport)
    assert isinstance(transport._pool, httpcore.AsyncHTTPProxy)
    assert transport._pool._proxy_url.host == b"127.0.0.1" and transport._pool._proxy_url.port == 8630


def test_a_read_through_the_tunnel_drops_an_idle_connection_before_a_server_closes_it_at_five_seconds(monkeypatch):
    """Found live on 2026-12-17: the limit was set on the direct pool alone, and the night reads through this one."""
    monkeypatch.setattr(egress.settings, "egress_proxy", PROXY)
    assert polite.default_transport()._pool._keepalive_expiry < 4.0


def test_the_fetcher_refuses_when_the_vpn_is_wanted_and_not_up_and_is_unchanged_when_not_wanted(monkeypatch):
    monkeypatch.setattr(egress.settings, "egress_proxy", "")
    monkeypatch.setattr(egress.settings, "egress_wanted", True)
    with pytest.raises(egress.EgressDown, match="the VPN is wanted and not up, so nothing is read"):
        polite.default_transport()
    with pytest.raises(egress.EgressDown):
        polite.Fetcher()
    monkeypatch.setattr(egress.settings, "egress_proxy", PROXY)
    assert not isinstance(polite.default_transport(), polite.GuardedTransport), "up: through the tunnel"
    monkeypatch.setattr(egress.settings, "egress_proxy", "")
    monkeypatch.setattr(egress.settings, "egress_wanted", False)
    assert isinstance(polite.default_transport(), polite.GuardedTransport), "no VPN wanted: a direct read as before"


async def test_inside_direct_ok_the_transport_is_the_tunnels_when_it_is_up_and_direct_when_not_and_the_door_shuts_after(
        monkeypatch):
    """R-NET-03: `direct_ok` only lifts the refusal. With the proxy set the transport is still the proxy's, with none it
    is the guarded direct one, and once the block ends a job search's transport is refused again."""
    monkeypatch.setattr(egress.settings, "egress_wanted", True)
    monkeypatch.setattr(egress.settings, "egress_proxy", PROXY)
    with polite.direct_ok():
        through = polite.default_transport()
        assert not isinstance(through, polite.GuardedTransport)
        assert isinstance(through._pool, httpcore.AsyncHTTPProxy)
        monkeypatch.setattr(egress.settings, "egress_proxy", "")
        assert isinstance(polite.default_transport(), polite.GuardedTransport)
    with pytest.raises(egress.EgressDown):
        polite.default_transport()
