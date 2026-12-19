"""The cheap facts of a posting, read in code (the token efficiency plan spec step 1, `posting_facts.py`): place,
way of working, pay, travel and the employer, from the structured data a page embeds and from the posting's header
lines, each with the line it rests on. Every name, number and sentence is made up."""

import json

import pytest

from app.jobsearch.gating import posting_facts as pf

HEADER = """Programs Lead
Location: Oakfield, ST
Work type: Hybrid
Pay range: $90,000 - $115,000 per year
Company: Fabrikam Labs

About the job
We need someone to lead the programs team. This role may require up to 25% travel.
"""


def test_header_lines_give_the_place_the_way_of_working_the_pay_the_travel_and_the_employer_each_with_its_line():
    found = pf.extract(HEADER)
    assert (found.place.value, found.place.quote) == ("Oakfield, ST", "Location: Oakfield, ST")
    assert (found.mode.value, found.mode.quote) == ("hybrid", "Work type: Hybrid")
    assert (found.pay.value, found.pay.quote) == ("$90,000-$115,000", "Pay range: $90,000 - $115,000 per year")
    assert found.employer.value == "Fabrikam Labs"
    assert "25% travel" in found.travel.value
    assert all(fact.by == pf.CODE for fact in (found.place, found.mode, found.pay, found.employer, found.travel))


def test_a_schema_org_job_posting_in_the_text_gives_its_facts_before_the_lines_do():
    posting = {"@type": "JobPosting", "title": "Programs Lead", "jobLocationType": "TELECOMMUTE",
               "hiringOrganization": {"name": "Fabrikam Labs"}, "description": "<p>Lead.</p>",
               "jobLocation": {"address": {"addressLocality": "Oakfield", "addressRegion": "ST",
                                           "addressCountry": "US"}},
               "baseSalary": {"currency": "USD", "value": {"minValue": 95000, "maxValue": 120000,
                                                          "unitText": "YEAR"}}}
    page = ('<html><script type="application/ld+json">' + json.dumps(posting)
            + "</script><body>Work type: Hybrid</body></html>")
    found = pf.extract(page)
    assert (found.mode.value, found.mode.by) == ("remote", pf.STRUCTURED)  # the page's data, not its line
    assert found.place.value == "Oakfield, ST, US" and found.place.by == pf.STRUCTURED
    assert found.pay.by == pf.STRUCTURED and found.bands[0][:2] == (95000, 120000)
    assert found.employer.value == "Fabrikam Labs"


def test_a_way_of_working_is_taken_only_where_the_posting_says_it_of_this_job():
    for said, want in [("Workplace type: On-site", "onsite"), ("Remote: Yes", "remote"), ("Hybrid", "hybrid"),
                       ("This is an on-site role in our Oakfield office.", "onsite"),
                       ("This position is fully remote.", "remote")]:
        assert pf.mode_from_text(f"Programs Lead\n{said}\nMore.").value == want
    # Benefits, the company's culture and two readings that disagree say nothing of this job.
    for silent in ["We offer remote work options and a gym.", "We are a hybrid workplace.",
                   "Work type: Remote or hybrid", "Remote: No"]:
        assert pf.mode_from_text(f"Programs Lead\nAbout the job\n{silent}") is None
    assert pf.mode_from_text("Work type: Hybrid\nThis is an on-site role.") is None


def test_pay_is_read_from_a_line_with_a_pay_word_and_a_figure_never_from_revenue_or_a_bonus():
    found, bands = pf.pay_from_text("About us\nWe raised $50,000,000 in funding.\nSigning bonus of $5,000.\n"
                                    "The base salary range is $120,000 - $150,000 a year.")
    assert found.value == "$120,000-$150,000" and bands == [(120000, 150000, found.quote)]
    assert pf.pay_from_text("Intern pay: $26 - $46 per hour")[0].value == "$54,080-$95,680"  # an hourly year
    # The line before may carry the word.
    assert pf.pay_from_text("Pay range:\n$90,000 - $115,000")[0].value == "$90,000-$115,000"
    assert pf.pay_from_text("We grew to $500 million in revenue.")[0] is None


