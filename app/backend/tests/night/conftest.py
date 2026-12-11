"""The night folder's conftest: which of the root conftest's autouse fixtures the night harness takes over
(OVERRIDE) and which stay as they are (KEEP). `test_guards.py` reads `tests/conftest.py` by AST and fails by name when
a fixture is in neither set or an OVERRIDE name has vanished, so a later autouse fixture is classified on purpose.

OVERRIDE: the eight fixtures that put a test double in the app (the hours that always say "ticked", the pace of 8
seconds, the offline fetcher, the reads that never start, ...). Each is overridden here by an empty body that does not
ask for the root fixture: a night runs on the app's own values, and `_world.py` puts in the few doubles it wants itself
and takes them out again. Real pace is kept: no override sets a pace to zero. `_restart.RESTART` names the same modules
the root `_fresh_host_pace` resets (the pacer clock too).

KEEP: the guards that hold in a night too (the user's environment, the added sites, the gc threshold, no network
inside a transaction, no write without a to-do, no write inside a reader, one writer, the owner's zone), the resets
whose root fixture runs unchanged in a night (each marked so below), and the schema and database fixtures."""

import pytest

OVERRIDE = frozenset({
    "always_off_hours_and_counts_fresh",
    "browser_work_starts_fresh",
    "off_peak_clock",
    "no_background_reads",
    "no_background_board_sweeps",
    "light_checks_off",
    "reads_no_web",
    "the_page_browser_waits_no_gap_unless_a_test_says_otherwise",
})

KEEP = frozenset({
    "no_test_writes_the_users_environment",
    "no_added_site_outlives_its_test",
    "the_gc_threshold_is_put_back",
    "no_network_inside_a_transaction",
    "writes_without_a_to_do_are_refused",
    "no_write_inside_a_reader",
    "no_second_writer_inside_a_writer",
    "_no_console_signals",
    "_no_ready_notes_between_tests",
    "the_owners_zone_is_utc_and_the_unique_mark_starts_over",
    "probes_find_open_sites",  # the root fixture runs unchanged in a night
    "no_stops_carry_over",  # the root fixture runs unchanged in a night
    "tests_call_as_host_test",  # the root fixture runs unchanged in a night
    "robots_answers_are_not_kept_between_tests",  # the root fixture runs unchanged in a night
    "no_first_read_leaves_its_test",  # the root fixture runs unchanged in a night
    "deck_employer_research_off",  # the root fixture runs unchanged in a night
    "haiku_reads_off",  # the root fixture runs unchanged in a night
    "go_reaches_no_mail_and_no_browser",  # the root fixture runs unchanged in a night
    "go_starts_fresh_and_leaves_nothing_running",  # the root fixture runs unchanged in a night
    "page_browsers_leave_nothing_running",  # the root fixture runs unchanged in a night
    "asks_run_apart_end_with_their_test",  # the root fixture runs unchanged in a night
    "launch_takes_its_turn_where_it_is_asked",  # the root fixture runs unchanged in a night
    "_fresh_host_pace",  # the root fixture runs unchanged in a night
    "the_nights_downloads_start_at_nothing",  # the root fixture runs unchanged in a night
})


@pytest.fixture(scope="session")
def _night_template(schema_template):
    """The file each night copies is the worker's `schema_template` (`tests/support.py`): one stamped, checkpointed file
    for the worker, not a second build of it. Not autouse (the autouse names here are the overrides, and
    `test_guards.py` pins them): the first override below asks for it, so every test of the night folder has it."""
    from tests.night import _world

    _world.template_path = schema_template


@pytest.fixture(autouse=True)
def always_off_hours_and_counts_fresh(_night_template):
    """Overrides the root fixture of the same name and does not ask for it: the night harness owns this state
    (`_world.py` puts each of its own doubles in, and takes them out again). It asks for `_night_template`, so the
    schema file each night copies is set before any test of the folder runs."""


@pytest.fixture(autouse=True)
def browser_work_starts_fresh():
    """Overrides the root fixture of the same name and does not ask for it: the night harness owns this state
    (`_world.py` puts each of its own doubles in, and takes them out again)."""


@pytest.fixture(autouse=True)
def off_peak_clock():
    """Overrides the root fixture of the same name and does not ask for it: the night harness owns this state
    (`_world.py` puts each of its own doubles in, and takes them out again)."""


@pytest.fixture(autouse=True)
def no_background_reads():
    """Overrides the root fixture of the same name and does not ask for it: the night harness owns this state
    (`_world.py` puts each of its own doubles in, and takes them out again)."""


@pytest.fixture(autouse=True)
def no_background_board_sweeps():
    """Overrides the root fixture of the same name and does not ask for it: the night harness owns this state
    (`_world.py` puts each of its own doubles in, and takes them out again)."""


@pytest.fixture(autouse=True)
def light_checks_off():
    """Overrides the root fixture of the same name and does not ask for it: the night harness owns this state
    (`_world.py` puts each of its own doubles in, and takes them out again)."""


@pytest.fixture(autouse=True)
def reads_no_web():
    """Overrides the root fixture of the same name and does not ask for it: the night harness owns this state
    (`_world.py` puts each of its own doubles in, and takes them out again)."""


@pytest.fixture(autouse=True)
def the_page_browser_waits_no_gap_unless_a_test_says_otherwise():
    """Overrides the root fixture of the same name and does not ask for it: the night harness owns this state
    (`_world.py` puts each of its own doubles in, and takes them out again)."""


#: The scenarios that take longest (measured, 13 to 22 seconds each, the rest well under 10), run first, so the
#: workers' queues do not end on a twenty-second tail. Order only: no test changes, none is added or left out.
LONGEST_FIRST = (
    "test_s2_", "test_s1_the_same_seed", "test_s6_engine_restarts", "test_s7_the_line_goes_out", "test_s8_the_backup",
)


def pytest_collection_modifyitems(items):
    """Puts the night's longest scenarios first (a stable sort; every other test keeps its place)."""
    def rank(item) -> int:
        if "tests/night/" not in item.nodeid.replace("\\", "/"):
            return len(LONGEST_FIRST)
        return next((i for i, prefix in enumerate(LONGEST_FIRST) if item.originalname.startswith(prefix)),
                    len(LONGEST_FIRST))

    items.sort(key=rank)
