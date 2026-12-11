"""Which reason a role shows when more than one gate stops it (docs/PRD.md 30.4 and 30.12; the owner, 2026-11-18,
decision 9: Hard pass grouped by when the app checks each row): the first failed line by its stage (when the job is
found, when the posting is read, after the employer is researched or the role analysed), then by its row. Only the
reason shown changes, never whether the role is stopped."""

from app.jobsearch.gating import check as gating
from app.jobsearch.states import StopGate


def line(id_: str, kind: str, gate: StopGate, stage: str | None = None, result: str = gating.FAIL) -> gating.Line:
    return gating.Line(id_, kind, id_, result, "", "app", gate, stage=stage)


def first(*lines: gating.Line) -> str | None:
    stop = gating.first_stop(lines)
    return stop.gate_id if stop else None


def test_a_gate_found_with_the_job_shows_before_one_read_from_the_posting_whatever_the_order_given():
    rule = line("rule", "rule", StopGate.RULE)  # a sentence a reader answers: when the posting is read
    pay = line("pay", "compensation", StopGate.COMPENSATION)  # carried by the job: when it is found
    assert first(rule, pay) == "pay"  # on main the part order put Description before Benefits / Compensation


def test_a_job_fact_is_found_or_read_by_its_fact():
    title = gating.Line("t", "job_fact", "t", gating.FAIL, "", "app", StopGate.RULE, stage="found")
    years = gating.Line("y", "job_fact", "y", gating.FAIL, "", "app", StopGate.RULE, stage="read")
    assert first(years, title) == "t"


def test_a_posting_age_is_found_before_a_terms_gate_is_read():
    terms = line("terms", "posting_terms", StopGate.RULE)
    age = line("age", "posting_age", StopGate.RULE)
    assert first(terms, age) == "age"


def test_an_employer_fact_or_an_analyst_sentence_comes_after_what_the_posting_read_shows():
    fact = line("fact", "employer_fact", StopGate.RULE)
    analyst = line("analyst", "rule", StopGate.RULE, stage="researched")
    read = line("read", "rule", StopGate.RULE)
    assert first(fact, analyst, read) == "read"
    assert first(analyst, fact) == "analyst"  # same stage: the first row


def test_within_one_stage_the_first_row_wins():
    a = line("a", "rule", StopGate.RULE)
    b = line("b", "rule", StopGate.RULE)
    assert first(a, b) == "a"
    assert first(b, a) == "b"


def test_a_site_you_avoid_is_the_first_check_even_listed_last():
    site = line("host", "site", StopGate.SITE)
    employer = line("emp", "employer", StopGate.EMPLOYER)
    assert first(employer, site) == "host"


def test_a_line_that_passes_never_shows_and_none_failed_is_no_stop():
    assert first(line("emp", "employer", StopGate.EMPLOYER, result=gating.PASS)) is None


def test_the_job_facts_the_job_carries_are_found_and_the_rest_are_read_from_the_posting():
    from app.jobsearch.profile.gate_words import stage_of_job_fact

    found = ["title", "employer_named", "distance_miles", "posted_days"]
    read = ["experience_years", "degree_required", "clearance", "travel_percent"]
    assert [stage_of_job_fact(f) for f in found] == ["found"] * 4
    assert [stage_of_job_fact(f) for f in read] == ["read"] * 4
