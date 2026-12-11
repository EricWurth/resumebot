"""The browser sessions' instructions on the Apply control (docs/PRD.md 32.3a, the owner, 2026-11-25; 2.58.1: a session
never clicks Apply, the code does it first): a session begins no application, hands back easy_apply
when the click opens a form on the board, and follows the owner's two exceptions. Reads the shipped files only."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3] / "instructions"
READERS = ["browser.reader.page.instructions.md"]


def text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", READERS)
def test_a_reader_never_clicks_apply_because_the_code_already_did_it_first(name):
    """2.58.1 (the owner, 2026-12-07; PRD 32.3a): was "a session may click the control labelled Apply once"; now a
    session never clicks Apply and reads where it leads from the digest only."""
    body = text(name)
    assert "Do not apply for a job (Apply, Easy Apply)." not in body, "the old blanket ban is gone"
    assert "click the control labelled Apply" not in body
    assert "Never click Apply" in body and "the app's code already did" in body


@pytest.mark.parametrize("name", READERS)
def test_a_reader_begins_no_application_past_the_click(name):
    body = text(name)
    assert "do not sign in or start an application" in body.lower()
    assert "go no further" in body
    assert "`easy_apply`" in body


@pytest.mark.parametrize("name", READERS)
def test_a_reader_follows_the_three_exceptions(name):
    body = text(name)
    assert "dead link" in body and "`not_found`" in body
    assert "career site" in body and "`url` its address" in body
    assert "another job board" in body and "never follow it" in body


def test_the_pathfinder_template_no_longer_forbids_the_click():
    body = (ROOT.parent / "templates" / "browser.pathfinder.runbook.template.md").read_text(encoding="utf-8")
    assert "never click Apply" not in body
