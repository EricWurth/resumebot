"""Reading a posting's own page the way a reader does (the owner, 2026-11-20: the natural pace is every site's default):
after the page has loaded, it is scrolled down in small steps (`fetch/natural.dwell_steps`), each pause a few seconds,
stopping at the bottom. The mouse wheel in small notches through DevTools (`Input.dispatchMouseEvent`, type
`mouseWheel`) and nothing else: no click, no key, no focus change. A scroll that fails is logged and the page is read
all the same; it is never a refusal. The time is inside the natural gap (the next gap is measured from the page's load,
`items.page_turn`)."""

import asyncio
import json
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Any

from app.jobsearch.fetch import natural

log = logging.getLogger(__name__)

#: The window's size and whether the page is at its bottom.
_LOOK = ("JSON.stringify({w: window.innerWidth, h: window.innerHeight, "
         "bottom: window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2})")
#: The seconds between two wheel notches of one step.
NOTCH_PAUSE = (0.02, 0.09)


async def _look(tools: Any, sid: str) -> dict:
    got = await tools.call("Runtime.evaluate", {"expression": _LOOK, "returnByValue": True}, sid)
    value = (got.get("result") or {}).get("value")
    return json.loads(value) if isinstance(value, str) else {}


async def scroll(tools: Any, sid: str, rng: random.Random | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 profile: natural.Profile | None = None) -> int:
    """Scroll the page of tab `sid` down for a while; returns how many steps were made. `profile`: the natural pace of
    the runbook that owns the page's host (none: the default)."""
    rng = rng or random.Random()
    made = 0
    try:
        steps = natural.dwell_steps(rng, profile)
        for number, (fraction, pause) in enumerate(steps):
            seen = await _look(tools, sid)
            if not seen or seen.get("bottom"):
                break
            for notch in natural.wheel_deltas(fraction * float(seen.get("h") or 0), rng):
                await tools.call("Input.dispatchMouseEvent", {
                    "type": "mouseWheel", "x": float(seen.get("w") or 0) / 2, "y": float(seen.get("h") or 0) / 2,
                    "deltaX": 0, "deltaY": notch}, sid)
                await sleep(rng.uniform(*NOTCH_PAUSE))
            made += 1
            if number < len(steps) - 1:
                await sleep(pause)
    except Exception as exc:  # the page is read all the same (a call that hung shows again at the next page call)
        log.info("a posting's page could not be scrolled (%s): it is read as it is", exc)
    return made
