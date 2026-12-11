"""Addresses that are shown as links: a job system, the scout or the analyst may hand the app any text as an
address, and the app keeps it only when it is an http(s) address, so no link on screen can run a script."""

from types import SimpleNamespace

import pytest

from app.jobsearch import adapters
from app.jobsearch.employers import core as employers
from app.jobsearch.missions import search_run as run
from app.jobsearch.research import analysis
from app.web_address import http_url


@pytest.mark.parametrize("value", [
    "https://jobs.example.test/1", "http://jobs.example.test/a b?x=1#y", "  HTTPS://Jobs.Example.test/1  ",
    "https://jobs.example.test:8443/x",
])
def test_a_web_address_is_kept(value):
    assert http_url(value) == value.strip()


@pytest.mark.parametrize("value", [
    "javascript:alert(1)", "JavaScript:alert(1)", " javascript:alert(1)", "java\nscript:alert(1)",
    "data:text/html,x", "file:///etc/passwd", "vbscript:x", "mailto:a@example.test", "//jobs.example.test/1",
    "/careers/1", "https://", "http:///x", "https://jobs.example.test:port/x",
    "https://jobs.example.test/\x00x", "", "   ", None, 5, [],
])
def test_anything_else_is_not_an_address(value):
    assert http_url(value) is None


@pytest.mark.parametrize("value, kept", [
    ("example.com", "https://example.com"), ("  Example.com  ", "https://Example.com"),
    ("www.example.com/careers", "https://www.example.com/careers"),
    ("jobs.example.test", "https://jobs.example.test"),
    ("example.com:8443/x?y=1#z", "https://example.com:8443/x?y=1#z"),
    ("careers.example.co.uk/jobs/1", "https://careers.example.co.uk/jobs/1"),
])
def test_a_bare_domain_becomes_an_https_address(value, kept):
    assert http_url(value) == kept


def test_a_job_systems_posting_keeps_only_web_addresses():
    posting = adapters._posting(title="Lead", url="javascript:alert(1)", apply_url="https://jobs.example.test/apply")
    assert posting["url"] is None and posting["apply_url"] == "https://jobs.example.test/apply"
    assert adapters._posting(url=" https://jobs.example.test/1 ")["url"] == "https://jobs.example.test/1"


def test_a_role_the_scout_reports_keeps_an_apply_link_only_when_it_is_a_web_address():
    base = {"company": "Globex", "title": "Lead", "url": "https://jobs.example.test/1", "fit": 3, "fit_evidence": "x"}
    assert "apply_url" not in run.normalize_role({**base, "apply_url": "javascript:alert(1)"})
    assert run.normalize_role({**base, "apply_url": "https://jobs.example.test/apply"})["apply_url"] \
        == "https://jobs.example.test/apply"
    assert run.normalize_role({**base, "apply_url": "apply.example.test/1"})["apply_url"]         == "https://apply.example.test/1"
    with pytest.raises(run.RunError, match="needs the link to its posting"):
        run.normalize_role({**base, "url": "javascript:alert(1)"})


def test_the_employer_links_the_analyst_sends_are_left_out_unless_they_are_web_addresses():
    facts = analysis.EmployerFacts(website="javascript:alert(1)", careers_url=" https://careers.example.test/ ")
    assert facts.website is None and facts.careers_url == "https://careers.example.test/"
    assert analysis.EmployerFacts(website="example.com").website == "https://example.com"
    assert analysis.EmployerFacts(website="see our site").website is None


def test_a_careers_page_the_app_learns_must_be_a_web_address():
    employer = SimpleNamespace(name="Example", careers_url=None, owner_fields=[], sources={})
    assert employers.learn_careers_url(employer, "javascript:alert(1)", "the analyst") is False
    assert employer.careers_url is None and employer.sources == {}
    assert employers.learn_careers_url(employer, "https://careers.example.test/", "the analyst") is True
    assert employer.careers_url == "https://careers.example.test/"


def _employer(**kw):
    base = dict(name="Zephyr Works", aliases=[], website=None, ats=None, board=None, careers_url=None,
                owner_fields=[], sources={})
    return SimpleNamespace(**{**base, **kw})


@pytest.mark.parametrize("link", [
    "https://www.zephyrworks.test/careers",
    "https://careers.zephyrworks.test/",
    "https://www.zephyrworks.test/en/jobs/open",
    "https://www.zephyrworks.test/work-with-us",
])
def test_an_employers_own_careers_page_is_taken(link):
    employer = _employer()
    assert employers.learn_careers_url(employer, link, "the analyst") is True and employer.careers_url == link


