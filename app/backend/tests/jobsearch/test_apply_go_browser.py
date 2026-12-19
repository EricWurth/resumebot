"""How Go opens a role's link: the run's first in a new window and every later one as a new tab of it, in the owner's
Chrome or Firefox, else the default browser (and says so)."""

import subprocess

from app.jobsearch.browser import go as apply_go

LINKS = ["https://a.example.test/1", "https://b.example.test/2", "https://c.example.test/3"]
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"


def test_the_command_is_one_new_window_with_the_batch_in_order_and_the_everyday_profile():
    cmd = apply_go.chrome_command(CHROME, LINKS)
    assert cmd == [CHROME, "--new-window", *LINKS]
    assert not any(a.startswith("--user-data-dir") for a in cmd)


async def test_with_chrome_it_launches_once_and_adds_no_note(monkeypatch):
    ran = []
    monkeypatch.setattr(apply_go, "find_chrome", lambda: CHROME)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd: ran.append(cmd))
    monkeypatch.setattr(apply_go.webbrowser, "open_new", lambda u: ran.append(("default", u)))
    assert await apply_go.open_links(LINKS) is None
    assert ran == [[CHROME, "--new-window", *LINKS]]


async def test_without_chrome_the_default_browser_gets_a_new_window_then_tabs_and_a_note(monkeypatch):
    calls = []
    monkeypatch.setattr(apply_go, "find_chrome", lambda: None)
    monkeypatch.setattr(apply_go.webbrowser, "open_new", lambda u: calls.append(("window", u)))
    monkeypatch.setattr(apply_go.webbrowser, "open_new_tab", lambda u: calls.append(("tab", u)))
    note = await apply_go.open_links(LINKS, pause=0)
    assert calls == [("window", LINKS[0]), ("tab", LINKS[1]), ("tab", LINKS[2])]
    assert note == apply_go.NO_CHROME


def test_chrome_is_found_in_the_applications_folder_on_macos(tmp_path, monkeypatch):
    monkeypatch.setattr(apply_go.sys, "platform", "darwin")
    monkeypatch.setattr(apply_go.Path, "home", lambda: tmp_path)
    own = tmp_path / "Applications" / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome"
    # The machine's folder as this system spells it, so the test runs on Windows too.
    machine = str(apply_go.Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    real_is_file = apply_go.Path.is_file
    monkeypatch.setattr(apply_go.Path, "is_file", lambda self: str(self) != machine and real_is_file(self))
    assert apply_go.find_chrome() is None
    own.parent.mkdir(parents=True)
    own.write_bytes(b"")
    assert apply_go.find_chrome() == str(own)
    monkeypatch.setattr(apply_go.Path, "is_file", lambda self: str(self) == machine or real_is_file(self))
    assert apply_go.find_chrome() == machine


async def test_an_empty_batch_opens_nothing(monkeypatch):
    def refuse():
        raise AssertionError("nothing should be looked for")

    monkeypatch.setattr(apply_go, "find_chrome", refuse)
    assert await apply_go.open_links([]) is None


FIREFOX = r"C:\Program Files\Mozilla Firefox\firefox.exe"


def test_the_firefox_command_gives_the_first_link_a_new_window_and_each_other_a_new_tab_in_order():
    assert apply_go.firefox_command(FIREFOX, LINKS) == [
        FIREFOX, "-new-window", LINKS[0], "-new-tab", LINKS[1], "-new-tab", LINKS[2]]


def test_a_link_that_is_not_the_runs_first_is_a_new_tab_of_the_window_already_open():
    """The owner, 2026-11-24: the first link of a Launch opens a window and every later one a tab of that same window;
    the browser's command line cannot name a window, so a later link is sent without asking for a new one."""
    assert apply_go.chrome_command(CHROME, LINKS[:1], new_window=False) == [CHROME, LINKS[0]]
    assert apply_go.firefox_command(FIREFOX, LINKS[:1], new_window=False) == [FIREFOX, "-new-tab", LINKS[0]]


async def test_the_default_browser_gets_a_tab_only_when_no_new_window_is_asked_for(monkeypatch):
    calls = []
    monkeypatch.setattr(apply_go, "find_chrome", lambda: None)
    monkeypatch.setattr(apply_go.webbrowser, "open_new", lambda u: calls.append(("window", u)))
    monkeypatch.setattr(apply_go.webbrowser, "open_new_tab", lambda u: calls.append(("tab", u)))
    await apply_go.open_links(LINKS[:1], pause=0, new_window=False)
    assert calls == [("tab", LINKS[0])]


async def test_with_firefox_chosen_it_launches_firefox_once_and_never_chrome(monkeypatch):
    ran = []
    monkeypatch.setattr(apply_go, "find_firefox", lambda: FIREFOX)
    monkeypatch.setattr(apply_go, "find_chrome", lambda: (_ for _ in ()).throw(AssertionError("chrome is not asked")))
    monkeypatch.setattr(subprocess, "Popen", lambda cmd: ran.append(cmd))
    assert await apply_go.open_links(LINKS, browser="firefox") is None
    assert ran == [apply_go.firefox_command(FIREFOX, LINKS)]


async def test_the_default_browser_for_launch_stays_chrome(monkeypatch):
    ran = []
    monkeypatch.setattr(apply_go, "find_chrome", lambda: CHROME)
    monkeypatch.setattr(apply_go, "find_firefox", lambda: (_ for _ in ()).throw(AssertionError("no firefox")))
    monkeypatch.setattr(subprocess, "Popen", lambda cmd: ran.append(cmd))
    assert await apply_go.open_links(LINKS) is None
    assert ran == [[CHROME, "--new-window", *LINKS]]
    from app.jobsearch.profile.schema import Settings
    assert Settings().launch_browser == "chrome"


async def test_without_firefox_the_default_browser_gets_the_pages_and_the_note_says_firefox(monkeypatch):
    calls = []
    monkeypatch.setattr(apply_go, "find_firefox", lambda: None)
    monkeypatch.setattr(apply_go.webbrowser, "open_new", lambda u: calls.append(("window", u)))
    monkeypatch.setattr(apply_go.webbrowser, "open_new_tab", lambda u: calls.append(("tab", u)))
    note = await apply_go.open_links(LINKS, pause=0, browser="firefox")
    assert calls == [("window", LINKS[0]), ("tab", LINKS[1]), ("tab", LINKS[2])]
    assert note == apply_go.NO_FIREFOX and "Firefox" in note


def test_firefox_is_found_in_the_applications_folder_on_macos(tmp_path, monkeypatch):
    monkeypatch.setattr(apply_go.sys, "platform", "darwin")
    monkeypatch.setattr(apply_go.Path, "home", lambda: tmp_path)
    own = tmp_path / "Applications" / "Firefox.app" / "Contents" / "MacOS" / "firefox"
    machine = str(apply_go.Path("/Applications/Firefox.app/Contents/MacOS/firefox"))
    real_is_file = apply_go.Path.is_file
    monkeypatch.setattr(apply_go.Path, "is_file", lambda self: str(self) != machine and real_is_file(self))
    assert apply_go.find_firefox() is None
    own.parent.mkdir(parents=True)
    own.write_bytes(b"")
    assert apply_go.find_firefox() == str(own)


def test_firefox_is_found_in_its_program_files_folder_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(apply_go.sys, "platform", "win32")
    for var in ("PROGRAMFILES(X86)", "LOCALAPPDATA"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path))
    exe = tmp_path / "Mozilla Firefox" / "firefox.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    assert apply_go.find_firefox() == str(exe)
