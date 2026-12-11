"""A board is one employer's own (docs/PRD.md 28.1 and 28.8): its tenant, id, slug or host on a job system, never the
system's root host, and never one two employers hold, which would read it twice. A link to a vendor's front page, its
sign-in or its assets is not a board; two employers whose records point at one board do not both get it, and the one
whose name it carries (or the owner's own word) keeps it; a board two employers already hold is taken from the one it
is not, and a careers page does not give an employer a board another holds. Every employer and address is made up
(example.test, or a name no one has); no network."""


from app.jobsearch import ats
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import resolve
from app.jobsearch.models import Employer


def test_a_name_is_on_a_board_when_both_are_read_the_same_way_whatever_joins_the_words():
    def employer(name: str) -> Employer:
        return Employer(key=employers.key_of(name), name=name, aliases=[])

    owns = resolve.owns
    assert owns(employer("Quillon & Marlowe"), "feedtwo", {"slug": "quillon-and-marlowe"})
    assert owns(employer("Quillon and Marlowe"), "feedtwo", {"slug": "Quillon_And_Marlowe"})
    assert owns(employer("Quillon & Marlowe"), "tenantone",
                {"tenant": "quillon", "shard": "wd5", "site": "Quillon_and_Marlowe"})
    assert owns(employer("Quillon & Marlowe"), "feedtwo", {"slug": "quillonmarlowe"}), "run together is still its name"
    assert owns(employer("Sandstone Partners"), "feedtwo", {"slug": "sandstone-partners"}), "a word holding 'and' stays"
    assert owns(employer("Anderson"), "feedtwo", {"slug": "anderson"})
    assert not owns(employer("Quillon & Marlowe"), "feedtwo", {"slug": "quillon-and-fernwood"})
    assert not owns(employer("Fernwood"), "feedtwo", {"slug": "and-the-group"}), "only words that are noise say nothing"


def test_a_name_that_only_shares_letters_with_another_does_not_own_its_board():
    def employer(name: str) -> Employer:
        return Employer(key=employers.key_of(name), name=name, aliases=[])

    assert not resolve.owns(employer("Quillon"), "feedtwo", {"slug": "quillons"}), "a plural is another name"
    assert not resolve.owns(employer("Quillon"), "feedtwo", {"slug": "quillonx"})
    assert resolve.owns(employer("Quillon Insurance"), "feedtwo", {"slug": "quillon"}), "whole words of its name"
    assert resolve.owns(employer("Quillon Marlowe"), "feedtwo", {"slug": "quillonmarlowe"}), "squashed still owns"
    assert resolve.owns(Employer(key="fernwood", name="Fernwood", aliases=["Quill"]), "feedtwo", {"slug": "quill"})


def test_a_generic_job_board_word_on_a_board_never_makes_it_an_employers():
    def employer(name: str) -> Employer:
        return Employer(key=employers.key_of(name), name=name, aliases=[])

    on_careers = {"tenant": "zq4417", "shard": "wd5", "site": "Careers"}
    assert not resolve.owns(employer("Quillon Careers"), "tenantone", on_careers), "a site called Careers is no name"
    assert not resolve.owns(employer("Quillon External"), "tenantone", {**on_careers, "site": "External_Careers"})
    assert resolve.owns(employer("Quillon Careers"), "tenantone", {**on_careers, "site": "Quillon_Careers"})
    assert resolve.owns(employer("Quillon"), "tenantone", {**on_careers, "tenant": "quillon"}), "its tenant still is"


def test_pointing_an_employer_at_another_board_drops_the_old_boards_address_from_its_careers_page():
    old = {"slug": "oldslug"}
    system = "feedtwo"
    page = ats.board_url(system, old)
    e = Employer(key="fernwood", name="Fernwood", aliases=[], ats=system, board=old, board_url=page,
                 careers_url=page, sources={"careers_url": resolve.BOARD_SOURCE}, owner_fields=[])
    resolve.take(e, system, {"slug": "newslug"}, "link")
    assert e.board == {"slug": "newslug"}
    assert e.careers_url == e.board_url, "the new board's own page, not the old one's"
    assert "oldslug" not in (e.careers_url or "")


def test_a_customer_code_holds_the_name_as_whole_words():
    def employer(name: str) -> Employer:
        return Employer(key=employers.key_of(name), name=name, aliases=[])

    assert resolve.owns(employer("Zeta"), "feedtwo", {"slug": "zen1029zeta"})
    assert not resolve.owns(employer("Zet"), "feedtwo", {"slug": "zen1029zeta"})
    assert not resolve.owns(employer("Zenith Trade"), "feedtwo", {"slug": "zen1029zeta"})
    assert not resolve.owns(employer("Zeta"), "feedtwo", {"slug": "zetas"})


def _system_with_a_page() -> str:
    board = {"slug": "oldslug"}
    return next(k for k in ats._loaded()[0] if ats.own(k, board) and ats.board_url(k, board))


def _on_board_a(owner_fields, careers_url):
    old = {"slug": "oldslug"}
    system = _system_with_a_page()
    return Employer(key="fernwood", name="Fernwood", aliases=[], ats=system, board=old,
                    board_url=ats.board_url(system, old), careers_url=careers_url,
                    sources={"careers_url": {"source": "the analyst", "by": "analyst"}}, owner_fields=owner_fields)


def test_re_pointing_keeps_a_careers_page_the_owner_wrote_and_drops_the_apps_page_on_the_old_board():
    """R-RES-10 (2.54.4): the owner's own careers page stays when the employer is pointed at another board; a page
    the app took that sits on the old board (not its exact address) goes, and the new board's page takes its place."""
    system = _system_with_a_page()
    old_page = ats.board_url(system, {"slug": "oldslug"})
    owners = _on_board_a(["careers_url"], old_page + "/jobs")
    resolve.take(owners, system, {"slug": "newslug"}, "link")
    assert owners.careers_url == old_page + "/jobs", "the owner wrote it: it stays"

    apps = _on_board_a([], old_page + "/jobs")
    assert apps.careers_url != apps.board_url
    resolve.take(apps, system, {"slug": "newslug"}, "link")
    assert apps.board == {"slug": "newslug"}
    assert "oldslug" not in (apps.careers_url or "")
    assert apps.careers_url == apps.board_url == ats.board_url(system, {"slug": "newslug"})
    assert apps.sources["careers_url"]["source"] == resolve.BOARD_SOURCE
