"""The page-unloadable classifier's edges (the owner, 2026-12-08, "count it like a site that's down"): only the error's
own first line is read, a dead domain stays a counted fault, and a document's own definite answer is the site's."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import night_log
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import pace as bp

HOST = "jobs.example.test"


@pytest.mark.parametrize("url", [
    "https://proxy.example.test/jobs/1",
    "https://example.test/crash-test-engineer",
])
def test_a_timeout_on_an_address_with_proxy_or_crash_in_it_is_still_unloadable(url):
    detail = f'Page.goto: Timeout 60000ms exceeded.\nCall log:\n  - navigating to "{url}", waiting until "load"'
    assert bp.unloadable_text(detail) is True


@pytest.mark.parametrize("detail", [
    "Page.goto: net::ERR_PROXY_CONNECTION_FAILED at https://x.test/",
    "Page.goto: NS_ERROR_PROXY_CONNECTION_REFUSED",
])
def test_the_tunnels_own_error_codes_are_still_not_unloadable(detail):
    assert bp.unloadable_text(detail) is False


@pytest.mark.parametrize("detail", [
    "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://x.test/",
    "Page.goto: NS_ERROR_UNKNOWN_HOST",
])
def test_a_dead_domain_stays_a_counted_page_fault(detail):
    assert bp.unloadable_text(detail) is False


@pytest.mark.parametrize("status", [404, 410, 401, 451])
async def test_a_document_that_answered_gone_and_then_timed_out_is_the_sites_answer(status):
    driver = object.__new__(cf.PageDriver)
    driver._seen, driver._went, driver._tags = {}, {}, night_log.Bounded(256)

    class Tab:
        url = "about:blank"

        async def goto(self, *_a, **_k):
            driver._seen[self].append(SimpleNamespace(status=status, request=SimpleNamespace(resource_type="document")))
            raise RuntimeError("Page.goto: Timeout 60000ms exceeded")

    with pytest.raises(cf.PageWouldNotLoad) as raised:
        await driver.navigate(Tab(), f"https://{HOST}/x")
    assert not isinstance(raised.value, browser_code.PageUnloadable)
