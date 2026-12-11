"""A runbook's `read_times` (docs/PRD.md 48.14; the owner, 2026-11-19): the times of day a board's search is read.
Every site here is made up."""

import pytest
from pydantic import ValidationError

from app.sites import registry
from app.sites.registry import Registry
from app.sites.schema import Runbook


def _doc(key: str, host: str, **over) -> dict:
    return {"schema": 1, "key": key, "name": key.title(), "kind": "board", "hosts": [host], **over}


def test_a_runbook_names_the_times_of_day_its_board_is_read():
    book = Runbook.model_validate(_doc("timed", "timed.test", read_times=["01:00", "13:00"]))
    assert book.read_times == ("01:00", "13:00")
    assert Runbook.model_validate(_doc("plain", "plain.test")).read_times == (), "absent: the night's read only"


@pytest.mark.parametrize("bad", [["25:00"], ["1:00"], ["13:60"], ["noon"], ["13:00", "13:00"]])
def test_a_read_time_is_a_time_of_day_named_once(bad):
    with pytest.raises(ValidationError):
        Runbook.model_validate(_doc("timed", "timed.test", read_times=bad))


def test_the_registry_says_the_times_and_the_hosts_of_the_boards_that_name_them():
    reg = Registry([Runbook.model_validate(d) for d in (
        _doc("timed", "timed.test", read_times=["13:00", "01:00"]), _doc("plain", "plain.test"))], terms=())
    assert reg.read_times() == ("01:00", "13:00")
    assert reg.read_time_hosts() == ("timed.test",)
    with registry.replaced(reg):
        assert registry.read_times() == ("01:00", "13:00") and registry.read_time_hosts() == ("timed.test",)
