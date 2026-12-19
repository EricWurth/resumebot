"""What the night harness owes an engine restart: the module state it clears (RESTART), and the module-level tables it
leaves alone (CONSTANTS). `test_guards.test_every_piece_of_module_state_is_classified` scans the app's night code for a
module-level dict, list, set, weak dict, counter, `random.Random` or lock and fails on one named in neither list, so a
state added later is classified on purpose, not missed by the harness. Keys are `<dotted module>:<name>`. An entry of
either list that is no longer a module-level name fails too, so the lists only shrink with the code. Both lists were
read off the autouse fixtures of `tests/conftest.py` (`_fresh_host_pace`, `no_stops_carry_over`,
`robots_answers_are_not_kept_between_tests`, `no_first_read_leaves_its_test`, ...) and the modules themselves.

An all-capital name that holds a literal table is a constant by the codebase's own convention and needs no entry unless
it is state (`polite:HOST_SECONDS` and the `RNG`s are, and are in RESTART). A lowercase one is state unless it is in
CONSTANTS with its reason."""

_F = "app.jobsearch.fetch."
_B = "app.jobsearch.browser."
_W = "app.jobsearch.work."
_P = "app.jobsearch.pool."

# Module state an engine restart empties. The harness clears each between nights.
RESTART: dict[str, str] = {
    # the fetch layer
    _F + "groups:_NIGHTS": "the night's pacers by search day",
    _F + "groups:_DEFAULT": "the default pacer by group",
    _F + "groups:_LEARN": "learning pacers by group",
    _F + "groups:ACTIVE": "the night in force",
    _F + "groups:RNG": "the order of the day's groups",
    _F + "groups:_REFUSED_BOARDS": "boards refused tonight",
    _F + "groups:_SAVES": "unfinished saves",
    _F + "groups:_LOCKS": "a group's lock, by event loop",
    _F + "groups:_FIRST_PLANS": "when a group's first request of a visit was planned to go",
    _F + "groups:_READY": "the groups a taker said it has items ready in (the kanban rule)",
    _P + "cost_report:_FINALISED": "the days whose report this process already made final",
    _F + "groups:_LEASES": "a group's lease, by event loop",
    _F + "polite:_HOST_PACE": "each host's pace, by event loop (cleared by _fresh_host_pace)",
    _F + "polite:RNG": "the random waits",
    _F + "polite:HOST_SECONDS": "each host's own pace",
    _F + "polite:_ROBOTS": "robots.txt answers kept for the day",
    _F + "polite:_ROBOTS_LOADING": "robots.txt reads in flight",
    _F + "polite:_ROBOTS_UNREAD": "hosts whose robots.txt could not be read today",
    _F + "host_stops:_ends": "the stops in force, in memory",
    _F + "host_stops:_ending": "stops being ended",
    _F + "host_stops:_counted": "refusals already counted",
    _F + "host_stops:_unsaved": "stops not yet saved",
    _F + "host_clock:_plain_in_flight": "plain requests in flight by key (the pacer clock)",
    _F + "host_clock:_plain_end": "when a plain request last ended by key (the pacer clock)",
    _F + "host_clock:_open_tabs": "tabs open by key (the pacer clock)",
    _F + "host_clock:_page_end": "when a page load last ended by key (the pacer clock)",
    _F + "light_check:_run": "light checks run tonight",
    _F + "light_check:_retry": "hosts waiting for a light check",
    _F + "refusal_log:_hosts": "requests by host tonight",
    _F + "refusal_log:_last_sent": "the last request sent per host",
    _F + "refusal_log:_ok": "answered requests per host",
    _F + "refusal_log:_gap_prev": "the previous gap per host",
    _F + "refusal_log:_headers_said": "hosts whose headers were logged",
    _F + "refusal_log:_gone": "gone postings per host",
    _F + "refusal_log:_systems": "the night's tally by job system",
    _F + "cloudflare:_written": "bot-check notes written",
    _F + "cloudflare:_pending": "bot-check notes waiting",
    _F + "traffic:_plain": "plain requests and bytes",
    _F + "traffic:_unchanged": "plain requests answered 304",
    _F + "traffic:_pages": "page loads and bytes",
    _F + "traffic:_sites": "hosts reached",
    _F + "traffic:_memory": "the page browser's peak size",
    _F + "traffic:_base": "the counters at the night's start",
    _F + "tunnel_meter:_last": "the tunnel counter's last reading",
    _F + "tunnel_meter:_pending": "tunnel change not yet written",
    _F + "tunnel_meter:_ledger": "the app's counters at the day's first and latest reading",
    _F + "tunnel_meter:_began": "days written into a row",
    _F + "tunnel_meter:_flushed_at": "the last tunnel flush",
    _F + "tunnel_meter:_FLUSH_LOCKS": "the tunnel flush's lock, by event loop",
    _F + "day_counts:_last": "the traffic counters as last noted into the day's tally",
    _F + "day_counts:_started": "the days this process has begun counting",
    _F + "day_counts:_noted_hosts": "the hosts already given to the day's tally",
    _F + "day_counts:_noted_peak": "the browser peak already given to the day's tally",
    _F + "day_counts:_carried": "what earlier processes of the day stored (reloaded once a day)",
    # the browser
    _B + "camoufox:_locks": "the page browser's locks",
    _B + "camoufox:_RUNNING": "page browsers running",
    _B + "camoufox:_camoufox_failed": "why Camoufox failed to launch in this program (the next start tries it again)",
    _B + "code:_board": "the board being read",
    _B + "code:_board_lock": "the board lock",
    _B + "code:_flying": "reads in flight",
    _B + "code:_handing": "items being handed over",
    _B + "code:_digested": "postings digested tonight",
    _B + "go:_runs": "Go runs",
    _B + "go:_tasks": "Go tasks",
    _B + "handback:_tab_failed": "tabs that failed",
    _B + "handback:_unloaded": "pages that could not be loaded",
    _B + "handback:_wait_until": "when a hand-back waits until",
    _B + "items:_due": "browser items due",
    _B + "items:_looked_due": "when items were last looked at",
    _B + "mcp:_digesting": "sessions with a page digest running",
    _B + "pace:_owed": "pace waits a session still owes",
    _B + "pace:_code_on": "code reads switched on",
    _B + "pace:_code_turns": "code turns taken",
    _B + "pace:_mission_turns": "mission turns taken",
    _B + "queue:_stall_logged": "stalls logged",
    _B + "recipes.live:_tasks": "live recipe tasks",
    _B + "recipes.page_run:_one_tab": "the one-tab lock",
    _B + "session_tools:_held": "tab leases held",
    _B + "session_tools:_opening": "tabs being opened",
    _B + "takeable:_last_hidden": "when a tab was last hidden",
    # the pool
    _P + "budget:_STARTED": "sessions started by kind",
    _P + "budget:_held": "budget held",
    _P + "core:_counts": "the pool's counts",
    _P + "core:_in_window": "sessions in the window",
    # the work queue
    _W + "availability:_limit_memory": "the model limit's memory",
    _W + "availability:_draining": "queues draining",
    _W + "bell:_begun": "bell passes begun",
    _W + "bell:_tasks": "bell tasks",
    _W + "clock:_rows": "clock rows",
    _W + "day_tally:_sums": "the day's pending sums, not yet flushed",
    _W + "day_tally:_maxes": "the day's pending maxes, not yet flushed",
    _W + "day_tally:_sets": "the day's pending sets, not yet flushed",
    _W + "day_tally:_first": "when the day's tally first counted",
    _W + "dispatcher:_quiet_until": "when a topic is quiet until",
    _W + "dispatcher:_passing": "the pass lock",
    _W + "engine_asks:_asks": "asks in flight",
    _W + "engine_asks:_apart": "asks run apart",
    _W + "engine_asks:_answering": "asks being answered",
    _W + "engine_asks:_learning": "asks learning",
    _W + "engine_calls:_starters": "calls started",
    _W + "heartbeat:_counts": "heartbeat counts",
    _W + "heartbeat:_state": "heartbeat state",
    _W + "old_bodies:_verified": "bodies verified",
    _W + "pre_night:_checked": "the nights whose check was made but whose fact could not be saved",
    _W + "old_bodies:_rejected": "bodies rejected",
    _W + "queue.consume:_waiters": "consumers waiting",
    _W + "queue.coverage:_began": "coverage begun",
    _W + "queue.coverage:misses": "coverage misses",
    _W + "queue.handlers:_told_ready": "topics told ready",
    _W + "queue.hook:_logged": "writes logged",
    _W + "queue.loop:_running": "loops running",
    _W + "resources:_c": "resource counters",
    _W + "resources:_max": "resource peaks",
    _W + "resources:_hosts": "resource hosts",
    _W + "resources:_places": "resource places",
    _W + "resources:_read_places": "the places of slow readers (debug mode only)",
    _W + "resources:_installed": "resource hooks installed",
    _W + "resources:_g": "resource gauges",
    _W + "resources:_gat": "resource gauge times",
    _W + "resources:_state": "resource state",
    _W + "resources:_last": "last resource reading",
    _W + "resources:_last_clock": "last resource reading's clock",
    _W + "resources:_last_flush": "last resource flush",
    _W + "session_kinds:_held": "sessions held",
    _W + "session_kinds:_fed": "sessions fed",
    _W + "session_kinds:_pool_asked": "pool asks",
    _W + "session_kinds:_nudged": "sessions nudged",
    _W + "session_kinds:_ask_began": "asks begun",
    # the missions and the sites
    "app.jobsearch.missions.boards_night:_tasks": "board night tasks",
    "app.jobsearch.missions.boards_night:_stops": "board night stops",
    "app.jobsearch.missions.catch_up:_looping": "the continuous look's tasks, one for each owner",
    "app.sites.added:_hosts": "added hosts (cleared by no_added_site_outlives_its_test)",
    "app.sites.wake_ops:_retrying": "wake retries",
}

