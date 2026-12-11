"""A card and a role page show pay with its currency and unit; the card reads pay as the gates and the ask do
(docs/PRD.md 30.4; the owner, 2026-11-19: "70 what. penauts?")."""
import pytest

from app.jobsearch.measures import pay_place
from app.jobsearch.pipeline import row as role_row


def test_a_bare_hourly_range_from_a_listing_chip_shows_dollars_an_hour():
    assert role_row._pay_words("70 - 75", "Program Manager") == "$70–$75 an hour"


def test_a_bare_hourly_range_is_read_as_a_year_by_the_gates_too():
    assert pay_place.parse_comp_text("70 - 75") == (145_600, 156_000)
    assert pay_place.hourly_range("70 - 75") == (70, 75)


def test_a_bare_hourly_range_of_a_part_time_role_is_no_year_but_still_shows_its_unit():
    assert pay_place.parse_comp_text("70 - 75", part_time=True) == (None, None)
    assert role_row._pay_words("70 - 75", "Fractional Program Manager") == "$70–$75 an hour"


@pytest.mark.parametrize("comp", ["$140,000 - $160,000 a year", "$140K-$160K"])
def test_an_annual_range_shows_as_before(comp):
    assert role_row._pay_words(comp, "Program Manager") == "$140K–$160K"


UNREADABLE = ["Depends on Experience", "3,000 EUR - 6,000 EUR per month", "135,000 CAD - 155,000 CAD a year"]


@pytest.mark.parametrize("comp", UNREADABLE)
def test_pay_the_app_cannot_read_shows_the_posted_words(comp):
    assert role_row._pay_words(comp, "Program Manager") == comp[:40]


def test_hourly_pay_in_another_currency_is_not_shown_as_dollars():
    assert role_row._pay_words("CAD 60 - 70 per hour", "Program Manager") == "CAD 60 - 70 per hour"


@pytest.mark.parametrize("comp", ["5 days", "401", "1 - 2", "2024 - 2025", "9,500"])
def test_a_bare_number_that_is_no_hourly_rate_is_not_read(comp):
    assert pay_place.hourly_range(comp) is None
    assert pay_place.parse_comp_text(comp) == (None, None)


def test_a_single_bare_figure_shows_as_an_hourly_rate():
    assert role_row._pay_words("60", "Program Manager") == "$60 an hour"


def test_a_fraction_of_a_dollar_keeps_its_cents():
    assert role_row._pay_words("$62.50/hr - $70/hr", "Program Manager") == "$62.50–$70 an hour"


@pytest.mark.parametrize("comp", ["140,000 - 160,000", "140000 - 160000"])
def test_a_bare_yearly_range_shows_as_a_year_and_is_read_as_one(comp):
    assert role_row._pay_words(comp, "Program Manager") == "$140K–$160K"
    assert pay_place.parse_comp_text(comp) == (140_000, 160_000)


@pytest.mark.parametrize(("comp", "words"), [("$82,500 a year", "$83K"), ("$83,500 a year", "$84K"),
                                              ("$97,500 a year", "$98K")])
def test_card_pay_rounds_a_half_thousand_up_not_to_even(comp, words):
    """`round` is banker's: 82,500 showed $82K. Half rounds up, as the pay figures elsewhere do (`comp.round_to`)."""
    assert role_row._pay_words(comp, "Program Manager") == words
