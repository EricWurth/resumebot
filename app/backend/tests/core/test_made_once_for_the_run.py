"""The helper that makes a value once for a whole parallel run (`tests/support.made_once_for_the_run`)."""

from tests.support import made_once_for_the_run


def test_a_value_made_for_the_run_is_made_once_whoever_asks_and_kept_whole(monkeypatch):
    import shutil
    import tempfile
    import uuid
    from pathlib import Path

    run_id = uuid.uuid4().hex
    monkeypatch.setenv("PYTEST_XDIST_TESTRUNUID", run_id)
    made = []

    def make():
        made.append(1)
        return {"rows": [1, 2, 3]}

    try:
        first = made_once_for_the_run("k", make)
        again = made_once_for_the_run("k", make)  # what another worker's ask is: the file is there
        assert first == again == {"rows": [1, 2, 3]} and len(made) == 1
        assert made_once_for_the_run("other", make) == first and len(made) == 2, "a key of its own is made of its own"
        monkeypatch.delenv("PYTEST_XDIST_TESTRUNUID")
        made_once_for_the_run("k", make)
        assert len(made) == 3, "with no xdist there is nothing to share, and it is made each time"
    finally:
        shutil.rmtree(Path(tempfile.gettempdir()) / f"resumebot-shared-{run_id}", ignore_errors=True)
