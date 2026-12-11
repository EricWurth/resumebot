"""The fake internet of a night: the app's own fetcher (`polite.Fetcher`, with its pace, robots.txt, refusals and stops)
over an `httpx.MockTransport` that answers from a script, and a stand-in reader for a job system that makes its
requests through that fetcher. Every request that reaches the transport writes one ledger row (`via` "plain") with the
status label the script gave it, so the checker reads what the app really sent.

Made-up hosts only (`*.example.test`). A scenario says which hosts have boards (`Board`) and what each host answers
(`Rule`): by the request's place in the host's own count (`nth`), or by a window of virtual time (`window`). With no
rule a host answers 200, and its robots.txt allows everything."""

import asyncio
import contextvars
from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from app.jobsearch.adapters import AdapterError, Listing, _posting
from app.jobsearch.fetch import host_stops, polite, soft_limits

from ._ledger import OK, Ledger, Row

ROBOTS_OK = "User-agent: *\nDisallow:\n"
#: Ledger labels a scenario lane gives (the rest are `_ledger`'s): a 429 that cleared on the retry after its wait (a
#: back-off, nothing rested), and the first sign of a soft limit (a listing that came back empty).
BACKOFF, SOFT_SIGN = "backoff", "soft_sign"
#: The body of a listing that is empty, where results were expected: a soft limit's sign (`soft_limits.EMPTY_SEARCH`).
EMPTY = "no results"
#: Who made a request, when it is not the night's own read of a host: a scenario's hook sets it for what the owner
#: starts himself (a label that begins `owner`), and the tasks the hook's call starts carry it.
ACTOR: contextvars.ContextVar[str | None] = contextvars.ContextVar("night_actor", default=None)
#: A posting's text: long enough not to be taken for a list's snippet.
TEXT = ("The role leads the work, sets priorities, manages the team and reports to the executive team. " * 4).strip()


@dataclass(frozen=True)
class Answer:
    """What a host says: the HTTP status and body, and the label the ledger gives the request (`_ledger.OK`,
    `REFUSAL`, or one of `COUNTS_NOTHING`). `latency` is the virtual seconds the answer takes. `fail` makes the request
    raise instead: "timeout" or "down"."""

    status: int = 200
    body: str = "ok"
    headers: tuple[tuple[str, str], ...] = ()
    label: str = OK
    latency: float = 0.3
    fail: str | None = None


@dataclass(frozen=True)
class Rule:
    """`answer` is given to a request to `host` whose path starts with `path`, when it is the `nth` such request (1 is
    the first; a tuple lists several; None is every one) and its time is in `window` (seconds from the start, from and
    before). The first rule that fits wins."""

    host: str
    answer: Answer
    path: str = ""
    nth: int | tuple[int, ...] | None = None
    window: tuple[float, float] | None = None


@dataclass(frozen=True)
class Board:
    """An employer's board: `host` serves it, `system` is the label of the job system it is on (a scenario's
    `group_of` names the same label), `roles` the titles it lists."""

    host: str
    employer: str
    system: str
    roles: tuple[str, ...] = ("Director of Programs",)
    #: Postings the board lists that the night finds already stored, passed through the code gates and owed their text
    #: (their pages are `/jobs/owed-<n>`; `_world.World.build` stores them).
    owed: int = 0


