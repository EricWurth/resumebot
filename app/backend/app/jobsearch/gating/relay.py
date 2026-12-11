"""A job board that relays another company's role (the owner, 2026-11-26: "do 2 as well, skip [that board's] roles";
"as a general rule we are trying to avoid [the board] ... I dont' want to rely on it"; PRD 32.3d).

Some postings come from a job board that stands in for the hiring company: the employer record's own address is the
board's front page, so the role can never be found on a company's own site. The test is the smallest sure one, from
facts the app holds and no agent's text: the employer's website is a job board's front page, or its careers address is
one and its website is that board's host or missing. A board link is one `address.is_board_link` calls so, with the
boards the app knows by name (the registry's). The owner's own job sites are not counted: the owner lists a company's
own careers page there too, and on a copy of the live data every such host would have made a real employer a relay
(PRD 32.3d). A company page on a board
(`board.test/company/acme`) is a profile of one company and not the board, so it is no relay.

A second way in (2.37.1, PRD 32.3d): the employer's researched `industry` or `sectors` say it is a job board or a
job-search service (`BOARD_WORDS`, a small list of generic words). Its relayed roles have no board's address (the apply
link is on the employer's own site, a relay path), so the test cannot rest on the address; it rests on there being no
link on the employer's own job system (`on_own_system`): the board company's own corporate jobs stay.

The line it makes (`check.results`) is the app's own fact, not the owner's Company rule: it never touches an employer's
`gated` switch and `check_employers` does not turn it off. It never stops a subject that has a link off the boards (the
employer's own posting is known, so the role is findable)."""

from urllib.parse import urlsplit

from app.jobsearch import ats
from app.jobsearch.address import is_board_link
from app.sites import avoid

#: The line id, what it says, and the reason a stopped role shows.
LINE = "employer_relay"
SAYS = "The employer is a job board that does not name the hiring company."


def _front_page_of_a_board(url: str | None) -> bool:
    """Whether the address is a job board's front page: a board link with no path beyond the root."""
    text = (url or "").strip()
    if not text or not is_board_link(text):
        return False
    parts = urlsplit(text if "://" in text else f"//{text}")
    return parts.path in ("", "/")


def is_relay(website: str | None, careers_url: str | None) -> bool:
    """Whether an employer record is a job board standing in for a company (the test in the module's words)."""
    if _front_page_of_a_board(website):
        return True
    if not _front_page_of_a_board(careers_url):
        return False
    return not (website or "").strip() or avoid.host_of(website) == avoid.host_of(careers_url)


def only_on_boards(links) -> bool:
    """Whether every link the subject has is a job board's: none leads to an employer's own site."""
    return all(is_board_link(link) for link in links if link)


#: Words that say an employer is a job board or a job-search service, in its researched industry or sectors (lowercase,
#: matched inside the words the researcher wrote, a hyphen read as a space: "job-matching" is "job matching").
#: "Recruiting" and "staffing" alone are no sign: a staffing firm is the Employer named dial's (PRD 46.4), and a
#: recruiting software maker is no relay.
BOARD_WORDS = ("job board", "job search", "job listing", "job aggregator", "job portal", "job marketplace",
              "employment website", "employment site", "job matching")


def says_job_board(industry: str | None, sectors) -> bool:
    """Whether an employer's researched industry or one of its sectors names it a job board or a job-search service."""
    texts = [industry or "", *(str(x) for x in (sectors or []))]
    return any(word in text.lower().replace("-", " ") for text in texts for word in BOARD_WORDS)


def _own_board(board_url: str, link: str) -> bool:
    """Whether the link is under the employer's recorded board address: the same host and, when the board's address has
    a path (a customer on a job system's shared host), the same path start."""
    if avoid.host_of(board_url) != avoid.host_of(link):
        return False
    base = [p.lower() for p in urlsplit(board_url if "//" in board_url else f"//{board_url}").path.split("/") if p]
    path = [p.lower() for p in urlsplit(link if "//" in link else f"//{link}").path.split("/") if p]
    return path[:len(base)] == base


def on_own_system(board_url: str | None, link: str | None) -> bool:
    """Whether a link is on the employer's own job system: under its recorded board address, or the same customer's
    board on the same job system (`ats.parse` of the two name one board). A job board's own link is never."""
    text, base = (link or "").strip(), (board_url or "").strip()
    if not text or not base or is_board_link(text):
        return False
    if _own_board(base, text):
        return True
    mine, theirs = ats.parse(base), ats.parse(text)
    return bool(mine and theirs and mine.board and theirs.board and mine.board.parts
                and mine.board.system == theirs.board.system
                and all(str(theirs.board.parts.get(k, "")).lower() == str(v).lower()
                        for k, v in mine.board.parts.items() if k in theirs.board.parts)
                and any(k in theirs.board.parts for k in mine.board.parts))


def relays_by_words(industry: str | None, sectors, board_url: str | None, links) -> bool:
    """The second test: the employer says it is a job board, and the subject has a link and none is on the employer's
    own job system. A subject with no link at all is left alone (nothing says where it leads)."""
    found = [link for link in links if link]
    return (says_job_board(industry, sectors) and bool(found)
            and not any(on_own_system(board_url, link) for link in found))
