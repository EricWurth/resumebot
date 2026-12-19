"""The page browser's shared rules: a check that cleared is no refusal (`Navigated.settled_status`), the one table
of what each translator of the browser's calls answers, and what "the same site" means (`polite.platform_of`). No
browser."""

import ast
import asyncio
from pathlib import Path

import pytest

from app.jobsearch import browser as browser_package
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser.recipes import record, tab_backend
from app.jobsearch.browser.recipes import record_camoufox as rc

APP = Path(browser_package.__file__).resolve().parents[2]


@pytest.mark.parametrize("check, status, settled", [
    (cf.CLEARED, 401, 0), (cf.CLEARED, 403, 0), (cf.CLEARED, 429, 0),
    (cf.CLEARED, 200, 200), (cf.CLEARED, 404, 404), (cf.CLEARED, 500, 500), (cf.CLEARED, 0, 0),
    (cf.STAYS, 403, 403), (cf.STAYS, 429, 429), (cf.STAYS, 200, 200),
    (None, 401, 401), (None, 403, 403), (None, 429, 429), (None, 200, 200), (None, 0, 0),
])
def test_a_check_that_cleared_settles_a_refusing_status_to_none(check, status, settled):
    assert cf.Navigated(status=status, url="https://x.example.test/", check=check).settled_status == settled


def test_the_drops_of_a_cleared_wall_are_the_refusals_and_the_202():
    assert cf.REFUSING == (401, 403, 429)
    assert set(cf.CLEARED_DROPS) == {401, 403, 429, 202}
    assert tab_backend.CLEARED_DROPS is cf.CLEARED_DROPS and rc.CLEARED_DROPS is cf.CLEARED_DROPS


#: How each translator of `tools.call` answers each method the app's code sends, as written today. `handled`: does what
#: the method says; `named no-op`: answers `{}` on purpose; `empty`: not recognised, answers `{}`; `fails`: raises.
CAMOUFOX_TOOLS = {"Target.createTarget": "handled", "Target.attachToTarget": "handled", "Target.closeTarget": "handled",
                  "Page.navigate": "handled", "Runtime.evaluate": "handled", "Network.getResponseBody": "handled",
                  "Network.getRequestPostData": "handled", "Network.enable": "named no-op",
                  "Input.dispatchMouseEvent": "empty"}
PAGE_TOOLS = {"Runtime.evaluate": "handled", "Input.dispatchMouseEvent": "handled (the wheel)",
              "Target.createTarget": "empty", "Target.attachToTarget": "empty", "Target.closeTarget": "empty",
              "Page.navigate": "empty", "Network.getResponseBody": "empty", "Network.getRequestPostData": "empty",
              "Network.enable": "empty"}


def _methods_sent() -> set[str]:
    found: set[str] = set()
    for path in (APP / "jobsearch").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "call"
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
                    and "." in node.args[0].value and node.args[0].value.split(".")[0].isalpha()
                    and node.args[0].value[0].isupper()):
                found.add(node.args[0].value)
    return found


def test_every_method_the_app_sends_is_in_both_translators_tables():
    sent = _methods_sent()
    assert sent, "no method found: the scan is wrong"
    assert sent <= set(CAMOUFOX_TOOLS), f"no table says how CamoufoxTools answers: {sent - set(CAMOUFOX_TOOLS)}"
    assert sent <= set(PAGE_TOOLS), f"no table says how PageTools answers: {sent - set(PAGE_TOOLS)}"


class _Mouse:
    def __init__(self) -> None:
        self.wheeled: list[tuple[float, float]] = []

    async def wheel(self, x: float, y: float) -> None:
        self.wheeled.append((x, y))


class _Page:
    def __init__(self) -> None:
        self.mouse = _Mouse()

    async def evaluate(self, expression: str) -> int:
        return 7


def test_the_tables_say_what_the_translators_answer_today():
    page = _Page()
    tools = tab_backend.PageTools(page)
    wheel = {"type": "mouseWheel", "deltaX": 0, "deltaY": 5}
    assert asyncio.run(tools.call("Runtime.evaluate", {"expression": "1"}, "")) == {"result": {"value": 7}}
    assert asyncio.run(tools.call("Input.dispatchMouseEvent", wheel, "")) == {}
    assert page.mouse.wheeled == [(0.0, 5.0)]
    for method, how in PAGE_TOOLS.items():
        if how == "empty":
            assert asyncio.run(tools.call(method, {}, "")) == {}, method
    camoufox_tools = rc.CamoufoxTools(driver=object(), host="x.example.test")
    for method, how in CAMOUFOX_TOOLS.items():
        if how in ("named no-op", "empty"):
            assert asyncio.run(camoufox_tools.call(method, {"type": "mouseMoved"}, "")) == {}, method


def test_two_made_up_hosts_under_a_country_second_level_domain_are_not_one_site():
    assert not cf._same_site("one.co.uk", "two.co.uk")
    assert not record._same_site("https://one.co.uk/a", "https://two.co.uk/b")
    assert cf._same_site("careers.example.test", "api.example.test")
    assert record._same_site("https://careers.example.test/a", "https://api.example.test/b")
