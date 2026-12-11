"""The supervisor tells every program a VPN is wanted when the owner set a WireGuard config or a country, whichever of
the two it is (CLAUDE.md, job searching goes through the VPN; PRD 28.18). Fakes for the children; no process, no
network. Run: py -3 -m unittest discover -s app/scripts -p test_stack_egress_wanted.py"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "local"))

import stack


class FakeChild:
    made: dict = {}

    def __init__(self, name, command, cwd, env, log, pids):
        self.name, self.env, self.pids = name, env, pids
        self.proc = None
        self.started, self.delay, self.up = 0.0, 5.0, False
        FakeChild.made[name] = self

    def start(self):
        self.up = True
        self.proc = type("Proc", (), {"pid": 1, "returncode": 0})()
        if self.name == "lanes":
            (self.pids / "stop").write_text("stop", encoding="utf-8")

    def alive(self):
        return self.up

    def ask(self):
        pass

    def finish(self, grace):
        self.up = False
        return True


class WantedReachesEveryProgram(unittest.TestCase):
    def supervised(self, settings: tuple[str, str]) -> dict:
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            (data / ".env").write_text("", encoding="utf-8")
            config = stack.Config(data, {"JOBSEARCH_DATABASE_URL": f"sqlite+aiosqlite:///{(data / 'a.db').as_posix()}"})
            FakeChild.made = {}
            with (mock.patch.object(stack, "Child", FakeChild),
                  mock.patch.object(stack, "egress_settings", lambda cfg: settings),
                  mock.patch.object(stack, "tunnel_child", lambda cfg: None),
                  mock.patch.object(stack, "health", lambda url: {"status": "ok"}),
                  mock.patch.object(stack, "say", lambda text: None),
                  mock.patch.object(stack.signal, "signal", lambda *args: None),
                  mock.patch.object(stack.shutil, "which", lambda name: "node"),
                  mock.patch.object(stack.time, "sleep", lambda seconds: None)):
                self.assertEqual(stack.supervise(config, False), 0)
        return {name: child.env for name, child in FakeChild.made.items()}

    def check(self, settings: tuple[str, str], wanted: bool) -> None:
        envs = self.supervised(settings)
        for name in ("engine", "page", "lanes"):
            with self.subTest(settings=settings, program=name):
                self.assertEqual(envs[name].get(stack.EGRESS_WANTED_VARIABLE), "1" if wanted else None)

    def test_a_config_alone_reaches_the_engine_the_page_and_the_lanes(self):
        self.check(("C:/vpn/wg.conf", ""), True)

    def test_a_country_alone_reaches_the_engine_the_page_and_the_lanes(self):
        self.check(("", "XX"), True)

    def test_neither_sets_no_flag(self):
        self.check(("", ""), False)


if __name__ == "__main__":
    unittest.main()
