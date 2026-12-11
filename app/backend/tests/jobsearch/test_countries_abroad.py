"""Places the app calls another country's (measures/countries.py `abroad`), and the US places it must never so call.
Country and city names are world data; no owner's place is named."""

import pytest

from app.jobsearch.measures.countries import abroad

US = ["United States"]


@pytest.mark.parametrize("place", [
    "Budapest Hungary", "Client Site, IDN, Nongsa Batam", "CW Site, MYS, Kuala Lumpur", "HoChiMinhCity", "Mannheim",
    "CW Site, THA, Rayong", "Bangkok, Thailand", "Belgrade, Serbia", "Sofia, Bulgaria", "Vienna, Austria",
    "Istanbul, Turkey", "Rotterdam, Netherlands", "Derby, UK", "Nottingham, England", "Montral QC", "FRA", "ESP",
    "Jakarta, Indonesia", "Hanoi, Vietnam", "Prague, Czech Republic", "Athens, Greece", "Lima, Peru",
    "Santiago, Chile", "Cairo, Egypt", "Warsaw, Poland", "Mexico City, Mexico",
])
def test_a_place_abroad_is_abroad(place):
    assert abroad(place, US)


@pytest.mark.parametrize("place", [
    "Lebanon, NH", "Paris, TX", "Lima, OH", "London, KY", "Berlin, NH", "Peru, IN", "Birmingham, AL",
    "Remote, USA", "Remote CW Site, USA, Flexible United States", "Turkey, TX", "Rotterdam, NY", "Derby, KS",
    "Nottingham, MD", "Vienna, VA", "Cairo, IL", "Athens, GA", "Moscow, ID", "Poland, OH", "Mexico, MO",
    "Georgia", "Victoria, TX", "Valencia, CA", "Santiago, TX", "Sofia, NC", "Belgrade, MT", "Hungary, WI",
    "Oakfield, OH", "Pinecrest, TX", "Houston, Texas", "Remote, Georgia", "Atlanta, Georgia, United States",
    "Rayong, USA", "Wellington, FL", "Manchester, NH", "Toronto, OH", "Dublin, OH", "Canton, OH",
    "Lebanon", "Victoria", "Valencia", "Santiago", "Athens", "Cairo", "Vienna", "Moscow", "Lima",
])
def test_a_us_shaped_place_never_flips_to_abroad(place):
    assert abroad(place, US) is None


def test_an_iso_code_is_never_a_us_state_code():
    assert abroad("Town, IN", US) is None  # India's code is IND, and IN is Indiana
    assert abroad("Town, CA", US) is None
    assert abroad("Town, DE", US) is None


def test_ontario_with_a_california_code_is_a_california_town_not_canada():
    assert abroad("Ontario, CA", US) is None


@pytest.mark.parametrize("place", ["Ontario, Canada", "Ontario", "Toronto, CA", "Toronto, Ontario"])
def test_a_canadian_place_stays_canada(place):
    assert abroad(place, US) == "Canada"


def test_a_bare_manchester_is_not_abroad_and_one_with_a_us_state_is_not_either():
    assert abroad("Manchester", US) is None
    assert abroad("Manchester, NH", US) is None


@pytest.mark.parametrize("place", ["Manchester, UK", "Manchester, England", "Perth, Australia"])
def test_an_ambiguous_town_that_gives_its_country_is_abroad(place):
    assert abroad(place, US)


def test_a_bare_manchester_is_not_closed_by_the_remote_gate():
    from app.jobsearch.measures import pay_place as g
    from tests.jobsearch.test_gates import make_gates

    gates = make_gates(remote_countries=["United States"])
    assert g._remote_ok("Manchester", "manchester", gates) is not False
    assert g._remote_ok("Manchester, UK", "manchester, uk", gates) is False
