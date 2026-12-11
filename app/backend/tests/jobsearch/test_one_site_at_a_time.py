"""One site of a job system is read at a time, in every path, and in a new order each night (the owner, 2026-11-24:
"No more of the same type of site conccurrently. You can't run 2 [of one job system] at hte sametime. Do one after
the next." and "Randomize the order within our window. Don't do theem in the same order so its not always 1am that a
site fires off"). Every site and job system here is made up; the clock and the sleep are replaced."""

import asyncio
import random
import uuid
from types import SimpleNamespace

import httpx
import pytest

from app.jobsearch import adapters
from app.jobsearch.fetch import groups, polite
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import site_reads, sourced
from app.sites import registry
from tests.night._clock import run_virtual

SYS_A, SYS_B = "system:sysa", "system:sysb"


@pytest.fixture
def systems(monkeypatch):
    """Two made-up job systems, `sysa` and `sysb`, each with hosts under `<name>.test`."""
    boards = {"sysa.test": SimpleNamespace(key="sysa", kind="job_system", public_api=True),
              "sysb.test": SimpleNamespace(key="sysb", kind="job_system", public_api=False)}

    def for_host(host):
        host = (host or "").lower()
        return next((r for d, r in boards.items() if host == d or host.endswith("." + d)), None)

    monkeypatch.setattr(registry, "for_host", for_host)
    real = registry.current()

    class Stand:
        runbooks = list(boards.values())

        def __getattr__(self, name):
            return getattr(real, name)

    monkeypatch.setattr(registry, "current", Stand)
    monkeypatch.setitem(adapters.ADAPTERS, "sysa", object())
    monkeypatch.setitem(adapters.ADAPTERS, "sysb", object())
    return boards


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def nap(_):
        await asyncio.sleep(0)

    monkeypatch.setattr(groups, "sleep", nap)
    monkeypatch.setattr(groups, "ACTIVE", None)


class Holder:
    """A read of another task that holds a group's turn until told to let go (a turn held in the task that asks is no
    other site's)."""

    def __init__(self, group: str, site: str, kind: str = groups.TURN) -> None:
        self.release = asyncio.Event()
        self.held = asyncio.Event()
        self.task = asyncio.ensure_future(self._run(group, site, kind))

    async def _run(self, group: str, site: str, kind: str) -> None:
        async with groups.site_turn(group, site, kind):
            self.held.set()
            await self.release.wait()

    async def __aenter__(self) -> "Holder":
        await self.held.wait()
        return self

    async def __aexit__(self, *exc) -> None:
        self.release.set()
        await self.task


class Watch:
    """Which sites are inside a read now, per group, and the most that were at once."""

    def __init__(self) -> None:
        self.inside: dict[str, set[str]] = {}
        self.most: dict[str, int] = {}
        self.together = 0
        self.log: list[tuple[str, str, str]] = []  # (what, group, site)

    async def run(self, group: str, site: str, steps: int = 4) -> None:
        here = self.inside.setdefault(group, set())
        here.add(site)
        self.log.append(("begin", group, site))
        self.most[group] = max(self.most.get(group, 0), len(here))
        self.together = max(self.together, sum(1 for s in self.inside.values() if s))
        for _ in range(steps):
            await asyncio.sleep(0)
        self.log.append(("end", group, site))
        here.discard(site)


# --- one site at a time, whichever path asks ---


async def test_two_sites_of_one_job_system_never_overlap_in_any_path_but_two_job_systems_do(systems):
    night = groups.Night("2026-11-24", rng=random.Random(1))
    watch = Watch()

    async def listing(group, site):  # the night's listing read
        async with night.turn(group, site):
            await watch.run(group, site)

    async def details(group, site):  # a site's postings, read as one batch
        async with groups.site_turn(group, site, groups.BATCH):
            await watch.run(group, site)

    async def request(group, site):  # one plain request of the fetcher
        async with groups.site_turn(group, site, groups.SINGLE):
            await watch.run(group, site, 1)

    await asyncio.gather(
        listing(SYS_A, "a1"), details(SYS_A, "a2"), request(SYS_A, "a3"), listing(SYS_A, "a4"), details(SYS_A, "a5"),
        listing(SYS_B, "b1"), details(SYS_B, "b2"), request(SYS_B, "b3"))
    assert watch.most == {SYS_A: 1, SYS_B: 1}
    assert watch.together == 2, "different job systems were read side by side"


