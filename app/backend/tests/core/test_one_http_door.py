"""R-NET-01: every read of the network goes out through one door, the fetcher (`fetch/polite.py`), or one of the two
browser launchers. A source scan, no network: any other way of opening a connection, an HTTP client, a raw socket or a
browser, is counted and must be one of the few named below. The list only shrinks: a new line that opens a connection
goes through the fetcher, and a removed one is taken off the list (the scan fails on a stale entry too)."""

import ast
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]

#: The doors themselves: the polite fetcher and the two browser launchers (the page browser, the board's own browser).
DOORS = {"app/jobsearch/fetch/polite.py", "app/jobsearch/browser/camoufox.py"}
OWN_BROWSER_LAUNCHER = "camoufox_driver.py"  # the board's own browser, in the restricted folder (never shipped)

#: (file, what it opens) -> how many places, for the sites that are allowed today. Each is a read that is not a job
#: search's (the exit check, the owner's own engine, the loopback clients, the tunnel meter, setup). Shrink only.
ALLOWED: dict[tuple[str, str], int] = {
    ("app/egress.py", "httpx.AsyncClient"): 1,  # the exit-country check, through the tunnel's own proxy
    ("app/egress.py", "socket.create_connection"): 1,  # the tunnel's local port answering
    ("app/jobsearch/fetch/engine_search.py", "httpx.AsyncClient"): 1,  # the owner's own search engine
    ("app/jobsearch/fetch/tunnel_meter.py", "httpx.AsyncClient"): 3,  # the tunnel's own local meter
    ("app/jobsearch/work/pre_night.py", "asyncio.open_connection"): 1,  # a loopback check
    ("app/jobsearch/work/pre_night.py", "httpx.AsyncClient"): 1,  # a loopback check
    ("app/jobsearch/work/wake.py", "httpx.AsyncClient"): 2,  # the app's own engine, on loopback
    ("app/setup_cli.py", "httpx.Client"): 4,  # setup: fetches what the install needs
}

CLIENT_CALLS = {"AsyncClient", "Client", "get", "post", "request", "stream", "put", "delete", "head", "patch",
                "options"}
ATTRIBUTES = {("urllib", "request"), ("asyncio", "open_connection"), ("socket", "create_connection"),
              ("requests", "get"), ("requests", "post"), ("requests", "request"), ("requests", "Session")}
MODULES = {"aiohttp", "requests", "http.client", "urllib.request"}
BARE = {"AsyncClient", "Client", "AsyncCamoufox", "open_connection", "create_connection", "urlopen"}


def _opens(path: Path) -> Counter[str]:
    found: Counter[str] = Counter()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Attribute):
            if node.attr == "AsyncCamoufox":
                found["AsyncCamoufox"] += 1
            elif isinstance(node.value, ast.Name):
                if (node.value.id == "httpx" and node.attr in CLIENT_CALLS) or (node.value.id, node.attr) in ATTRIBUTES:
                    found[f"{node.value.id}.{node.attr}"] += 1
        elif isinstance(node, ast.Name) and node.id in BARE:
            found[node.id] += 1
        elif isinstance(node, ast.Import):
            found.update(f"import {a.name}" for a in node.names if a.name in MODULES or a.name.split(".")[0] in MODULES)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module in MODULES or node.module.split(".")[0] in MODULES:
                found[f"import {node.module}"] += 1
            if node.module == "httpx":
                found.update(f"httpx.{a.name}" for a in node.names if a.name in CLIENT_CALLS)
    return found


def _scan() -> dict[tuple[str, str], int]:
    roots = [BACKEND / "app"]
    if (BACKEND / "restricted_runbooks" / "code").exists():  # it never ships
        roots.append(BACKEND / "restricted_runbooks" / "code")
    seen: dict[tuple[str, str], int] = {}
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(BACKEND).as_posix()
            if rel in DOORS or path.name == OWN_BROWSER_LAUNCHER:
                continue
            for what, count in _opens(path).items():
                seen[(rel, what)] = count
    return seen


def test_the_scan_sees_a_client_a_socket_and_a_browser_in_made_up_source(tmp_path):
    source = tmp_path / "x.py"
    source.write_text("import httpx, asyncio, socket\nfrom httpx import get\nimport requests\n"
                      "async def f():\n    httpx.AsyncClient()\n    await asyncio.open_connection('h', 1)\n"
                      "    socket.create_connection(('h', 1))\n    AsyncCamoufox()\n    requests.get('u')\n",
                      encoding="utf-8")
    found = _opens(source)
    assert found["httpx.AsyncClient"] == 1 and found["asyncio.open_connection"] == 1
    assert found["socket.create_connection"] == 1 and found["AsyncCamoufox"] == 1
    assert found["requests.get"] == 1 and found["import requests"] == 1 and found["httpx.get"] == 1


def test_no_code_opens_a_connection_or_a_browser_outside_the_fetcher_and_the_two_launchers_but_the_named_ones():
    seen = _scan()
    new = {k: v for k, v in seen.items() if v > ALLOWED.get(k, 0)}
    assert not new, f"a connection or browser opened outside the one door (R-NET-01): {new}"
    stale = {k: v for k, v in ALLOWED.items() if seen.get(k, 0) < v}
    assert not stale, f"gone or fewer than the list says: take it off or shrink it: {stale}"