def test_several_ranges_are_the_first_for_the_role_and_the_most_generous_for_what_may_stop_it():
    text = ("The pay range for this role is $100,000 - $120,000 per year.\n"
            "In New York the pay range is $130,000 - $160,000 per year.")
    found, bands = pf.pay_from_text(text)
    assert found.value == "$100,000-$120,000"
    assert pf.generous(bands) == (130000, 160000)
    assert pf.generous([]) is None


def test_a_quote_stands_only_when_its_words_are_in_the_posting():
    text = "Location: Oakfield, ST\nThe job is “on-site” – five days."
    assert pf.quote_in(text, "location: oakfield,  ST")
    assert pf.quote_in(text, 'The job is "on-site" - five days.')
    assert not pf.quote_in(text, "The job is hybrid")
    assert not pf.quote_in(text, "") and not pf.quote_in(text, "on")


def test_a_haiku_read_is_given_the_header_and_the_condition_lines_and_never_the_whole_posting():
    body = "\n".join(f"Paragraph {i} says one thing about the work and nothing about where it is." for i in range(60))
    text = (f"Programs Lead\nLocation: Oakfield, ST\n{body}\nTravel is up to 25% of the year.\n"
            "The pay range is $1 to $2.")
    lines = pf.lines_for(text)
    assert "Location: Oakfield, ST" in lines and "Travel is up to 25% of the year." in lines
    assert "Paragraph 59" not in lines and len(lines) < len(text) // 2
    assert len(pf.lines_for(text, limit=60)) <= 60


def test_a_line_that_talks_of_annual_pay_is_handed_to_the_read_wherever_it_stands_in_the_posting():
    """Old: `has_pay_words` counted a line with a figure and "annually", so the pay was asked for, but `lines_for` left
    it out (it holds no condition word), so a town on that line was never shown to the read. New: every line that
    `has_pay_words` counts is handed."""
    pay = "United States, Ohio, Riverton - 100,000.00 - 150,000.00 USD annually"
    text = "Programs Lead\n" + "".join(f"Duty number {n} of the job.\n" for n in range(40)) + pay + "\n"
    assert pf.has_pay_words(text)
    assert pay in pf.lines_for(text).splitlines()


# --- places, pay and travel read from more of the ways postings write them (audit 354: classes 16, 19, 21, 35) -------


def test_a_sentence_that_says_this_role_may_be_worked_hybrid_or_remote_gives_remote():
    for said in ["This role may be hybrid or remote.",
                 "This position can be worked hybrid or remote depending on you."]:
        assert pf.mode_from_text(f"Programs Lead\nAbout the job\n{said}").value == "remote"
    # The pinned labels stay no fact; a sentence about the company, or about another way, is none either.
    for silent in ["Work type: Remote or hybrid", "We are a hybrid or remote workplace.",
                   "This role may be hybrid or on-site."]:
        assert pf.mode_from_text(f"Programs Lead\nAbout the job\n{silent}") is None


def test_a_range_with_the_currency_after_the_figures_is_read_in_the_owners_currency_only():
    found, bands = pf.pay_from_text("The range is 155,000.00 - 210,000.00 USD annually")
    assert found.value == "$155,000-$210,000" and [b[:2] for b in bands] == [(155000, 210000)]
    assert pf.pay_from_text("The base pay is 90,000 to 120,000 USD a year.")[0].value == "$90,000-$120,000"
    assert pf.pay_from_text("The range is 155,000 - 210,000 CAD annually")[0] is None  # not the owner's currency
    assert pf.pay_from_text("The salary is 155,000 USD annually")[0] is None  # ranges only
    both = pf.pay_from_text("The salary range is $155,000 - $210,000 USD annually")[1]
    assert [b[:2] for b in both] == [(155000, 210000)]  # a mark on both sides is one range, not two


