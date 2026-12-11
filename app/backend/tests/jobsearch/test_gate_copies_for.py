"""The reads of the copies for several roles at once (`cleansed.gate_copies_for`, `gate_copy_ids_for`) answer only the
roles asked, once each, in a fixed number of statements (docs/PRD.md 54.4, `gate_copy`); that they choose as the rule
does is asserted in test_gate_copy, over the same world. Everything is made up."""

import uuid

from app import db
from app.jobsearch.postings import cleansed
from tests.jobsearch.test_gate_copy import a_world_of_every_shape
from tests.support import OWNER


async def test_only_the_roles_asked_are_answered_and_asking_for_none_reads_nothing(js):
    async with db.session_factory()() as session:
        roles, _ = await a_world_of_every_shape(session)
        await session.commit()
    async with db.session_factory()() as session:
        some = [roles["own"].id, roles["lone"].id, uuid.uuid4()]
        assert set(await cleansed.gate_copy_ids_for(session, OWNER, some)) == {roles["own"].id, roles["lone"].id}
        assert await cleansed.gate_copy_ids_for(session, OWNER, []) == {}
        assert await cleansed.gate_copies_for(session, OWNER, []) == {}
        assert await cleansed.gate_copy_ids_for(session, "another", [roles["own"].id]) == {}, "the owner's own only"


async def test_a_role_asked_twice_is_answered_once_and_the_reads_do_not_grow_with_the_roles(js):
    from sqlalchemy import event

    async with db.session_factory()() as session:
        roles, _ = await a_world_of_every_shape(session)
        await session.commit()
    ids = [role.id for role in roles.values()]
    sent: list[str] = []

    def noted(_conn, _cursor, statement, _parameters, _context, _many) -> None:
        if not statement.lstrip().upper().startswith("BEGIN"):  # a writer's session opens with BEGIN IMMEDIATE
            sent.append(statement)

    engine = db.engine().sync_engine
    event.listen(engine, "before_cursor_execute", noted)
    try:
        async with db.session_factory()() as session:
            assert len(await cleansed.gate_copies_for(session, OWNER, [*ids, *ids])) == len(roles) - 1
    finally:
        event.remove(engine, "before_cursor_execute", noted)
    assert len(sent) == 2, "the postings and their copies in one statement, the copies themselves in another"
