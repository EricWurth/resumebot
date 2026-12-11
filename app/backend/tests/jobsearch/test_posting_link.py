"""What a posting's stored link keeps (`app/jobsearch/posting_link.py`; the owner, 2026-11-24: "We should make sure we
strip all of the optional parameters off posting urls, the "?" stuff."; docs/PRD.md 32.7): no fragment, and of the query
only the parameters that name the posting. Pure: one string in, one string out, with a made-up runbook for the host
that names its own. Every host and id is made up."""

import pytest

from app.jobsearch import posting_link as pl
from app.jobsearch.browser import reader as br
from app.sites import address_rules, registry
from app.sites.registry import Registry
from app.sites.schema import Runbook

VENDOR = "jobs.vendorbox.example.test"


@pytest.fixture(autouse=True)
def a_vendor_that_names_its_parameters():
    """A job system whose posting is named by `jobref` and `board` (data in its runbook), and whose `view` is not."""
    doc = {"schema": 1, "key": "vendorbox", "name": "Vendorbox", "kind": "host", "hosts": ["vendorbox.example.test"],
           "address": {"one_posting": [{"path": "p/detail", "query": {"jobref": "any"}}], "keep_query": ["board"]}}
    with registry.replaced(Registry([Runbook.model_validate(doc)], restricted_present=True, terms=())):
        yield


def test_tracking_and_view_parameters_and_the_fragment_always_go():
    link = ("https://careers.acme.example.test/job/48213?utm_source=feed&utm_medium=x&gh_src=ab12&source=board"
            "&ref=friend&vendor-origin=applied&sort=date&lang=en#apply")
    assert pl.clean(link) == "https://careers.acme.example.test/job/48213"


def test_a_parameter_the_hosts_runbook_names_stays_and_the_rest_goes():
    link = f"https://{VENDOR}/p/detail?jobref=ABC-7&board=east&view=full&utm_source=x&other=1#top"
    assert pl.clean(link) == f"https://{VENDOR}/p/detail?jobref=ABC-7&board=east"


def test_on_an_unknown_host_an_id_named_parameter_with_an_id_value_stays():
    link = "https://emp.example.test/careers/open-roles?gh_jid=4617575006&region=us&lang=en&jobId=77&team=data"
    assert pl.clean(link) == "https://emp.example.test/careers/open-roles?gh_jid=4617575006&jobId=77"
    # a name that is an id's with a value that is none (a word) is not kept
    assert pl.clean("https://emp.example.test/job/4821?job=latest&utm_term=a") == "https://emp.example.test/job/4821"


def test_a_link_whose_only_id_is_in_the_query_keeps_the_values_that_can_only_be_ids():
    link = ("https://emp.example.test/careers/open-positions/senior-data-analyst-role?"
            "gni=8a7885a8a0abfd5001a0f33f6e930b73&gnk=job&utm_source=x")
    assert pl.clean(link) == ("https://emp.example.test/careers/open-positions/senior-data-analyst-role?"
                              "gni=8a7885a8a0abfd5001a0f33f6e930b73"), "or every posting of the page is one link"


def test_a_page_that_is_needed_to_be_a_posting_keeps_what_makes_it_one():
    link = "https://hr.emp.example.test/psp/EMPLOYER.gbl?page=HRS_APP_JBPST_FL&jobopeningid=1234&utm_source=x"
    assert pl.clean(link) == "https://hr.emp.example.test/psp/EMPLOYER.gbl?page=HRS_APP_JBPST_FL&jobopeningid=1234"


def test_two_postings_that_differ_only_by_an_id_parameter_stay_two():
    first = pl.clean("https://emp.example.test/careers/open?jobId=1001&utm_source=x")
    second = pl.clean("https://emp.example.test/careers/open?jobId=1002&utm_source=x")
    assert first != second
    assert br.canonical(first)[0] != br.canonical(second)[0]
    assert pl.ext_form(first) != pl.ext_form(second)


def test_a_search_names_no_posting_so_it_keeps_its_filters_and_loses_only_its_tracking():
    link = "https://www.searchsite.example.test/jobs/search?keywords=analyst&f_TPR=r86400&utm_source=x#results"
    assert pl.clean(link) == "https://www.searchsite.example.test/jobs/search?keywords=analyst&f_TPR=r86400"
    # an encoding a search was written in is kept as it was
    assert pl.clean("https://x.example.test/jobs?q=AI+governance&fromage=1") == (
        "https://x.example.test/jobs?q=AI+governance&fromage=1")


def test_a_link_with_nothing_to_drop_is_itself_and_what_is_not_an_address_is_left_alone():
    assert pl.clean("https://emp.example.test/job/4821") == "https://emp.example.test/job/4821"
    assert pl.clean("  https://emp.example.test/job/4821  ") == "https://emp.example.test/job/4821"
    for odd in ("", None, "mailto:a@b.example.test?subject=x", "not a link?x=1"):
        assert pl.clean(odd) == ((odd or "").strip() if isinstance(odd, str) or odd is None else odd)


def test_a_link_with_and_one_without_the_dropped_parameters_are_the_same_posting_by_every_key():
    with_them = "https://www.emp.example.test/job/4821/?utm_source=a&lang=en&gh_src=z#x"
    plain = "https://emp.example.test/job/4821"
    assert br.canonical(with_them) == br.canonical(plain)
    assert pl.ext_form(with_them) == "https://www.emp.example.test/job/4821/"
    # the key a posting was stored under before the link was stripped is still found
    assert br.legacy_key("https://emp.example.test/job/4821?lang=en") == "emp.example.test/job/4821?lang=en"
    assert br.canonical("https://emp.example.test/job/4821?lang=en")[0] == "emp.example.test/job/4821"


def test_an_ids_that_a_reader_made_of_a_link_is_stripped_the_same_way_and_another_id_is_not_touched():
    assert pl.ext_form("https://emp.example.test/job/4821?utm_source=a", "x") == "https://emp.example.test/job/4821"
    assert pl.ext_form("/jobs/4821?jobId=7&lang=en", "https://emp.example.test/careers") == "/jobs/4821?jobId=7"
    assert pl.ext_form("4617575006", "https://emp.example.test/job/4617575006?lang=en") == "4617575006"
    assert pl.ext_form("/jobs/4821?lang=en", None) == "/jobs/4821?lang=en", "a path with no host says nothing"


def test_a_runbooks_keep_query_is_checked_when_it_loads():
    address_rules.check({"keep_query": ["board", "jid"]})
    for bad in ("board", ["Board"], [""], [1]):
        with pytest.raises(ValueError, match="keep_query"):
            address_rules.check({"keep_query": bad})