async def test_the_reads_of_one_site_share_its_turn_and_all_end_before_the_next_site_begins(systems):
    watch = Watch()

    async def one(site, kind):
        async with groups.site_turn(SYS_A, site, kind):
            await watch.run(SYS_A, site)

    await asyncio.gather(one("a1", groups.TURN), one("a1", groups.BATCH), one("a1", groups.BATCH),
                         one("a2", groups.TURN), one("a2", groups.BATCH))
    assert watch.most[SYS_A] == 1
    sites = [site for what, _g, site in watch.log if what == "begin"]
    assert sites.count("a1") == 3 and sites.count("a2") == 2
    changes = [s for i, s in enumerate(sites) if i == 0 or sites[i - 1] != s]
    assert len(changes) == 2, "one site's reads, then the other's, never mixed"


async def test_a_read_inside_a_sites_turn_takes_no_second_turn_so_it_cannot_wait_for_itself(systems):
    async with groups.site_turn(SYS_A, "a1", groups.TURN):
        async with groups.site_turn(SYS_A, "a2", groups.BATCH):  # a nested read of the group: no new site
            async with groups.site_turn(SYS_A, "a3", groups.SINGLE):
                assert groups.holding()
    assert not groups.holding()


async def test_a_turn_that_does_not_come_before_the_deadline_is_given_up_and_leaves_the_group_free(systems):
    async with Holder(SYS_A, "a1"):
        with pytest.raises(groups.TurnTimeUp):
            async with groups.site_turn(SYS_A, "a2", groups.BATCH, deadline=groups.now() + 0.01):
                pytest.fail("the turn was not to come")
    async with asyncio.timeout(1):
        async with groups.site_turn(SYS_A, "a3", groups.BATCH):
            pass


async def test_a_waiter_that_is_cancelled_is_no_waiter_and_a_try_is_turned_away_only_by_the_nights_own_reads(systems):
    one_off = groups.Night("2026-11-24")
    one_off.spread = False
    async with Holder(SYS_A, "a1", groups.BATCH):  # a batch is no night's turn: a try is not turned away
        assert not groups.night_wants(SYS_A)
    async with Holder(SYS_A, "a1"):
        waiter = asyncio.ensure_future(groups.site_turn(SYS_A, "a2", groups.TURN).__aenter__())
        await asyncio.sleep(0)
        assert groups.night_wants(SYS_A)
        with pytest.raises(groups.NightBusy):
            async with one_off.turn(SYS_A, "try"):
                pass
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
    assert not groups.night_wants(SYS_A)


# --- the descriptions of a site's postings: a site at a time ---


def _posting(system, site, n):
    return SimpleNamespace(ats=system, employer_id=site, url=f"https://{site}.{system}.test/p{n}")


async def test_a_sites_descriptions_are_all_read_before_the_next_site_of_its_system_begins(systems):
    watch = Watch()
    rows = [_posting("sysa", f"a{s}", n) for n in range(3) for s in range(3)] + [_posting("sysb", "b0", 0)]

    async def read(posting):
        await watch.run(groups.group_of(posting.ats, None), posting.employer_id, 3)
        return posting.url

    out = await postings.read_by_site(SimpleNamespace(deadline=None), rows, read)
    assert out == [p.url for p in rows], "each page is given back in its posting's place"
    begun = [site for what, group, site in watch.log if what == "begin" and group == SYS_A]
    changes = [s for i, s in enumerate(begun) if i == 0 or begun[i - 1] != s]
    assert len(begun) == 9 and sorted(changes) == ["a0", "a1", "a2"], "a site's reads were mixed with another site's"
    assert watch.most[SYS_A] == 1
    assert watch.together == 2, "the other job system was read beside it"


async def test_a_sites_descriptions_wait_for_a_listing_of_another_site_of_the_same_system(systems):
    watch = Watch()
    night = groups.Night("2026-11-24")

    async def listing():
        async with night.turn(SYS_A, "a1"):
            await watch.run(SYS_A, "a1", 6)

    async def read(posting):
        await watch.run(SYS_A, posting.employer_id, 1)

    await asyncio.gather(listing(), postings.read_by_site(
        SimpleNamespace(deadline=None), [_posting("sysa", "a2", 0), _posting("sysa", "a2", 1)], read))
    assert watch.most[SYS_A] == 1


async def test_a_site_whose_turn_did_not_come_before_the_reads_time_ran_out_is_not_begun(systems):
    async def read(posting):
        return "page"

    async with Holder(SYS_A, "a1"):
        out = await postings.read_by_site(SimpleNamespace(deadline=groups.now() + 0.01),
                                          [_posting("sysa", "a2", 0)], read)
    assert out == [postings.NOT_BEGUN]