def test_a_careers_page_on_the_employers_website_domain_is_taken_without_its_name_in_the_host():
    employer = _employer(website="https://www.zw-group.test")
    assert employers.learn_careers_url(employer, "https://jobs.zw-group.test/", "the analyst") is True


@pytest.mark.parametrize("link", [
    "https://www.reference.test/wiki/Zephyr_Works",          # an unrelated host that talks about the company
    "https://www.unrelated-company.test/careers",           # a careers path on another organisation's site
    "https://www.zephyrworks.test/",                         # the employer's front page is no careers page
    "https://www.zephyrworks.test/careers\\",               # a stray trailing backslash
    "https://www.zephyrworks.test/care ers",                 # whitespace in the address
    "https://login.zephyrworks.test/careers",               # a sign-in host
])
def test_a_link_that_is_not_the_employers_own_careers_page_is_refused_and_not_written(link):
    employer = _employer()
    assert employers.learn_careers_url(employer, link, "the scout") is False
    assert employer.careers_url is None and employer.sources == {}


@pytest.mark.parametrize("name, link", [
    ("Blue Ocean", "https://www.boston-hospital.test/careers"),    # the initials of a name are no match
    ("Zephyr Works", "https://www.acmenetworks.test/careers"),     # a generic word inside a longer word
    ("Zephyr Works", "https://www.bigzephyrworldwide.test/jobs"),  # the first word in the middle of a label
])
def test_a_name_found_only_inside_another_word_of_the_host_is_not_the_employers_site(name, link):
    employer = _employer(name=name)
    assert employers.careers_refusal(employer, link) is not None


def test_a_job_systems_bare_root_is_refused_and_the_employers_own_board_is_taken():
    from app.jobsearch import ats

    board = {"slug": "zephyrworks"}
    system = next(k for k in ats._loaded()[0] if ats.own(k, board) and ats.board_url(k, board))
    own = ats.board_url(system, board)
    root = "https://" + own.split("/")[2] + "/"
    employer = _employer()
    assert employers.learn_careers_url(employer, root, "the scout") is False
    assert employers.learn_careers_url(employer, ats.board_url(system, {"slug": "someoneelse"}), "the scout") is False
    assert employers.learn_careers_url(employer, own, "the scout") is True and employer.careers_url == own


def test_a_page_title_alone_never_makes_a_search_result_the_employers_site():
    from app.jobsearch.employers import engine_pick

    names = engine_pick.names_of("Zephyr Works")
    assert engine_pick._fit({"url": "https://www.reference.test/x", "title": "Zephyr Works - overview"}, names) is None
    assert engine_pick._fit({"url": "https://www.zephyrworks.test/x", "title": ""}, names) == "host"


def test_a_scout_and_an_analyst_hand_in_of_another_organisations_page_is_refused():
    employer = _employer()
    other = "https://careers.othercorp.test/jobs"
    assert employers.learn_careers_url(employer, other, "found by the scout", by="scout") is False
    facts = analysis.EmployerFacts(careers_url=other)
    assert "careers_url" not in analysis._research(employer, facts, by="analyst")
    assert employer.careers_url is None


def test_a_sign_in_path_on_the_employers_own_host_is_refused(caplog):
    """R-RES-08: the employer's own host is no excuse for a sign-in page: refused with its reason, logged once with
    the source, and nothing is written."""
    import logging

    employer = _employer()
    link = "https://www.zephyrworks.test/careers/login"
    assert employers.careers_refusal(employer, link) == "a sign-in page"
    with caplog.at_level(logging.INFO, logger=employers.log.name):
        assert employers.learn_careers_url(employer, link, "the scout") is False
    assert employer.careers_url is None and employer.sources == {}
    lines = [r.getMessage() for r in caplog.records if "careers page not taken" in r.getMessage()]
    assert len(lines) == 1 and "a sign-in page" in lines[0] and "the scout" in lines[0]


def test_a_page_on_a_shared_host_is_refused_even_when_the_host_carries_the_employers_name():
    from app.jobsearch.employers import follow, pairs

    shared = [h for h in sorted(pairs._shared_hosts()) if "." in h]
    assert shared
    for host in shared:
        label = follow.base_domain(host).partition(".")[0]
        employer = _employer(name=label)
        link = f"https://{host}/careers"
        assert employers.careers_refusal(employer, link) is not None, host
        assert employers.learn_careers_url(employer, link, "the scout") is False, host
        assert employer.careers_url is None
