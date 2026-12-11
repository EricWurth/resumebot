"""Which seeds the night layer plays: one fixed seed, the pinned ones, and the one the nightly run adds."""

import pytest

from tests.night import _seeds
from tests.night._seeds import ENV, seeds


def test_with_no_seed_in_the_environment_a_scenario_runs_once_on_the_fixed_seed():
    assert seeds({}, pinned=()) == [1]


def test_a_blank_seed_in_the_environment_adds_nothing():
    assert seeds({ENV: " "}, pinned=()) == [1]


def test_the_seed_the_nightly_run_sets_adds_one_run():
    assert seeds({ENV: "20261206"}, pinned=()) == [1, 20261206]


def test_the_nightly_seed_that_equals_one_already_run_adds_nothing():
    assert seeds({ENV: "1"}, pinned=(5,)) == [1, 5]


def test_a_pinned_seed_always_runs_with_or_without_the_environment():
    assert seeds({}, pinned=(5, 9)) == [1, 5, 9]
    assert seeds({ENV: "7"}, pinned=(5, 9)) == [1, 5, 9, 7]


def test_a_seed_in_the_environment_that_is_no_number_is_refused_not_ignored():
    with pytest.raises(ValueError):
        seeds({ENV: "tonight"}, pinned=())


def test_the_pinned_list_holds_whole_numbers_without_repeats_or_the_fixed_seed():
    assert all(isinstance(s, int) for s in _seeds.PINNED)
    assert len(set(_seeds.PINNED)) == len(_seeds.PINNED) and _seeds.FIXED not in _seeds.PINNED