# --- the fetcher: any request to a job system's host that no lease covers takes the group's lease ---


class Counting:
    def __init__(self) -> None:
        self.open: set[str] = set()
        self.most = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        self.open.add(request.url.host)
        self.most = max(self.most, len(self.open))
        await asyncio.sleep(0.01)
        self.open.discard(request.url.host)
        return httpx.Response(200, text="ok")


def _fetcher(site):
    return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(site)), per_host_seconds=0.0)


async def test_requests_to_two_tenants_of_one_job_system_are_never_open_together_through_any_fetcher(systems):
    site = Counting()
    one, two = _fetcher(site), _fetcher(site)  # each path makes a fetcher of its own
    await asyncio.gather(*(f.get(f"https://t{n}.sysa.test/jobs") for n, f in enumerate([one, two] * 3)))
    assert site.most == 1


async def test_requests_to_two_job_systems_and_a_plain_host_are_open_together(systems):
    site = Counting()
    fetch = _fetcher(site)
    await asyncio.gather(fetch.get("https://t1.sysa.test/jobs"), fetch.get("https://t1.sysb.test/jobs"),
                         fetch.get("https://plain.test/jobs"))
    assert site.most == 3


async def test_a_request_inside_a_sites_batch_takes_no_second_turn(systems):
    site = Counting()
    fetch = _fetcher(site)
    async with groups.site_turn(SYS_A, "a1", groups.BATCH):
        await asyncio.gather(fetch.get("https://t1.sysa.test/jobs"), fetch.get("https://t1.sysa.test/jobs?page=2"))


async def test_a_request_whose_turn_does_not_come_before_the_reads_time_ran_out_is_a_rest_not_a_refusal(systems):
    fetch = _fetcher(Counting())
    fetch.deadline = groups.now() + 0.01
    async with Holder(SYS_A, "a1"):
        with pytest.raises(polite.TurnLate) as late:
            await fetch.get("https://t2.sysa.test/jobs")
    assert isinstance(late.value, polite.Rested) and not fetch._robots_failed


async def test_a_request_gives_its_own_queue_wait_to_the_hook_and_is_given_up_at_the_turn_limit(systems):
    fetch = _fetcher(Counting())
    seen: list[bool] = []
    fetch.on_queue, fetch.turn_limit = seen.append, 0.01
    async with Holder(SYS_A, "a1"):
        with pytest.raises(polite.TurnLate):
            await fetch.get("https://t2.sysa.test/jobs")
    assert seen == [True, False], "told when the wait began and when it ended, though no turn came"


def test_a_boards_read_limit_does_not_count_the_wait_for_the_job_systems_turn(systems, monkeypatch):
    """The limit is the site's time: a turn that comes late (the app's own queue) leaves the read all of it.

    Runs on the virtual clock (a 0.05 s limit, a 0.2 s wait): `asyncio.timeout` is what is under test, and a loaded
    machine cannot make the wait late or the limit early.
    """
    monkeypatch.setattr(sourced, "BOARD_READ_SECONDS", 0.05)

    async def main(clock) -> None:
        fetch = _fetcher(Counting())
        holder = Holder(SYS_A, "a1")
        await holder.held.wait()
        asyncio.get_running_loop().call_later(0.2, holder.release.set)  # the queue clears after four times the limit
        async with sourced._read_limit(fetch):
            reply = await fetch.get("https://t2.sysa.test/jobs")
        await holder.task
        assert reply.status_code == 200
        with pytest.raises(TimeoutError):  # a read that is slow itself keeps the limit
            async with sourced._read_limit(fetch):
                await asyncio.sleep(0.2)

    run_virtual(main)


# --- a new order each night, the same all night, in every path ---


def test_two_nights_give_a_job_system_different_first_sites_and_different_first_request_times():
    sites = [f"site{n}" for n in range(20)]
    nights = [f"2026-12-{d:02d}" for d in range(1, 13)]
    first_sites = {groups.Night(n).order(SYS_A, sites)[0] for n in nights}
    first_times = {round(groups.Night(n).offset(SYS_A), 3) for n in nights}
    assert len(first_sites) > 3 and len(first_times) == len(nights), "a new first site and a new first time each night"
    one, again = groups.Night("2026-12-01"), groups.Night("2026-12-01")
    assert one.order(SYS_A, sites) == again.order(SYS_A, sites) and one.offset(SYS_A) == again.offset(SYS_A)
    assert groups.Night("2026-12-01").order(SYS_A, sites) != groups.Night("2026-12-02").order(SYS_A, sites)
    assert groups.Night("2026-12-01").offset(SYS_A) != groups.Night("2026-12-02").offset(SYS_A)


