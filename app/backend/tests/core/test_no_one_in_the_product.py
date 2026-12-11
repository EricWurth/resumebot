"""Built to share (docs/PRD.md 2.8): the product names no one's preferences, and a new install starts empty.

The check that no one's places, employers or pay figures are in the repository is scripts/check_no_one.py, run by
CI on every pull request: its shape rules sit in the repo, and the words themselves in a file outside it, so this
suite no longer carries a list of them. What stays here: the product files are where that check expects, and an empty
profile lets every role through."""

from pathlib import Path

from app import db
from app.config import settings
from app.jobsearch.measures.pay_place import Gates
from app.jobsearch.profile import schema as profile
from app.jobsearch.profile import views as pv

APP = db.BACKEND_DIR / "app"


def _product_files() -> list[Path]:
    files = [p for p in APP.rglob("*.py")]
    for folder in (settings.playbooks_path, settings.instructions_path, settings.templates_path):
        files += [p for p in folder.rglob("*") if p.is_file()]
    return files


def test_the_product_files_are_found():
    names = {p.name for p in _product_files()}
    assert {"schema.py", "pay_place.py", "jobsearch.scout.instructions.md", "screen_one_role.bpmn"} <= names


def test_a_new_install_starts_empty_and_lets_every_role_through():
    empty = profile.Profile()
    assert not empty.is_set()
    assert pv.engine_gates(empty) == Gates()
    assert Gates().comp_floor == 0 and Gates().excluded_employers == [] and not Gates().places_gated


#: Method constants of an empty profile: how the app works, not anyone's target, gate, place or pay figure.
METHOD_CONSTANTS = {
    "criteria.posted_within_days", "criteria.max_roles_per_run", "criteria.results_per_search",
    "criteria.default_focus",
    "gates.location.on", "gates.compensation.on", "gates.compensation.against", "gates.compensation.wide_band_ratio",
    "gates.employer_limit", "gates.employer_limit_count", "gates.employers_on", "gates.assumed_way",
    "gates.pay_currency", "gates.close_when_posting_gone",
    "scoring.match_weight",
    # the built-in ask every profile starts with (the posting's own responsibilities), given once
    "scoring.asks", "scoring.built_ins_given",
}


def _holding(value, path: str) -> list[str]:
    """The dotted paths under `value` that hold something: a non-empty list or dict (not descended), a non-blank text,
    a non-zero number or a true switch."""
    if isinstance(value, dict) and path.count(".") < 6 and not (path == "scoring.asks"):
        return [found for key, inner in value.items() for found in _holding(inner, f"{path}.{key}" if path else key)]
    if value is None or value is False or value == 0 or value == "" or value == [] or value == {}:
        return []
    if isinstance(value, str) and not value.strip():
        return []
    return [path]


def test_every_part_of_an_empty_profile_holds_no_target_gate_place_or_pay_figure():
    dumped = profile.Profile().model_dump()
    holding = {path for part in ("criteria", "gates", "scoring") for path in _holding(dumped[part], part)}
    assert holding == METHOD_CONSTANTS


def test_an_empty_profiles_settings_hold_no_list_entry():
    settings_ = profile.Profile().model_dump()["settings"]
    listed = {key: value for key, value in settings_.items() if isinstance(value, list)}
    assert listed, "the settings have list-valued preferences"
    method_lists = {"mail_leave_out_tabs", "ranking_bands", "research_stages", "work_order"}  # how the app works
    assert {key for key, value in listed.items() if value} == method_lists
