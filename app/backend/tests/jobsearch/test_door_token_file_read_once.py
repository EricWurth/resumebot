"""The door's token file is read once for as long as its modified time is the same (PRD 17.12, 3.0.0): each door call
used to read it, on the engine loop. A changed file is read again at once. Everything here is made up."""

import os
from pathlib import Path

from app.jobsearch.work import door


def test_the_token_file_is_read_once_until_its_modified_time_changes(tmp_path, monkeypatch):
    path = tmp_path / "token"
    path.write_text("first-token", encoding="utf-8")
    reads: list[Path] = []
    real = Path.read_text

    def counting(self, *a, **k):
        reads.append(self)
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", counting)
    assert door.refusal_reason("Bearer first-token", path) is None
    assert door.refusal_reason("Bearer first-token", path) is None
    assert door.refusal_reason("Bearer wrong", path) == "token does not match"
    assert reads == [path], "one read for three calls"
    path.write_text("second-token", encoding="utf-8")
    stamp = path.stat().st_mtime_ns + 5_000_000
    os.utime(path, ns=(stamp, stamp))
    assert door.refusal_reason("Bearer first-token", path) == "token does not match"
    assert door.refusal_reason("Bearer second-token", path) is None
    assert len(reads) == 2, "a changed file is read again"


def test_a_file_that_goes_missing_refuses_at_once(tmp_path):
    path = tmp_path / "token"
    path.write_text("tok", encoding="utf-8")
    assert door.refusal_reason("Bearer tok", path) is None
    path.unlink()
    assert (door.refusal_reason("Bearer tok", path) or "").startswith("token file unreadable")
