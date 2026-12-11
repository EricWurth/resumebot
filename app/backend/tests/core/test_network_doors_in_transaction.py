"""Every network door refuses to begin inside an open database transaction (CLAUDE.md, Architecture: "Network I/O inside
an open transaction raises in every test"; PRD 2.57.4). The fakes sit below the guard: nothing here reaches a network
or a browser."""
from __future__ import annotations

import httpx
import pytest
from sqlalchemy import text

from app import db
from app.jobsearch.browser import camoufox
from app.jobsearch.fetch import engine_search
from app.mailmine import imap


class _Login:
    host, port = "mail.example.test", 993


async def _door_search_engine():
    def answer(request):
        return httpx.Response(200, json={"results": []})

    await engine_search.search("https://search.example.test/", "q", transport=httpx.MockTransport(answer))


async def _door_imap():
    imap.Inbox(_Login())


async def _door_page_load():
    class Tab:
        async def goto(self, *args, **kwargs):
            raise OSError("no browser here")

    driver = object.__new__(camoufox.PageDriver)
    driver._seen, driver._went, driver._tags = {}, {}, {}
    await driver.navigate(Tab(), "https://jobs.example.test/")


@pytest.mark.parametrize("door", [_door_search_engine, _door_imap, _door_page_load],
                         ids=["search_engine", "imap_open", "page_load"])
async def test_every_network_door_refuses_to_begin_inside_an_open_transaction(js, door, monkeypatch):
    def no_server(*args, **kwargs):
        raise OSError("no mail server here")

    monkeypatch.setattr(imap, "_SecureIMAP", no_server)  # below the guard: no socket is ever opened
    async with db.session_factory()() as session:
        await session.execute(text("select 1"))
        with pytest.raises(db.IoInTransaction):
            await door()
        assert len(db.io_caught) == 1, "noted, so a test fails on one the code caught"
        db.io_caught.clear()  # made on purpose