# Module-level tables that are not state: filled at import and not changed by a night, or caches of pure answers.
CONSTANTS: dict[str, str] = {
    "app.jobsearch.fetch.engine_search:_pace": "a lock held for one wait of a second at most; no state",
    "app.sites.address_rules:_compiled": "cache of compiled patterns, a pure function of the pattern",
    "app.sites.feed_read:_compiled": "cache of compiled patterns, a pure function of the pattern",
    "app.sites.html_select:_CACHE": "cache of parsed selectors, a pure function of the selector",
    "app.jobsearch.browser.recipes.page_run:_look_rng": "draws each results page's look; no state beyond a draw",
    "app.jobsearch.work.windows:_gates": "debug mode's lateness tally of one window; memory only, no rule reads it",
    "app.jobsearch.work.windows:_flushers": "the measuring lines' writers, added once each; no rule reads them",
}


# ---- what an engine restart does to that state --------------------------------------------------------------------

import asyncio  # noqa: E402
import collections  # noqa: E402
import importlib  # noqa: E402
import random  # noqa: E402
import weakref  # noqa: E402
import zlib  # noqa: E402

_LOOP_BOUND = (asyncio.Lock, asyncio.Event, asyncio.Semaphore, asyncio.Queue)


def _split(key: str) -> tuple[str, str]:
    module, name = key.split(":")
    return module, name


