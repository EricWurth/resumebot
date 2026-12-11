"""The address Launch opens for a role, in the browser the owner chose (`Settings.launch_browser`), and whether a role
has one (the owner, 2026-11-21: "we launch based on the setting we set. firefox right?"; "If we don't have a link, it
shouldn't be in ready to launch.").

Launch opens the owner's own browser (Chrome or Firefox, `Settings.launch_browser`), which loads any web address. A
role's link is the first of its web addresses: the employer's own posting when sourcing found it, else the apply link,
else the role's link, a bare home page last. A role with none has no link, and so no place in Ready to Launch (`deck`,
`board.move`, `favorites`).
No database and no network: the module is read by the pipeline and by Go alike."""

from __future__ import annotations

from urllib.parse import urlsplit

from app.jobsearch.models import Opportunity

#: The two browsers of the owner's own that Launch can open its tabs in (`Settings.launch_browser`; Chrome is the
#: default).
CHROME, FIREFOX = "chrome", "firefox"

#: What a role is told when it has no link in the chosen browser (a move to Ready to Launch, a star).
NO_LINK_WORDS = ("It has no link the chosen browser can open, so it cannot be in Ready to Launch: Launch only opens a "
                 "role's own link.")
#: The history line of a role that left Ready to Launch for want of a link.
LEFT_READY_WORDS = "it has no link the chosen browser can open"


def web(text: str | None) -> str | None:
    text = (text or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else None


def bare(link: str) -> bool:
    """A site's home page: no path and no query, so no particular posting."""
    parts = urlsplit(link)
    return not parts.path.strip("/") and not parts.query


def addresses(role: Opportunity) -> list[str]:
    """The role's web addresses, the employer's own posting first, then the apply link, then the role's link."""
    own = web(role.source_url) if role.source_kind == "employer" else None
    return [x for x in (own, web(role.apply_url), web(role.url)) if x]


def link_of(role: Opportunity) -> str | None:
    """The address Launch opens: the first web address that is not a bare home page, else the first one; None when
    there is none."""
    found = addresses(role)
    return next((x for x in found if not bare(x)), found[0] if found else None)


def has_link(role: Opportunity) -> bool:
    return link_of(role) is not None

