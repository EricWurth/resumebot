"""The postings statement behind Where to look's role counts (docs/PRD.md 30.3) is driven by the roles that are not
gated out, not by every posting of the owner: a join lets the planner scan all of the owner's postings (hundreds of
thousands) and probe a role for each, which ran past the statement time limit on a large database. The statement
filters the postings with an IN subquery over the roles, so the few kept roles drive it. Made-up data only."""

import uuid

from sqlalchemy.dialects import sqlite

from app.sites import where_view
from app.sites.models import Site
from tests.support import OWNER


def test_postings_statement_is_driven_by_the_roles_not_gated_out():
    sites = [Site(id=uuid.uuid4(), owner=OWNER, employer_id=uuid.uuid4()) for _ in range(6)]
    sql = str(where_view._postings_of(OWNER, sites, ["alpha"]).compile(dialect=sqlite.dialect()))
    assert " JOIN " not in sql
    assert "opportunity_id IN (SELECT js_opportunities.id" in sql


def test_postings_statement_of_sites_alone_keeps_the_employer_index_join():
    site = Site(id=uuid.uuid4(), owner=OWNER, employer_id=uuid.uuid4())
    sql = str(where_view._postings_of(OWNER, [site], []).compile(dialect=sqlite.dialect()))
    assert " JOIN js_opportunities" in sql
