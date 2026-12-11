"""The copy from the old Postgres database (`app.migrate.plan`) follows the models: `js_postings.text` is gone from them
(migration 0196), so an old database that still has the column is not copied, and the stop says so in words, rather
than the copy dropping a text with no replacement. No server: the old database is a fake that answers the one
question the plan asks it."""

import pytest

from app.migrate import plan


class _Old:
    """The old database's `information_schema.columns`, for every table the app owns."""

    def __init__(self, extra: dict[str, set[str]]):
        self.extra = extra

    async def fetch(self, _sql, names):
        rows = []
        for table in plan.target_tables():
            if table.name not in names:
                continue
            added = set(plan.ADDED_DAYS.get(table.name, {})) | plan.ADDED_POINTERS.get(table.name, set())
            for column in {c.name for c in table.columns} - added | self.extra.get(table.name, set()):
                rows.append({"table_name": table.name, "column_name": column})
        return rows


async def test_the_plan_reads_every_table_when_the_old_database_is_at_the_models():
    plans = await plan.make(_Old({}))
    assert {p.name for p in plans} >= {"js_postings", "js_raw_postings", "js_cleansed_postings"}
    assert "text" not in {c.name for p in plans if p.name == "js_postings" for c in p.read}


async def test_an_old_database_that_still_holds_posting_text_is_not_copied_and_the_stop_says_which_column():
    with pytest.raises(plan.CopyError, match=r"js_postings: the old table has text, which the copy would drop"):
        await plan.make(_Old({"js_postings": {"text"}}))
