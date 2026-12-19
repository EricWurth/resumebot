"""Editing an employer's name to nothing is refused, not a server error or a nameless record (docs/PRD.md 50.5)."""

import pytest

from app import db
from app.jobsearch.employers import core as employers
from app.jobsearch.employers.core import EmployerError
from tests.support import OWNER

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("blank", ["", "   "])
async def test_a_blank_name_is_refused_and_the_name_and_key_stay(js, blank):
    async with db.session_factory()() as session:
        employer = await employers.make(session, OWNER, "Fabrikam")
        key = employer.key
        with pytest.raises(EmployerError):
            await employers.edit(session, OWNER, employer.id, {"name": blank})
        assert employer.name == "Fabrikam" and employer.key == key
