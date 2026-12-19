"""The employer pairs' index and pair loops are pure work over thousands of rows; each gives the event loop back
(`postings.coop.Cooperate`) instead of holding it for seconds. Same results as before. Synthetic data only."""

import pytest

from app import db
from app.jobsearch.employers import pairs as employer_pairs
from tests.employer_builders import make_employer
from tests.support import OWNER


class Counting:
    """A `Cooperate` that counts how often a loop asked it to give the loop back."""
    calls = 0

    def __init__(self, *_a, **_k) -> None:
        pass

    async def __call__(self) -> None:
        type(self).calls += 1


@pytest.fixture
def counting():
    Counting.calls = 0
    return Counting


async def test_the_pairs_give_the_loop_back_in_the_index_and_for_each_record_and_find_the_same_pairs(js, monkeypatch,
                                                                                                    counting):
    async with db.session_factory()() as session:
        await make_employer(session, "Initech", website="https://www.example-corp.test")
        await make_employer(session, "Initrode", website="https://example-corp.test/about")
        for n in range(20):
            await make_employer(session, f"Zeta{n}x Holdings")
        before = [(c.keep.name, c.away.name) for c in await employer_pairs.candidates(session, OWNER)]
        monkeypatch.setattr(employer_pairs, "Cooperate", counting)
        after = [(c.keep.name, c.away.name) for c in await employer_pairs.candidates(session, OWNER)]
    assert after == before and len(after) == 1
    assert counting.calls >= 22 + 22, "once for each record in the index build and for each record in the pair loop"
