"""The texts' lines say, for every text left unfilled, its job system and one word for why (3.0.0: `texts.first` and
`texts.end` carry `why=<system>:<reason>`), and the step after the boards says how many texts it began (`begun`), 0
when its deadline was already past as it started. Fakes only; no network; made-up systems."""

import logging
import uuid
from collections import Counter
from types import SimpleNamespace

import httpx

from app.jobsearch import adapters
from app.jobsearch.adapters import AdapterError
from app.jobsearch.postings import board_log
from app.jobsearch.postings import index as postings

LOGGER = "app.night"


def _posting(system: str) -> SimpleNamespace:
    return SimpleNamespace(id=uuid.uuid4(), ats=system, employer_id=1, ext_id="x", url="https://x.example.test/1",
                           title="t", location=None)


class _Gone:
    """A made-up job system whose page answers with the status given in the posting's ext_id."""

    page_only = False

    async def detail(self, fetch, board, posting):
        if posting["ext_id"] == "timeout":
            raise httpx.ReadTimeout("scripted")
        raise AdapterError("scripted", int(posting["ext_id"]))


async def _read(monkeypatch, ext_ids: list[str]) -> postings.DetailsTold:
    monkeypatch.setitem(adapters.ADAPTERS, "made-up", _Gone())
    todo = [SimpleNamespace(**{**_posting("made-up").__dict__, "ext_id": e}) for e in ext_ids]
    employer = SimpleNamespace(board={}, id=1)
    plan = postings.DetailPlan(todo, {1: employer}, {})
    pages = await postings.read_details(SimpleNamespace(deadline=None, closed=False), plan)
    return postings.told_of(plan, pages, SimpleNamespace(deadline=None))


async def test_an_unfilled_text_says_its_system_and_one_word_for_why(monkeypatch):
    told = await _read(monkeypatch, ["404", "429", "timeout", "500"])
    assert told.why == Counter({"made-up:gone": 1, "made-up:refused": 1, "made-up:timeout": 1,
                                "made-up:down": 1})


def test_the_texts_lines_carry_why_and_the_step_after_the_boards_says_what_it_began(caplog):
    why = Counter({"made-up:refused": 2, "made-up:gone": 1})
    with caplog.at_level(logging.INFO, logger=LOGGER):
        board_log.texts_first(owed=3, filled=0, by_reader=Counter(), unfilled=Counter(no_text=3), left=0,
                              ended_by="complete", why=why)
        board_log.texts_end(owed=209, filled=0, by_reader=Counter(), unfilled=Counter(timeup=209), left=209,
                            ended_by="deadline", why=Counter({"made-up:timeout": 209}), begun=0)
    first = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("texts.first"))
    end = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("texts.end"))
    assert "why=made-up:refused:2,made-up:gone:1" in first
    assert "begun=0" in end and "why=made-up:timeout:209" in end
