"""The place screen: whether the owner's own place rule CLEARLY rules out a place (docs/PRD.md 30.3a neighbour).

One question, asked by every screen that sees a place before the posting is read: a site's results row, the top of a
posting's page, a scout's find, the one-time pass over waiting roles. The answer is the work location gate's own: a
place is a clear mismatch only when the gate's location line FAILS for it, All's gate alone (a role tab's own gate
adds to it and is never read here, so the screen is never wider than the gate). Everything unclear is read as now: a
place that says nothing ("3 Locations", "Remote"), several places where one passes, a bare country the owner allows,
a place the parser cannot read, a town the way of working would decide. The way of working is not assumed
(`way_read` is off), so an unlisted town with no stated way is unknown, as it is for a listing. The owner's places
are his data, read from the profile; nothing about a place is named here."""

import re
from dataclasses import dataclass

from app.jobsearch.gating import check
from app.jobsearch.gating.check import FAIL
from app.jobsearch.measures.pay_place import Gates
from app.jobsearch.profile.schema import Profile
from app.jobsearch.profile.views import engine_gates

#: A place that says the work may be remote ("Berlin or Remote"): with no way of working given, that is unclear.
_REMOTE = re.compile(r"\bremote\b", re.IGNORECASE)


@dataclass(frozen=True)
class PlaceScreen:
    """The owner's work location gate, ready to be asked about a place."""

    profile: Profile
    gates: Gates

    @classmethod
    def of(cls, profile: Profile) -> "PlaceScreen | None":
        """The screen for a profile, or None when the owner has no work location gate (nothing is ruled out)."""
        gates = engine_gates(profile)
        return cls(profile, gates) if gates.places_gated else None

    def _failed(self, location: str | None, work_mode: str | None):
        subject = check.Subject(company=None, location=location, work_mode=work_mode, comp=None, comp_min=None,
                                comp_max=None, posted=None, found=None)
        return next((line for line in check.location_lines(subject, self.profile.gates, self.gates)
                     if line.result == FAIL), None)

    def fails(self, location: str | None, work_mode: str | None = None) -> bool:
        """True only when the gate's own location line fails for this place, with the way of working given (or, with
        none, failing remote, hybrid and in person alike). Anything else, an empty place included, is False."""
        if not (location or "").strip():
            return False
        if not (work_mode or "").strip() and _REMOTE.search(location or ""):
            return False  # it may be done from where the rule allows: read as now (as the one-time pass reads it)
        return self._failed(location, work_mode) is not None

    def reason(self, location: str | None, work_mode: str | None = None) -> str:
        """The gate's own words for a place that fails (its sentence and what it rests on), for a history line."""
        line = self._failed(location, work_mode)
        return f"{line.says} {line.fact}".strip() if line is not None else ""