def _kept_of(value):
    """A copy of one piece of module state, as it is now: what `restore` puts back."""
    if isinstance(value, random.Random):
        return "random", value.getstate()
    if isinstance(value, (weakref.WeakKeyDictionary, weakref.WeakValueDictionary, weakref.WeakSet, *_LOOP_BOUND)):
        return "empty", None
    if isinstance(value, (dict, set, list, collections.deque)):
        return "copy", value.copy()
    return "value", value


class Pristine:
    """RESTART's state as it was before any night ran in this process: taken once, when the harness is first imported
    (a collection, before any test has run), and put back by `restore` before a night and at an engine restart."""

    def __init__(self) -> None:
        self.kept: dict[str, tuple[str, object]] = {}
        for key in RESTART:
            module, name = _split(key)
            self.kept[key] = _kept_of(getattr(importlib.import_module(module), name))

    def restore(self) -> None:
        for key, (kind, kept) in self.kept.items():
            module, name = _split(key)
            owner = importlib.import_module(module)
            value = getattr(owner, name)
            if kind == "random":
                value.setstate(kept)
            elif kind == "copy":
                value.clear()
                if isinstance(value, (list, collections.deque)):
                    value.extend(kept)  # type: ignore[arg-type]
                else:
                    value.update(kept)  # type: ignore[arg-type]
            elif kind == "empty":
                if isinstance(value, _LOOP_BOUND):
                    value._loop = None  # type: ignore[union-attr]  # a lock a finished loop used is free for the next
                    if isinstance(value, asyncio.Lock):
                        value._locked, value._waiters = False, None
                else:
                    value.clear()
            else:
                setattr(owner, name, kept)

    def seed(self, seed: int) -> None:
        """Every generator in RESTART draws from the scenario's seed (and the module's own name, so they differ)."""
        for key, (kind, _kept) in self.kept.items():
            if kind == "random":
                module, name = _split(key)
                getattr(importlib.import_module(module), name).seed(seed ^ zlib.crc32(key.encode()))
