"""Migration 0192: two covering indexes for the Where to look read, and the host lookup that replaced a walk."""

import importlib.util
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import text

from app import db
from app.sites import avoid, where_view

_path = db.BACKEND_DIR / "migrations" / "versions" / "0192_where_to_look_covering_indexes.py"
_spec = importlib.util.spec_from_file_location("migration_0192", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

SQL = "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :name"


async def _plan(lite, statement) -> str:
    compiled = statement.compile(dialect=db.engine().dialect, compile_kwargs={"literal_binds": True})
    async with lite.connect() as conn:
        return "\n".join(r[3] for r in (await conn.execute(text("EXPLAIN QUERY PLAN " + str(compiled)))).all())


async def test_the_read_of_the_postings_that_became_roles_is_covered_by_its_index(lite):
    """Was: the whole-list read found the postings of kept roles in the role index and then read each posting's row
    (6 s cold on 246 thousand postings). Now the plan names the covering index, so no posting row is read."""
    sites = [SimpleNamespace(id=uuid.uuid4(), employer_id=uuid.uuid4()) for _ in range(6)]
    plan = await _plan(lite, where_view._postings_of("o", sites, ["a_system"]))
    assert f"COVERING INDEX {m.POSTINGS}" in plan, plan


async def test_the_read_of_the_kept_roles_links_is_covered_by_its_index(lite):
    """Was: the links of every kept role were read from the role rows (a 400 MB table). Now the plan is covering."""
    statement = where_view._roles_of("o")
    plan = await _plan(lite, statement)
    assert f"COVERING INDEX {m.ROLES}" in plan, plan


async def test_the_migration_makes_the_same_indexes_as_the_models_and_a_second_run_changes_nothing(lite):
    async with lite.begin() as conn:
        made = {n: (await conn.execute(text(SQL), {"name": n})).scalar_one() for n in (m.POSTINGS, m.ROLES)}
        for name in made:
            await conn.execute(text(f"DROP INDEX {name}"))
        for _ in range(2):
            await conn.run_sync(lambda c: m.add_indexes(c))
            for name, sql in made.items():
                assert (await conn.execute(text(SQL), {"name": name})).scalar_one() == sql
    assert "WHERE opportunity_id IS NOT NULL AND owner > ''" in made[m.POSTINGS]


def test_the_hosts_seen_by_name_are_the_ones_avoid_related_finds_by_a_walk():
    seen = ["example.test", "www2.example.test", "jobs.example.test", "a.b.example.test", "other.test", "xexample.test",
            "test", "deep.jobs.example.test"]
    index = where_view._SeenHosts(seen)
    for url in ["https://jobs.example.test/x", "https://example.test", "https://www.example.test/", "https://b.example.test",
                "https://other.test", "https://nothing.example", "https://test"]:
        site = SimpleNamespace(url=url, list_name="search")
        host = where_view._host(url).lower().removeprefix("www.")
        assert index.of(site) == {s for s in seen if avoid.related(host, s)}, url


def test_a_site_to_avoid_has_no_seen_hosts():
    site = SimpleNamespace(url="https://example.test", list_name=where_view.AVOID)
    assert where_view._SeenHosts(["example.test"]).of(site) == set()
    assert where_view._cloudflare_of(site, {"example.test": datetime(2026, 1, 1, tzinfo=UTC)}) is None


def test_the_roles_of_a_shared_host_are_found_by_a_whole_step_of_the_site_path():
    """`/acme` holds `/acme/jobs/1` and `/acme`, not `/acmeco`; the page's old test of every role gave the same."""
    ids = {name: uuid.uuid4() for name in ("front", "deep", "other", "plain")}
    links = [(ids["front"], "/acme"), (ids["deep"], "/acme/jobs/1"), (ids["other"], "/acmeco/jobs"),
             (ids["plain"], "")]
    by_path = where_view._at_path({}, "ats.example.test", links)
    assert sorted(by_path["/acme"]) == sorted([ids["front"], ids["deep"]])
    assert by_path["/acme/jobs"] == [ids["deep"]]
    assert by_path["/acmeco"] == [ids["other"]]
    assert "" not in by_path