def test_the_order_of_the_job_systems_themselves_is_drawn_again_each_night():
    names = [SYS_A, SYS_B, "plain.test", "other.test"]
    firsts = {groups.Night(f"2026-12-{d:02d}").sequence(names)[0] for d in range(1, 21)}
    assert len(firsts) >= 3


def test_the_listing_reads_and_the_descriptions_take_the_same_order_of_sites(systems):
    def read(n):
        return site_reads.SiteRead(SimpleNamespace(url=f"https://{n}.example.test"), None, None, SYS_A)

    reads = [read(n) for n in range(10)]
    night = groups.Night("2026-12-05")
    listed = [r.site.url for r in site_reads.ordered(night, reads)]
    assert listed == [r.site.url for r in night.order(SYS_A, list(reads))]
    # the descriptions' chain asks the night's order of the same sites, by key
    keys = [str(uuid.UUID(int=n)) for n in range(10)]
    groups.ACTIVE = night
    assert groups.sites_in_order(None, SYS_A, keys) == night.order(SYS_A, keys)
    assert groups.sites_in_order(None, SYS_A, keys) != groups.Night("2026-12-06").order(SYS_A, keys)


async def test_the_descriptions_of_a_system_are_read_site_by_site_in_the_nights_order_not_by_id_or_age(systems):
    keys = [f"a{n:02d}" for n in range(12)]
    rows = [_posting("sysa", key, 0) for key in keys]
    began: dict[str, list[str]] = {}

    async def run(night_key):
        groups.ACTIVE = groups.Night(night_key)
        order: list[str] = []

        async def read(posting):
            order.append(posting.employer_id)

        await postings.read_by_site(SimpleNamespace(deadline=None), rows, read)
        began[night_key] = order

    await run("2026-12-01")
    first = list(began["2026-12-01"])
    await run("2026-12-01")
    assert began["2026-12-01"] == first == groups.Night("2026-12-01").order(SYS_A, keys)
    await run("2026-12-02")
    assert began["2026-12-02"] != first and sorted(began["2026-12-02"]) == keys
    assert first != keys, "not the order of the ids"


def test_the_browser_queue_hands_items_of_one_kind_and_priority_out_in_an_order_drawn_anew_each_night():
    from app.jobsearch.browser import takeable
    from app.jobsearch.browser.pace import READ

    def row(n):
        return SimpleNamespace(id=uuid.UUID(int=n), kind=READ, priority=1, order_at=None, created_at=None)

    rows = [row(n) for n in range(15)]

    def order(night):
        return [r.id for r in sorted(rows, key=lambda r: takeable._order(r, night))]

    assert order("2026-12-01") == order("2026-12-01")
    assert order("2026-12-01") != order("2026-12-02")
    assert order("2026-12-01") != [r.id for r in rows], "not the order of the ids"


async def test_a_page_load_of_the_browser_waits_for_the_site_of_its_job_system_that_is_being_read(systems, monkeypatch):
    held = asyncio.Event()
    release = asyncio.Event()
    events: list[str] = []

    async def night_read():
        async with groups.site_turn(SYS_A, "one.sysa.test", groups.TURN):
            events.append("night begins")
            held.set()
            await release.wait()
            events.append("night ends")

    async def page_load():
        async with groups.page_turn_lease("two.sysa.test"):
            events.append("page loads")

    night = asyncio.create_task(night_read())
    await held.wait()
    load = asyncio.create_task(page_load())
    for _ in range(5):
        await asyncio.sleep(0)
    assert events == ["night begins"], "another site of the job system waits for the holder"
    release.set()
    await asyncio.gather(night, load)
    assert events == ["night begins", "night ends", "page loads"]


async def test_a_page_load_whose_turn_does_not_come_in_time_is_given_up_and_a_plain_host_takes_no_lease(
        systems, monkeypatch):
    monkeypatch.setattr(groups, "PAGE_TURN_WAIT", 0.0)  # the load's time is already up when it asks
    release = asyncio.Event()
    held = asyncio.Event()

    async def night_read():
        async with groups.site_turn(SYS_A, "one.sysa.test", groups.TURN):
            held.set()
            await release.wait()

    night = asyncio.create_task(night_read())
    await held.wait()
    async with groups.page_turn_lease("plain.test"):
        pass  # no job system: no lease, no wait
    with pytest.raises(groups.TurnTimeUp):
        async with groups.page_turn_lease("two.sysa.test"):
            raise AssertionError("loaded")
    release.set()
    await night
