"""The robots exception is the owner's own switch, set only through `PUT /sites/robots-exempt` (CLAUDE.md; docs/PRD.md
2.57.4): the page's ordinary settings save keeps what is stored whatever it is sent, and stores the other fields."""

from app import db
from app.jobsearch.profile import store as profile_store
from tests.support import OWNER, load_profile


async def _stored() -> dict:
    async with db.session_factory()() as session:
        return (await profile_store.current(session, OWNER)).settings.model_dump(mode="json")


async def _set_exempt(on: bool) -> None:
    async with db.session_factory()() as session:
        current = (await profile_store.current(session, OWNER)).settings.model_dump(mode="json")
        await profile_store.save(session, OWNER, "settings", {**current, "read_robots_exempt": on}, by="test")
        await session.commit()


async def test_a_settings_save_from_the_page_cannot_change_the_robots_exempt_setting(client):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    base = await _stored()
    assert base["read_robots_exempt"] is False

    on = await client.put("/api/v1/profile/settings", json={"data": {**base, "read_robots_exempt": True,
                                                                     "days_between_employer_applications": 61}})
    assert on.status_code == 200
    now = await _stored()
    assert now["read_robots_exempt"] is False, "a page's save cannot switch it on"
    assert now["days_between_employer_applications"] == 61, "the other fields of the same save are stored"

    await _set_exempt(True)
    off = await client.put("/api/v1/profile/settings", json={"data": {**now, "read_robots_exempt": False,
                                                                      "days_between_employer_applications": 62}})
    assert off.status_code == 200
    after = await _stored()
    assert after["read_robots_exempt"] is True, "nor switch it off"
    assert after["days_between_employer_applications"] == 62
