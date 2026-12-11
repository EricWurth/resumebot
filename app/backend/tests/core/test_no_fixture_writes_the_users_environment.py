"""No fixture of any scope writes the user's environment for real: a module-scoped fixture that runs `resumebot init`
set the real user variable to a test folder (found 2026-12-07, after a whole check), because the function-scoped guard
is not yet in force when a module fixture is made."""
import pytest

from app import setup_cli


@pytest.fixture(scope="module")
def writer_seen_by_a_module_fixture():
    return setup_cli._set_user_variable


def test_a_module_fixture_sees_the_refusing_writer(writer_seen_by_a_module_fixture):
    assert writer_seen_by_a_module_fixture.__module__ != setup_cli.__name__