class FakeNet:
    """The transport's handler. Not a test double of the fetcher: the fetcher is the real one and talks to this."""

    def __init__(self, ledger: Ledger, rules: tuple[Rule, ...], clock) -> None:
        self.ledger = ledger
        self.rules = rules
        self.clock = clock
        self._seen: dict[tuple[str, str], int] = defaultdict(int)
        self._counts: dict[int, int] = defaultdict(int)

    def answer_for(self, host: str, path: str, at: float) -> Answer:
        for number, rule in enumerate(self.rules):
            if rule.host != host or not path.startswith(rule.path):
                continue
            self._counts[number] += 1
            nth = (rule.nth,) if isinstance(rule.nth, int) else rule.nth
            if nth is not None and self._counts[number] not in nth:
                continue
            if rule.window is not None and not rule.window[0] <= at < rule.window[1]:
                continue
            return rule.answer
        if path == "/robots.txt":
            return Answer(body=ROBOTS_OK, latency=0.1)
        return Answer()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        at = self.clock.t
        answer = self.answer_for(host, path, at)
        actor = ACTOR.get() or f"read:{host}"
        row = self.ledger.begin(Row(at, host, "plain", answer.label, actor, None, answer.latency))
        await asyncio.sleep(answer.latency)
        self.ledger.end(row, dur=answer.latency)
        if answer.fail == "timeout":
            raise httpx.ReadTimeout("scripted", request=request)
        if answer.fail == "down":
            raise httpx.ConnectError("scripted", request=request)
        return httpx.Response(answer.status, text=answer.body, headers=dict(answer.headers), request=request)

    def make(self) -> polite.Fetcher:
        """What `polite.make` is while a night runs: the app's own fetcher, at its own pace, over this transport."""
        return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(self.handle), follow_redirects=True))


class FakeSystem:
    """A job system's reader, standing in for one of the app's: its list and its descriptions are requests to the
    board's host through the fetcher it is given, so the fetcher's rules hold for them as for any reader. `calm` is the
    job system's own attribute (`groups.is_calm`)."""

    filters = False
    places = False
    page_only = False

    def __init__(self, key: str, boards: tuple[Board, ...], calm: bool = False) -> None:
        self.key = key
        self.calm = calm
        self.boards = {b.host: b for b in boards}

    async def read(self, fetch, board) -> Listing:
        host = board["host"]
        reply = await fetch.get(f"https://{host}/jobs")
        if reply.status_code != 200:
            raise AdapterError(f"{host} answered {reply.status_code}", reply.status_code)
        found = self.boards[host]
        if reply.text == EMPTY:  # a search that returns nothing: one sign; a second page that is cut short is two
            signs = soft_limits.Signs(host)
            signs.sign(soft_limits.EMPTY_SEARCH)
            more = await fetch.get(f"https://{host}/jobs?page=2")
            if more.status_code == 200 and more.text == EMPTY and signs.sign(soft_limits.CAPPED):
                await host_stops.record_fetch_rest(host, signs.reason())
                raise polite.Rested(signs.reason())
            return Listing([])
        if reply.headers.get("x-more"):  # a listing of two pages: the second is a request of its own
            more = await fetch.get(f"https://{host}/jobs?page=2")
            if more.status_code != 200:
                raise AdapterError(f"{host} answered {more.status_code}", more.status_code)
        return Listing([
            _posting(ext_id=f"{host.split('.')[0]}-{i}", title=title, location="Remote", work_mode="remote",
                     url=f"https://{host}/jobs/{i}")
            for i, title in enumerate(found.roles, 1)] + [
            _posting(ext_id=f"owed-{n}", title=found.roles[0], location="Remote", work_mode="remote",
                     url=f"https://{host}/jobs/owed-{n}")
            for n in range(1, found.owed + 1)])

    async def read_asked(self, fetch, board, ask) -> Listing:
        return await self.read(fetch, board)

    async def detail(self, fetch, board, posting) -> dict:
        reply = await fetch.get(posting["url"])
        if reply.status_code != 200:
            raise AdapterError(f"{board['host']} answered {reply.status_code}", reply.status_code)
        return {"text": TEXT + f" ({posting['title']})"}

    @staticmethod
    def parts(host: str) -> dict:
        """The address parts an employer's board holds: every one a job system may need, so the board is whole whichever
        system's address rules the label is mapped to."""
        slug = urlsplit(f"https://{host}").hostname.split(".")[0]
        return {"slug": slug, "tenant": slug, "site": slug, "company": slug, "host": host}