@pytest.mark.parametrize(("line", "want"), [
    ("Salary: 102,000.00 - 136,000.00 - 170,000.00 USD Annual", (102000, 170000)),
    ("Salary: $102,000 - $136,000 - $170,000 Annual", (102000, 170000)),
    ("Salary for job 1234 - 100,000 - 120,000 USD Annual", (100000, 120000)),  # no midpoint: the number is no pay
])
def test_a_minimum_a_midpoint_and_a_maximum_are_read_from_the_minimum_to_the_maximum(line, want):
    assert [b[:2] for b in pf.pay_from_text(line)[1]] == [want]


def test_each_range_of_a_line_is_its_own_band_and_the_one_naming_the_roles_place_is_the_roles():
    text = ("Location: Oakfield, OH\n"
            "Pay: Riverton, CA $130,000 - $150,000; Oakfield, OH $100,000 - $120,000 per year.")
    found, bands = pf.pay_from_text(text)
    assert [b[:2] for b in bands] == [(130000, 150000), (100000, 120000)]
    assert pf.generous(bands) == (130000, 150000)  # the gate's most generous rule is unchanged
    assert found.value == "$130,000-$150,000"  # with no place given, today's choice: the first
    assert pf.extract(text).pay.value == "$100,000-$120,000"  # the posting's own place picks its band
    assert pf.extract(text).pay.quote in text
    # A line with one range is read as before, whatever its figures.
    assert pf.pay_from_text("Pay range: $90,000 - $115,000 (median $100,000)")[1][0][:2] == (90000, 115000)


@pytest.mark.parametrize("line", [
    "Pay: $130,000 - $150,000 (Riverton, CA); $100,000 - $120,000 (Oakfield, OH) per year",
    "Pay: $100,000 - $120,000 (Oakfield, OH); $130,000 - $150,000 (Riverton, CA) per year",
    "Salary: $130,000 - $150,000 (Riverton), $100,000 - $120,000 (Oakfield), or $90,000 - $95,000 (Lakeside)",
    "Pay: $130,000 - $150,000 in Riverton, $100,000 - $120,000 in Oakfield",
    "Pay: $100,000 - $120,000 in Oakfield and $130,000 - $150,000 in Riverton",
    "The pay is $100,000 - $120,000 a year. In Riverton, $130,000 - $150,000 a year",
    "Pay: for Oakfield, $100,000 - $120,000, and for Riverton, $130,000 - $150,000",
    "Oakfield, OH: $100,000 - $120,000 for Lead Riverton, CA: $130,000 - $150,000 for Lead",
    # the same range for two towns: the second is not lost
    "Oakfield: $100,000 - $120,000; Lakeside: $130,000 - $150,000; Riverton: $130,000 - $150,000",
])
def test_a_place_goes_with_the_range_it_stands_beside_before_it_or_after_it(line):
    found, bands = pf.pay_from_text(line, place="Riverton, CA")
    assert found is not None and found.value == "$130,000-$150,000"
    assert "Riverton" in found.quote and found.quote in line
    assert len(bands) >= 2


def test_a_place_that_could_be_either_ranges_leaves_the_first():
    line = "Pay: $100,000 - $120,000 Riverton $130,000 - $150,000"
    assert pf.pay_from_text(line, place="Riverton, CA")[0].value == "$100,000-$120,000"


def test_a_structured_pay_longer_than_a_pay_line_is_refused_and_the_text_is_read_instead(monkeypatch):
    monkeypatch.setattr(pf, "structured", lambda text: {"comp": "As the person hired you will be paid " * 8
                                                        + "$100,000 - $120,000 a year"})
    found = pf.extract("Programs Lead\nPay range: $90,000 - $115,000 per year\n")
    assert found.pay.value == "$90,000-$115,000" and found.pay.by == pf.CODE
