"""The page browser (Camoufox) is the one browser of a code read (the owner, 2026-11-24: "Remove anything about chrome.
we aren't using it."): every host opens in a tab of it, no choice of another is kept for a host, and no setting names
the app's Chrome or its bridge. Made-up hosts; no browser, no network."""

from app.jobsearch.browser.recipes import page_run
from app.settings import JobSearchSettings
from app.sites import registry

HOST = "careers.plainhost.test"
LINK = f"https://{HOST}/jobs/1"
ELSEWHERE = "https://jobs.elsewhere.test/roles/2"


async def test_every_hosts_recipe_tab_is_a_tab_of_the_page_browser(monkeypatch):
    opened: list[str] = []

    class Tab:
        async def __aenter__(self):
            return "page-browser-tab"

        async def __aexit__(self, *exc):
            return None

    monkeypatch.setattr(page_run, "_camoufox_tab", lambda host="": (opened.append(host), Tab())[1])
    for link in (LINK, ELSEWHERE):
        async with page_run.tab(url=link) as t:
            assert t == "page-browser-tab"
    assert opened == [HOST, "jobs.elsewhere.test"], "each host's tab is the page browser's, whichever the host"


def test_the_registry_keeps_no_choice_of_browser_for_a_host():
    for name in ("set_chosen_hosts", "chosen_hosts", "set_chrome_hosts", "chrome_hosts", "set_code_default",
                 "default_browser", "camoufox_reads", "chrome_refuses", "chrome_refused_hosts", "session_refuses"):
        assert not hasattr(registry, name), name


def test_no_setting_names_the_apps_chrome_or_its_bridge():
    settings = JobSearchSettings()
    for name in ("code_reads_browser", "bridge_key_file", "bridge_key", "bridge_port", "browser_port",
                 "page_tools_for"):
        assert not hasattr(settings, name), name
