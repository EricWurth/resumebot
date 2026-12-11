"""A job board's soft limit: it does not refuse, it quietly gives less (docs/PRD.md 28.5a). The signs are a search that
unexpectedly returns no results, pagination cut short or capped, and a posting's page that loads blank (no description
text). One sign alone is nothing, since a search can be empty and a page can be slow to draw; two in a row mean the site
is holding the reader back, and the reader rests the host the way a refusal rests it (`host_stops.stop(..., rest=True)`:
for a day (24 hours, then the next ticked hour of the mission's grid: PRD 25.10), never counted toward a stop for
good) and stops its read. Any good page between
two signs forgets the first. A reader keeps one `Signs` for the host it reads and tells it of each page; no site is
named here."""

from dataclasses import dataclass, field

#: A search that returned no results where results were expected.
EMPTY_SEARCH = "a search returned no results"
#: Pagination cut short or capped: a page after a full one came back empty.
CAPPED = "pagination was cut short"
#: A posting's page that loaded with no description text.
BLANK_POSTING = "a posting's page loaded blank"
#: How many signs in a row rest the host.
IN_A_ROW = 2


@dataclass
class Signs:
    """The signs one reader has met in a row on one host."""

    host: str
    limit: int = IN_A_ROW
    met: list[str] = field(default_factory=list)

    def sign(self, kind: str) -> bool:
        """A sign: remembered; true when `limit` of them in a row have now been met."""
        self.met.append(kind)
        return self.tripped

    def good(self) -> None:
        """A good page: the signs before it are forgotten."""
        self.met.clear()

    @property
    def tripped(self) -> bool:
        return len(self.met) >= self.limit

    def reason(self) -> str:
        """Why the host is rested, in words, for the night's report and the host's record."""
        return (f"{self.host} looks like it is limiting the reader (soft limit: {'; then '.join(self.met)}), "
                "so it is rested for a day")
