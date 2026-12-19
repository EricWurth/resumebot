"""A job system's own brand is never a role's company (docs/PRD.md 32.3l): when the posting's link is
`<employer>.<vendor>.<tld>`, the vendor's name is the host's second-level word, not the employer. Made-up names only."""

from app.jobsearch.models import Employer
from app.jobsearch.pipeline import company_name

LINKS = ["https://acme.hirehost.example/jobs/1"]


def test_the_vendor_brand_of_the_links_host_is_not_a_company():
    assert company_name.host_like("Hirehost", LINKS)
    assert company_name.host_like("HireHost", LINKS)


def test_the_vendor_brand_is_replaced_by_the_employers_name():
    assert company_name.of_employer("Hirehost", Employer(name="Acme"), LINKS) == "Acme"


def test_the_vendor_brand_under_a_two_part_suffix_is_not_a_company():
    assert company_name.host_like("Hirehost", ["https://acme.hirehost.co.uk/jobs/1"])


def test_a_company_that_differs_from_the_vendor_brand_is_kept():
    assert not company_name.host_like("Acme", LINKS)
    assert company_name.of_employer("Acme Staffing", Employer(name="Acme"), LINKS) == "Acme Staffing"


def test_an_employer_that_owns_its_own_domain_keeps_its_name():
    # no subdomain: the second-level word of `acme.example` is the employer itself, not a vendor
    assert not company_name.host_like("Acme", ["https://acme.example/careers/1"])
