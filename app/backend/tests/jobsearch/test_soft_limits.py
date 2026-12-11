"""The soft-limit rule any job board read by the app shares (docs/PRD.md 28.5a): two signs in a row trip it, a good page
between forgets the first, and the reason names the signs. Made-up host; no I/O."""

from app.jobsearch.fetch import soft_limits

HOST = "boards.example.test"


def test_one_sign_alone_trips_nothing_and_the_second_in_a_row_does():
    signs = soft_limits.Signs(HOST)
    assert signs.sign(soft_limits.EMPTY_SEARCH) is False and not signs.tripped
    assert signs.sign(soft_limits.BLANK_POSTING) is True and signs.tripped


def test_a_good_page_between_two_signs_forgets_the_first():
    signs = soft_limits.Signs(HOST)
    signs.sign(soft_limits.CAPPED)
    signs.good()
    assert signs.sign(soft_limits.CAPPED) is False


def test_the_reason_names_the_host_and_the_signs_in_order():
    signs = soft_limits.Signs(HOST)
    signs.sign(soft_limits.EMPTY_SEARCH)
    signs.sign(soft_limits.BLANK_POSTING)
    why = signs.reason()
    assert HOST in why and "soft limit" in why
    assert why.index(soft_limits.EMPTY_SEARCH) < why.index(soft_limits.BLANK_POSTING)
