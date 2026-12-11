"""The one door for a role's text under two layers (docs/PRD.md 58): a role holds its own `description`, or points at
a posting (`text_posting_id`) whose current cleansed copy is the text. `cleansed.text_of` / `whole` / the SQL
predicates and `text.has_text` / `role_texts` / `role_has_text_sql` / `role_thin_sql` say the same thing in Python and
in SQL, for every shape of copy. Nothing changes behaviour yet: no reader uses the door. Everything here is made up."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.models import CleansedPosting, JobPosting, Opportunity, RawPosting
from app.jobsearch.postings import cleansed, raw_copies, text
from app.timeutil import owner_today
from tests.support import FEW_ARGUMENTS, OWNER, STATEMENT_ARGUMENT_LIMIT, bound_arguments

OTHER = "someone-else"
#: Every shape of the pointed copy: a whole one, one under `MIN_TEXT`, a long one marked partial, an empty one, and the
#: characters either side of the minimum (ascii and four-byte).
SHAPES = {
    "whole": ("w" * 400, False), "thin": ("t" * 100, False), "partial": ("p" * 400, True), "empty": ("", False),
    "edge 299": ("e" * 299, False), "edge 300": ("e" * 300, False), "spaces": (" " * 500, False),
    "four-byte 299": ("\U0001d518" * 299, False), "four-byte 300": ("\U0001d518" * 300, False),
}


async def _role(session, slug: str, *, description: str | None = None, owner: str = OWNER) -> Opportunity:
    role = Opportunity(owner=owner, slug=slug, company=f"Firm {slug}", title=f"Lead {slug}", origin="scout",
                       match_key=f"firm {slug}|lead {slug}", status=stages.LANDING_ZONE, found=owner_today(),
                       description=description)
    session.add(role)
    await session.flush()
    return role


async def _posting(session, name: str, words: str | None, *, partial: bool = False, owner: str = OWNER) -> JobPosting:
    """A posting whose current copy holds `words` (None: it has no copy at all)."""
    source, now = uuid.uuid4(), datetime.now(UTC)
    posting = JobPosting(owner=owner, employer_id=source, ats="scout", ext_id=name, company="Firm", title="Lead",
                         match_key=name, first_seen=now, last_seen=now, links=[])
    session.add(posting)
    await session.flush()
    if words is not None:
        raw = RawPosting(owner=owner, source_id=source, reader="scout", kind="item", ext_id=name, fetched_at=now,
                         body=b"x", body_sha256=uuid.uuid4().hex.ljust(64, "0"), body_bytes=1)
        session.add(raw)
        await session.flush()
        session.add(CleansedPosting(id=uuid.uuid4(), owner=owner, raw_id=raw.id, cleaner_version=1, text_clean=words,
                                    partial=partial))
        await session.flush()
        await raw_copies.repoint(session, owner)
        await session.refresh(posting)
    return posting


def test_the_pointer_columns_are_nullable_and_the_role_pointer_has_no_foreign_key():
    assert Opportunity.__table__.c.text_posting_id.nullable
    assert JobPosting.__table__.c.text_let_go_at.nullable
    assert not Opportunity.__table__.c.text_posting_id.foreign_keys, "no foreign key, like current_cleansed_id"


async def test_text_of_is_the_pointed_copys_text_and_none_without_one(js):
    async with db.session_factory()() as session:
        posting = await _posting(session, "a", "hello " * 100)
        bare = await _posting(session, "bare", None)
        dangling = await _posting(session, "dangling", "x" * 400)
        dangling.current_cleansed_id = uuid.uuid4()  # a copy that is gone
        assert await cleansed.text_of(session, OWNER, posting) == "hello " * 100
        assert await cleansed.text_of(session, OWNER, bare) is None, "a NULL pointer"
        assert await cleansed.text_of(session, OWNER, dangling) is None, "a pointer to a copy that is gone"
        assert await cleansed.text_of(session, OTHER, posting) is None, "another owner's copy is not this owner's"
        assert await cleansed.text_of(session, OWNER, None) is None


@pytest.mark.parametrize("name", SHAPES)
async def test_whole_and_the_sql_predicates_agree_for_every_shape_of_copy(js, name):
    words, partial = SHAPES[name]
    async with db.session_factory()() as session:
        posting = await _posting(session, "p", words, partial=partial)
        copy = (await cleansed.copies(session, OWNER, [posting.current_cleansed_id]))[posting.current_cleansed_id]
        sql = (await session.execute(select(
            cleansed.has_text_sql(JobPosting.id), cleansed.thin_sql(JobPosting.id), cleansed.whole_sql(JobPosting.id)
        ).where(JobPosting.id == posting.id))).one()
        assert tuple(bool(v) for v in sql) == (bool(copy.text_clean), cleansed.thin(copy), cleansed.whole(copy)), name
        assert cleansed.whole(copy) == (len(words) >= cleansed.MIN_TEXT and bool(words) and not partial)


async def test_a_posting_with_no_copy_or_a_dangling_pointer_has_no_text_and_is_thin_in_sql_and_in_python(js):
    async with db.session_factory()() as session:
        bare = await _posting(session, "bare", None)
        gone = await _posting(session, "gone", "g" * 400)
        gone.current_cleansed_id = uuid.uuid4()
        await session.flush()
        for posting in (bare, gone):
            has, thin, whole = (await session.execute(select(
                cleansed.has_text_sql(JobPosting.id), cleansed.thin_sql(JobPosting.id),
                cleansed.whole_sql(JobPosting.id)).where(JobPosting.id == posting.id))).one()
            assert (bool(has), bool(thin), bool(whole)) == (False, True, False)
        assert cleansed.thin(None) and not cleansed.whole(None)


async def test_the_posting_predicates_name_the_owner_when_asked(js):
    async with db.session_factory()() as session:
        posting = await _posting(session, "p", "w" * 400)
        mine = select(cleansed.whole_sql(JobPosting.id, JobPosting.owner)).where(JobPosting.id == posting.id)
        assert (await session.execute(mine)).scalar_one()
        theirs = select(cleansed.whole_sql(JobPosting.id, OTHER)).where(JobPosting.id == posting.id)
        assert not (await session.execute(theirs)).scalar_one()


async def _roles_of_every_shape(session) -> dict[str, Opportunity]:
    """A role for each way of holding text, honouring the invariant (a pointer names a posting with a whole copy)."""
    whole = await _posting(session, "whole", "w" * 400)
    roles = {
        "no text": await _role(session, "none"),
        "own": await _role(session, "own", description="d" * 400),
        "own thin": await _role(session, "own-thin", description="short"),
        "own empty": await _role(session, "own-empty", description=""),
        "pointer": await _role(session, "pointer"),
        "own and pointer": await _role(session, "both", description="d" * 400),
    }
    roles["pointer"].text_posting_id = whole.id
    roles["own and pointer"].text_posting_id = whole.id
    await session.flush()
    return roles


async def test_has_text_and_the_texts_of_roles_agree_with_the_sql_for_every_shape_of_role(js):
    async with db.session_factory()() as session:
        roles = await _roles_of_every_shape(session)
        texts = await text.role_texts(session, list(roles.values()))
        by_sql = {row.id: (bool(row.has), bool(row.thin)) for row in (await session.execute(select(
            Opportunity.id, text.role_has_text_sql().label("has"), text.role_thin_sql().label("thin")))).all()}
        for name, role in roles.items():
            held = texts[role.id]
            assert text.has_text(role) == (held is not None), name
            assert by_sql[role.id] == (held is not None, len(held or "") < cleansed.MIN_TEXT), name
        assert texts[roles["pointer"].id] == "w" * 400, "the pointed copy's text"
        assert texts[roles["own and pointer"].id] == "d" * 400, "the role's own description wins"
        assert texts[roles["no text"].id] is None and texts[roles["own empty"].id] is None
        assert texts[roles["own thin"].id] == "short"
        assert by_sql[roles["own thin"].id] == (True, True)
        assert by_sql[roles["pointer"].id] == (True, False)


async def test_role_texts_binds_a_few_arguments_for_any_number_of_roles_on_a_reader(js):
    async with db.session_factory()() as session:
        roles = await _roles_of_every_shape(session)
        await session.commit()
    many = [Opportunity(id=uuid.uuid4(), owner=OWNER, description=None, text_posting_id=uuid.uuid4())
            for _ in range(STATEMENT_ARGUMENT_LIMIT + 1)]
    async with db.read_session_factory()() as reader:
        with bound_arguments() as bound:
            texts = await text.role_texts(reader, list(roles.values()) + many)
    assert len(texts) == len(roles) + len(many)
    assert texts[roles["pointer"].id] == "w" * 400 and texts[many[0].id] is None
    assert max(bound) <= FEW_ARGUMENTS


async def test_a_pointer_to_a_posting_with_no_copy_reads_as_no_text_when_the_door_looks(js):
    """The invariant says this does not happen; `has_text` trusts it (it loads no copy), and the readers that look
    (`role_texts`, the SQL) answer no text rather than a text that is gone."""
    async with db.session_factory()() as session:
        bare = await _posting(session, "bare", None)
        role = await _role(session, "dangling")
        role.text_posting_id = bare.id
        lost = await _role(session, "lost")
        lost.text_posting_id = uuid.uuid4()
        await session.flush()
        assert text.has_text(role) and text.has_text(lost)
        assert await text.role_texts(session, [role, lost]) == {role.id: None, lost.id: None}
        assert (await session.execute(select(Opportunity.id).where(text.role_has_text_sql()))).all() == []


async def test_another_owners_posting_is_never_a_roles_text(js):
    async with db.session_factory()() as session:
        theirs = await _posting(session, "theirs", "w" * 400, owner=OTHER)
        role = await _role(session, "mine")
        role.text_posting_id = theirs.id
        await session.flush()
        assert await text.role_texts(session, [role]) == {role.id: None}
        assert not (await session.execute(select(Opportunity.id).where(text.role_has_text_sql()))).all()
