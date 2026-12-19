"""The seeds the night layer plays each scenario on (docs/qa.md, the night layer).

The owner's policy (2026-12-06, "all as recommended"): the check plays each scenario on one fixed seed, so its verdict
repeats; the nightly run adds one more seed, set in `RESUMEBOT_NIGHT_SEED` (it changes each night, and is printed in
the run's header so the night can be played again); and a seed that ever fails is added to `PINNED` and runs in every
check from then on."""

import os
from collections.abc import Mapping

FIXED = 1
#: Seeds that failed once. Add the failing seed here, with the date and the test's name in a comment: it runs always.
PINNED: tuple[int, ...] = (
    2,  # 2026-12-07, test_s11_a_pause_in_the_middle_of_a_read_...: its read was over before the pause's fixed instant
    # 2026-12-15 and 2026-12-16, test_s9_a_block_that_ends_mid_read_...: the block held 4 and 6 requests, not more than
    # ten (the scenario's premise was a count; it is a request in flight at the block's end now)
    20261215,
    20261216,
)
ENV = "RESUMEBOT_NIGHT_SEED"


def seeds(environ: Mapping[str, str] | None = None, pinned: tuple[int, ...] | None = None) -> list[int]:
    """The fixed seed, the pinned ones, then the environment's, each once. A seed that is no number raises."""
    env = os.environ if environ is None else environ
    wanted = [FIXED, *(PINNED if pinned is None else pinned)]
    extra = env.get(ENV, "").strip()
    if extra:
        wanted.append(int(extra))
    return list(dict.fromkeys(wanted))


#: Read once, when the tests are collected, so every worker plays the same seeds.
SEEDS = seeds()
