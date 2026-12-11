"""The fake Claude lanes of a night: no session is started and no model is called. A lane is a coroutine that takes
work from the app's own hand-out (`take`, a call of the real `work/session_kinds.hand_out` or of a door function that
the scenario gives it) and answers through the app's own door (`answer`, the real call), on a script: it answers
promptly, late (after its lease ran out), never, crashes before answering, or answers twice. Every hand-over and every
lease is written to the one ledger, with a stable label (the lane's name, the item's ordinal), never a database id."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ._ledger import Handover, Lease, Ledger

SCRIPTS = ("prompt", "late", "never", "crash", "twice")
#: Seconds a lane takes to answer: promptly, and late (past an hour's lease).
PROMPT_AFTER, LATE_AFTER = 30.0, 4000.0


@dataclass(frozen=True)
class Lane:
    """A lane's name, which the ledger labels it by, and what it does with the work it is handed."""

    name: str
    script: str = "prompt"

    def __post_init__(self) -> None:
        if self.script not in SCRIPTS:
            raise ValueError(f"a lane's script is one of {SCRIPTS}, not {self.script!r}")


class FakeLanes:
    def __init__(self, ledger: Ledger, clock) -> None:
        self.ledger, self.clock = ledger, clock

    async def work(self, lane: Lane, take: Callable[[], Awaitable[list[str]]],
                   answer: Callable[[str], Awaitable[object]]) -> list[str]:
        """One round of `lane`: take what the app hands out, hold it, answer by the script. Returns the items it was
        handed. A crash ends the round with the error, the lease still open in the ledger."""
        items = await take()
        for number, item in enumerate(items, 1):
            label = f"{lane.name}#{number}"
            self.ledger.handovers.append(Handover(self.clock.t, item))
            lease = len(self.ledger.leases)
            self.ledger.leases.append(Lease(label, self.clock.t, None))
            if lane.script == "never":
                continue
            if lane.script == "crash":
                raise RuntimeError(f"{lane.name} crashed holding {item}")
            await asyncio.sleep(LATE_AFTER if lane.script == "late" else PROMPT_AFTER)
            await answer(item)
            if lane.script == "twice":
                await answer(item)
            old = self.ledger.leases[lease]
            self.ledger.leases[lease] = Lease(old.actor_id, old.start, self.clock.t)
        return items
