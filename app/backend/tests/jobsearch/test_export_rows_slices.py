"""The tracker export builds its rows in slices and yields between them; the turn log makes its folder once.
Everything is made up."""

import asyncio
import datetime

from app import turn_log
from app.jobsearch import stages
from app.jobsearch.imports import tracker

ROWS = tracker.EXPORT_SLICE * 2 + 7


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class _Session:
    """Answers each read with the next EXPORT_SLICE rows of `rows` (a row's first value is its place in the table)."""

    def __init__(self, rows):
        self.rows = rows
        self.asked = 0

    async def execute(self, _statement):
        start = self.asked * tracker.EXPORT_SLICE
        self.asked += 1
        return _Result(self.rows[start:start + tracker.EXPORT_SLICE])


def _wanted():
    shown = [tracker.ATTR[c] for c in tracker.COLUMNS]
    return list(dict.fromkeys([*shown, "screened_out_reason", "created_at"]))


def _table(n):
    """n made-up rows in the shape `export_rows` reads: place, then the wanted columns; every other one screened out."""
    wanted = _wanted()
    rows = []
    for i in range(n):
        values = {name: f"v{i}-{name}" for name in wanted}
        values["status"] = stages.GATED_OUT if i % 2 else next(iter(stages.LABELS))
        values["created_at"] = datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC) + datetime.timedelta(minutes=i)
        rows.append((i + 1, *[values[name] for name in wanted]))
    return rows


def test_sliced_rows_equal_the_unsliced_rows_and_the_loop_is_yielded_to():
    table = _table(ROWS)
    wanted = _wanted()
    shown = [tracker.ATTR[c] for c in tracker.COLUMNS]
    status_at = tracker.COLUMNS.index("status")
    want_kept, want_dropped = [], []
    for _place, *values in table:
        by = dict(zip(wanted, values, strict=True))
        if by["status"] == stages.GATED_OUT:
            want_dropped.append([tracker._cell(by[n]) for n in tracker.SCREENED_ATTRS])
        else:
            row = [tracker._cell(by[n]) for n in shown]
            row[status_at] = stages.LABELS.get(by["status"], by["status"])
            want_kept.append(row)

    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0)

    async def run():
        task = asyncio.create_task(ticker())
        session = _Session(table)
        out = await tracker.export_rows(session, "owner")
        task.cancel()
        return out, session.asked

    (got_kept, got_dropped), asked = asyncio.run(run())
    assert got_kept == want_kept
    assert got_dropped == want_dropped
    assert asked == 3  # 2 * EXPORT_SLICE + 7 roles: three reads of a slice each, none of the whole table
    assert ticks >= 5  # a yield between the reads and after each slice built


def test_the_turn_log_makes_its_folder_once_and_retries_after_a_failure(tmp_path, monkeypatch):
    folder = tmp_path / "logs"
    now = datetime.datetime(2030, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)
    log = turn_log.TurnLog(folder, clock=lambda: now)
    calls = []
    real = type(folder).mkdir

    def counting(self, *a, **k):
        calls.append(self)
        return real(self, *a, **k)

    monkeypatch.setattr(type(folder), "mkdir", counting)
    log.record(0.1, 0.1)
    log.record(0.2, 0.2)
    assert len(calls) == 1
    assert len((folder / "turn-waits-2030-01-02.log").read_text(encoding="utf-8").splitlines()) == 2

    blocked = tmp_path / "blocked"
    blocked.write_text("a file", encoding="utf-8")
    again = turn_log.TurnLog(blocked, clock=lambda: now)
    calls.clear()
    again.record(0.1, 0.1)
    again.record(0.1, 0.1)
    assert len(calls) == 2  # a failure sets nothing, so each line tries again
