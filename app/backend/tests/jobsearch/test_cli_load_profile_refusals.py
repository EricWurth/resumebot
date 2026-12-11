"""`cli.py load-profile` refuses what the page's own save refuses (docs/PRD.md 30.10, 46: a line only a reader could
judge, a new negative weight), and saves none of the file's parts when one is refused. Everything is made up."""

import json
from types import SimpleNamespace

from sqlalchemy import func, select

from app import db
from app.jobsearch import cli
from app.jobsearch.models import ProfileVersion
from app.jobsearch.profile import store as profile_store
from app.settings import settings

FINE = {"location": {"remote": {"on": True, "locations": ["Nowhere Land"]}}}
READER_LINE = {"other": [{"id": "badge", "kind": "rule", "section": "description", "text": "A made-up sentence."}]}
NEGATIVE = {"asks": [{"id": "bad", "section": "company", "says": "Made-up fact.", "fact": "employees", "op": ">",
                      "value": 10, "points": -3, "checked_by": "app"}]}


async def _versions() -> int:
    async with db.session_factory()() as session:
        return await session.scalar(select(func.count()).select_from(ProfileVersion).where(
            ProfileVersion.owner == settings.owner))


async def _load(tmp_path, parts: dict) -> int:
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(parts), encoding="utf-8")
    return await cli._load_profile(SimpleNamespace(file=str(path), by="test", why="made up"))


async def test_a_file_with_a_line_only_a_reader_could_judge_is_refused_and_saves_no_part(js, tmp_path, capsys):
    before = await _versions()
    assert await _load(tmp_path, {"gates": {**FINE, **READER_LINE}, "settings": {}}) == 1
    assert "no reader judges a line" in capsys.readouterr().err
    assert await _versions() == before, "no part of the file was saved"


async def test_a_file_with_a_new_negative_weight_is_refused(js, tmp_path, capsys):
    before = await _versions()
    assert await _load(tmp_path, {"scoring": NEGATIVE}) == 1
    assert "negative" in capsys.readouterr().err
    assert await _versions() == before


async def test_a_file_the_page_would_save_is_saved(js, tmp_path, capsys):
    assert await _load(tmp_path, {"gates": FINE}) == 0
    assert "gates: saved as version" in capsys.readouterr().out
    async with db.session_factory()() as session:
        assert (await profile_store.stored_data(session, settings.owner, "gates"))["location"]["remote"]["on"] is True
