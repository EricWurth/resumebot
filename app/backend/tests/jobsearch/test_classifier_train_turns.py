"""`classifier.train` takes no writer turn for its reads and its learning where the caller holds nothing, and trains
once at a time for an owner. Made-up data only."""

import asyncio

from app import db
from app.jobsearch.fit import classifier
from tests.jobsearch.test_classifier_one_pass import _owner_with_history, builds  # noqa: F401  (a fixture)
from tests.jobsearch.test_regate import _a_writer_gets_the_turn
from tests.support import OWNER


async def test_train_reads_the_log_without_holding_the_writer_turn_of_a_free_session(js, monkeypatch):
    async with db.session_factory()() as session:
        await _owner_with_history(session)
        await session.commit()
    classifier.clear_cache()
    real, calls = classifier.examples, []

    async def examples(session, owner):
        """Another writer takes the turn now: it raises (`db.NestedWriter`) if the caller's session holds it."""
        await _a_writer_gets_the_turn()
        calls.append(owner)
        return await real(session, owner)

    monkeypatch.setattr(classifier, "examples", examples)
    async with db.session_factory()() as session:
        assert await classifier.train(session, OWNER) is not None
    assert calls == [OWNER]


async def test_two_trainings_at_once_for_an_owner_make_the_model_once(js, builds):  # noqa: F811
    async with db.session_factory()() as session:
        await _owner_with_history(session)
        await session.commit()
    classifier.clear_cache()
    async with db.session_factory()() as one, db.session_factory()() as two:
        first, second = await asyncio.gather(classifier.train(one, OWNER), classifier.train(two, OWNER))
    assert first is not None and second is first
    assert len(builds) == 1, "the second call waited and found the model the first made"
