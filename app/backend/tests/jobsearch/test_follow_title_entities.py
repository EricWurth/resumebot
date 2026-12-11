"""A posting page's title that says "&amp;" is the role whose title says "&" (PRD path 28, the posting page's title)."""
import json
from types import SimpleNamespace

from app.jobsearch import adapters
from app.jobsearch.browser import code
from app.jobsearch.employers import follow
from app.jobsearch.postings import this_posting


def _page(title: str) -> str:
    ld = json.dumps({"@type": "JobPosting", "title": title, "description": "<p>Do the work.</p>"})
    return f'<html><head><script type="application/ld+json">{ld}</script></head><body></body></html>'


def test_titles_match_across_an_escaped_ampersand():
    assert follow.titles_match("Alpha & Beta Lead", "Alpha &amp; Beta Lead")


def test_titles_with_different_words_still_differ():
    assert not follow.titles_match("Alpha & Beta Lead", "Alpha &amp; Gamma Lead")


def test_page_facts_unescapes_the_title_and_the_company():
    ld = {"@type": "JobPosting", "title": "Alpha &amp; Beta", "hiringOrganization": {"name": "Fish &amp; Co"},
          "description": "x"}
    page = f'<script type="application/ld+json">{json.dumps(ld)}</script>'
    facts = adapters.page_facts(page)
    assert facts["title"] == "Alpha & Beta"
    assert facts["company"] == "Fish & Co"


def test_its_title_accepts_an_escaped_page_title():
    job = SimpleNamespace(title="Alpha & Beta Lead")
    assert code._its_title(job, "Alpha &amp; Beta Lead")
    assert not code._its_title(job, "Gamma &amp; Delta Cook")


def test_same_job_passes_the_same_entity_pair():
    assert this_posting.same_job("Alpha & Beta Lead", "Alpha &amp; Beta Lead")


def test_the_no_text_note_quotes_the_real_title():
    job = SimpleNamespace(title="Gamma Cook")
    note = code._no_text_note(_page("Alpha &amp; Beta Lead"), job)
    assert 'titled "Alpha & Beta Lead"' in note
