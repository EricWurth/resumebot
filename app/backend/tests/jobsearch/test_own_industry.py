"""An employer's own industry apart from the markets it serves (docs/PRD.md 21.4, 30.6): `industry` joins the industry
field with the sectors, and sectors often name the clients' markets, so a firm with healthcare clients met an ask for
healthcare employers. `own_industry` is the industry field alone."""
from datetime import date

import pytest

from app.jobsearch.employers import core as employers
from app.jobsearch.fit import scoring
from app.jobsearch.measures import dials
from app.jobsearch.models import Employer
from app.jobsearch.profile.scoring import Ask
from app.jobsearch.research import employer as research
from tests.support import OWNER

TODAY = date(2026, 6, 1)
WORDS = "health, pharma, biotech"


def _row(**fields) -> Employer:
    return Employer(owner=OWNER, key="k", name="K", **fields)


def test_own_industry_is_the_industry_field_alone_in_lower_case():
    known = employers.facts(_row(industry="Audit And Advisory", sectors=["Healthcare", "Banking"]), TODAY)
    assert known["own_industry"] == "audit and advisory"
    assert known["industry"] == "audit and advisory healthcare banking", "industry keeps joining the sectors"


@pytest.mark.parametrize("fields", [{}, {"industry": ""}, {"industry": None, "sectors": ["Healthcare"]}])
def test_own_industry_is_absent_when_the_industry_field_is_empty(fields):
    assert "own_industry" not in employers.facts(_row(**fields), TODAY)


def test_an_ask_on_own_industry_ignores_the_markets_an_employer_serves():
    ask = Ask(id="healthcare", says="Healthcare employer", fact="own_industry", op="in", value=WORDS, points=5)
    audit = employers.facts(_row(industry="Audit", sectors=["Healthcare"]), TODAY)
    clinic = employers.facts(_row(industry="Healthcare services"), TODAY)
    assert scoring._decide_fact(ask, audit)[0] is False
    assert scoring._decide_fact(ask, clinic)[0] is True
    assert scoring._decide_fact(ask, employers.facts(_row(sectors=["Healthcare"]), TODAY)) is None, "no field: it waits"


def test_an_ask_on_industry_still_reads_the_sectors():
    ask = Ask(id="public", says="Serves the public sector", fact="industry", op="in", value="public sector", points=5)
    known = employers.facts(_row(industry="Consulting", sectors=["Public sector"]), TODAY)
    assert scoring._decide_fact(ask, known)[0] is True


def test_the_researcher_finds_own_industry_in_the_industry_field():
    assert research.FACT_FIELDS["own_industry"] == "industry"


def test_own_industry_has_its_sentence_in_plain_words():
    assert dials.says("own_industry", "in", "health, pharma") == "The employer's own industry is in health or pharma."
