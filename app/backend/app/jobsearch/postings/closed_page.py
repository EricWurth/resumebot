"""The one decision of whether a page says its own posting is closed (`closed_words.py` is the list; this reads it only
over the posting's own part of the page): Go's plain read and its page-browser look (`go_checks`), the page browser's
own look (`browser/code.py` `page_state`) and a page recipe's read (`browser/recipes/html_run.py`) all call it.
Another listing's "No longer accepting applications" in a sidebar or footer is never this posting's."""

from app.jobsearch import adapters, consent
from app.jobsearch.postings import closed_words


def own_words(html: str | None) -> str:
    """The posting's own part of the page: its main content from the title down, with the page's chrome, its
    similar-jobs blocks and a cookie banner left out (`adapters.main_text`). Empty when none can be found."""
    return adapters.main_text(consent.without_banners(html or "")) or ""


def closed_in_own_words(html: str | None) -> str | None:
    """The closed or missing phrase the posting's own part of the page says, or None."""
    return closed_words.found(own_words(html))
