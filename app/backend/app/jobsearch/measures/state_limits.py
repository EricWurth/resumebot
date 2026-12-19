"""The states a remote posting hires in, read from its text (docs/PRD.md 30.2; the owner, 2026-12-14: "a remote job that
will not hire in the owner's state is stopped").

A remote posting is judged as remote anywhere in the country, but many say they hire only where they are registered
("only able to hire employees who currently reside in AZ, CA, ...") or leave some states out ("unable to hire
individuals residing in Alaska; Delaware"). `limits_in` reads those sentences from a posting's whole text and
`shut_out` says whether the user's own state is closed. Two forms are read:

* a closed list (`ONLY`): the states the posting hires in, three or more. The user's state must be on one of them.
* an exclusion (`NOT`): the states it does not hire in, one or more. The user's state must not be on every one.

Only a sentence that says who is hired or where they may live, in front of a list of states, is a limit, and its words
are tied together: the person who lives in the states is the candidate, the employee to be hired or "you" (never a
customer, a patient, a territory or the staff the employer already has), and what is refused is hiring, the person, the
position or remote work (never a benefit that is "not available in" a state). "Anywhere" is no limit. A pay band by
state ("Based in New York, Colorado: $..."), a fair-chance or other legal notice, a preference, a list of offices, a
travel area, a licence held, customers served, or a sentence that names one or two towns is no limit. In doubt there is
no limit. A posting that gives several lists (one for hourly and one for salaried employees) lets the user's state in
if any closed list has it.

Names and codes are read across line breaks and bullets; "D.C." and "U.S." do not end a sentence. A code that is also a
word (IN, OR, ME, OK, HI) counts only inside a list of codes, never as a word. Pure text work: no database, no
network."""

import re
from dataclasses import dataclass

from app.jobsearch.measures.countries import US_CODES, US_STATES

ONLY = "only"
NOT = "not"

#: The most states a closed list must name, and the fewest an exclusion may (a sentence that names one or two states
#: after "hire in" is more often a town's or an office's).
MIN_CLOSED = 3

_CODE_OF = {name.lower(): code for name, code in zip(US_STATES, US_CODES, strict=False)}
#: The name a state is spoken of by, for the sentence that says why a role was stopped.
_NAME_OF = {code: name for name, code in zip(US_STATES, US_CODES, strict=False)}
_NAME_OF["DC"] = "the District of Columbia"
#: Codes that are also English words: taken as a state only beside a comma, in a list of codes, never as a word.
_WORD_CODES = frozenset({"IN", "OR", "ME", "OK", "HI"})

_NAMES = "|".join(re.escape(n) for n in sorted(US_STATES, key=len, reverse=True))
#: A state is a name with its capitals or a two-letter word in capitals that is a code: written so, and case-sensitive,
#: the scan of a whole posting costs a fifth of what an any-case scan does (docs/PRD.md 30.2, the measure).
_TOKEN = re.compile(rf"(?P<name>\b(?:{_NAMES})\b(?!\s+City\b))|(?P<code>\b[A-Z]{{2}}\b)")
_CODES = frozenset(US_CODES)
_DC = re.compile(r"\bWashington,?\s*D\.?\s?C\b\.?|\bD\.C\.", re.IGNORECASE)
_US = re.compile(r"\bU\.S\.(?:A\.)?")
#: What may stand between two states of one list: punctuation, bullets, line breaks and the words that join them.
_JOIN = re.compile(
    r"^(?:[\s,;:()\[\]/&|•·*.\-–—]|\band\b|\bor\b|\band/or\b|\bplus\b|\balso\b|\bincluding\b"
    r"|\bto include\b|\bas well as\b|\bthe states? of\b|\bstates?\b|\bthe\b|\bpuerto rico\b|\bguam\b"
    r"|\b(?:u\.?s\.? )?virgin islands\b|\b(?:u\.?s\.? )?territories\b)*$", re.IGNORECASE)
_LONGEST_GAP = 40
#: Where a sentence begins: after a full stop, a blank line or a bullet, or at a label ("Location Requirement: ...",
#: "ATTENTION: ..."): what comes before it is another field's. A full stop in "e.g. Texas" cuts the context short,
#: which can only lose a limit, never make one.
_SENTENCE = re.compile(r"[.!?]\s+(?=[A-Z0-9•*(\"'-])|\n\s*\n|\n\s*[•*-]\s|\s[•*]\s|"
                       r"(?<=[a-z0-9)\].])\s+(?=(?:[A-Z][A-Za-z/&-]*\s){0,3}[A-Z][A-Za-z/&-]*:\s)")
_CONTEXT = 420

#: The person a job is for. A patient, a customer, a member or a nurse to be recruited is none of these, so a list of
#: where they live says nothing.
_WHO = (r"(?:candidates?|applicants?|individuals?|people|persons?|residents?|employees?|workers?|associates?|"
        r"team members?|consultants?|you|anyone|those|talent)")
#: The words that may stand between that person and where they live: "employees who currently", "candidates with a
#: primary". Any other word ("employees will support members living in") makes it someone else who lives there.
_GLUE = (r"(?:\s+(?:who|that|are|is|be|can|may|must|will|do|currently|presently|physically|primarily|permanently|"
         r"legally|only|already|also|have|has|with|an?|their|primary|permanent|in the (?:us|united states)))*")
_LIVE = (r"(?:resid(?:e|es|ing|ence)|liv(?:e|es|ing)|located|based)"
         r"(?:\s+(?:and|or)\s+(?:plan to\s+)?(?:reside|live|work|residing|living|working|located|based)){0,2}")
#: What may stand between that and the first state of the list: "in one of the following 12 states:", "in any
#: authorized state to include". "Including" is not here: it gives examples, not the whole list.
_TAIL = (r"(?:[\s,:(\[/]+(?:in|within|from|of|only|any|one|either|the|these|those|following|listed|\d+|or|and|"
         r"(?:\w+ )?(?:approved|authorized|eligible)|us states?|states?|locations?|provinces?|jurisdictions?|"
         r"to include|includes?|quebec|ontario|canada|puerto rico|guam))*"
         r"(?:\s+(?:where|in which|under)\s+[^.;:,(]{1,80})?[\s,:(\[]*$")
#: A word in front of the person hired: "full-time salaried employees", never "nurses who support individuals".
_WORDS = (r"(?:(?!(?:who|whose|that|to|for|with|in|from|customers|clients|patients|nurses|(?:support|serv|manag|train|"
          r"lead|coach|recruit|car|help|assist|teach|oversee)(?:e|es|s|ing)?)\b)[\w/'&-]+,?\s+){0,6}?")
_PERSON = rf"{_WORDS}{_WHO}"
#: The person hired and where they live, up to the list; `_PLACED` also takes "workers in the following states".
_LIVING = rf"(?:{_PERSON}{_GLUE}\s+{_LIVE}|{_WORDS}residents)\b{_TAIL}"
_PLACED = rf"(?:{_LIVING}|{_PERSON}\s+in\s+(?:\w+\s+){{0,3}}?following\b{_TAIL})"
_NOW = r"(?:(?:currently|now|only|presently)\s+)*"
_JOB = r"(?:positions?|roles?|jobs?|opportunit(?:y|ies)|openings?|remote (?:work|employment|options?)|remote)"
_REMOTE_WORK = (r"remote (?:work(?:ing|ers?)?|employment|employees?|candidates?|applicants?|positions?|roles?|options?|"
                r"arrangements?|opportunit(?:y|ies))")
#: The sentences that close a job to all but a list of states, each tied from who is hired to where they live.
_CLOSES = tuple(re.compile(x) for x in (
    # "can only hire ...", "is currently able to employ ...", "only considering candidates ..."
    rf"\b(?:can\s+{_NOW}|only\s+{_NOW}|(?:(?:is|are)|'re)\s+(?:\w+\s+){{0,3}}?able to\s+{_NOW})"
    rf"(?:hir(?:e|es|ing)|employ(?:s|ing)?|consider(?:s|ing)?|accept(?:s|ing)?|offer(?:s|ing)? {_REMOTE_WORK} to)\s+"
    rf"(?:applications from\s+)?(?:{_PLACED}|(?:{_PERSON}\s+)?in\b{_TAIL})",
    # "we are hiring candidates residing in ..."
    rf"(?:\b(?:we|is|are)|'re)\s+{_NOW}(?:hir(?:e|ing)|consider(?:ing)?|accept(?:ing)?)\s+"
    rf"(?:applications from\s+)?{_LIVING}",
    # "open to candidates residing in ...", "this position is available to residents of ...", "limited to ..."
    rf"\b(?:open|available)\s+(?:only\s+)?to\s+(?={_WORDS}(?:candidates?|applicants?)\b){_PLACED}",
    rf"\b(?:{_JOB}|we)\b[^.;:]{{0,80}}\b(?:open|available)\s+(?:only\s+)?to\s+{_PLACED}",
    rf"\b(?:limited|restricted)\s+(?:only\s+)?to\s+{_PLACED}",
    # "we support remote work from ...", "offers remote work to residents of ..."
    rf"\b(?:support|offer|allow|permit)(?:s|ing)?\s+{_REMOTE_WORK}\s+(?:only\s+)?(?:from\b{_TAIL}|to\s+{_PLACED})",
    # "a remote position if you live in ..."
    rf"\bremote\b[^.;:]{{0,60}}\bif you(?:'re)?{_GLUE}\s+{_LIVE}\b{_TAIL}",
    # "these roles sit in any of the following states"
    rf"\b{_JOB}\s+(?:(?:can|may|must|will|only)\s+)*(?:sit|be (?:based|located|performed|worked|filled))\s+"
    rf"(?:remotely\s+)?(?:only\s+)?(?:in|from)\s+(?:\w+\s+){{0,3}}?following\b{_TAIL}",
))
#: "must be based in", "must reside", "are required to hold permanent residence in", with who must in front of it: the
#: person the job is for, or nobody named ("Must be based in").
_MUST = re.compile(
    rf"(?P<who>[^.;:,()\n]*?)\b(?:must|needs? to|(?:is |are |be )?required to|ha(?:ve|s) to)\s+"
    rf"(?:(?:currently|physically|permanently|also|only)\s+)*(?:be\s+(?:currently\s+)?(?:an?\s+)?"
    rf"(?:(?:{_LIVE}|residents?)\s+)?(?=in\b|within\b|of\b)|(?:reside|live)\b(?: and work\b)?|"
    rf"work (?:remotely )?(?=from\b)|(?:hold|have|maintain) (?:an? |their )?(?:primary |permanent )*residence\b)"
    rf"\s*(?:in|within|of|from)?\b{_TAIL}")
_MUST_WHO = re.compile(rf"(?:^|\b(?:{_WHO}|and|but|or|also|{_JOB}|incumbents?|contractors?|hires?|manager|director|"
                       rf"analyst|engineer|specialist|representative|coordinator|developer|advisor))\s*$")
#: A second list in a sentence that already closed the job: "..., and hourly employees who currently reside in".
_AND_LIVING = re.compile(rf"(?:[,;]|\band\b|\bor\b)\s+(?:(?:and|or)\s+)?{_LIVING}")
#: Candidates who may live anywhere are limited by no list that follows.
_ANYWHERE = re.compile(r"\b(?:anywhere|nationwide|regardless|all (?:50 |fifty )?(?:us )?states|any (?:us )?state)\b")
#: "Location: US-Remote (AL, AK, ...)": the posting's own place field names the states.
_LOCATION_FIELD = re.compile(r"\b(?:work )?locations?\s*:\s*(?:(?:us|u\.s\.|usa)[- ])?remote\s*\(\s*$")
_NEGATION = re.compile(r"\b(?:not|never|unable|cannot|can't|can ?not|don't|doesn't|won't|ineligible|unavailable)\b")
_NO = (r"\b(?:not|never|unable to|cannot|can't|can not|don't|doesn't|won't)\s+"
       r"(?:(?:currently|presently|be|able to|in a position to|to|yet)\s+)*")
#: Whom a refusal is of, and where they live: nobody named ("hire in"), or the person a job is for.
_WHOM = (rf"(?:\s+{_PERSON}(?:\s+(?:for (?:this|these|the|our) (?:\w+ )?(?:roles?|positions?|jobs?)|at this time))*"
         rf"(?:{_GLUE}\s+{_LIVE}\b)?)")
#: The sentences that refuse a job to a list of states: the refusal is of hiring, of the person, of the position or of
#: remote work, never of anything else that is "not available in" a state.
_REFUSES = tuple(re.compile(x) for x in (
    # "unable to hire individuals residing in", "not hiring in", "unable to support hiring in"
    rf"{_NO}(?:(?:support )?hir(?:e|ing)|employ(?:ing)?){_WHOM}?\s+(?:in|from|of|within)\b{_TAIL}",
    # "not considering candidates for this role in", "do not accept applications from residents of"
    rf"{_NO}(?:consider|accept)(?:ing)?(?:\s+applications(?: from)?)?{_WHOM}\s+(?:in|from|of|within)\b{_TAIL}",
    rf"{_NO}(?:consider|accept)(?:ing)?\s+applications\s+(?:in|from)\b{_TAIL}",
    # "unable to consider applicants who do not ..., or who live in"
    rf"{_NO}(?:hire|employ|consider|accept)\s+{_PERSON}\s+who\b[^.;]{{0,300}}?\bor who\s+{_LIVE}\s+in\b{_TAIL}",
    # "unable to accommodate remote work from"
    rf"{_NO}(?:support|accommodate|offer|allow|permit)(?:ing)?\s+{_REMOTE_WORK}(?:\s+(?:to|for){_WHOM})?"
    rf"\s+(?:in|from|of|within)\b{_TAIL}",
    # "not eligible for employment in", "not eligible to be performed in"
    rf"(?:{_NO}|\bin)eligible\s+(?:for (?:employment|hire|remote work|(?:this|these) (?:roles?|positions?|jobs?))|"
    rf"to be (?:hired|performed|filled|worked)(?: remotely)?)\s+(?:in|from|within)\b{_TAIL}",
    # "this role is not available to residents of", "remote work is not permitted in"
    rf"\b(?:{_JOB}|applications)[\s,(\u2013-]+(?:(?:is|are|can|may|will|but|currently)\s+)*(?:{_NO}"
    rf"(?:available|open|offered|permitted|eligible|authorized|allowed|accepted|performed|worked|filled)|"
    rf"(?:cannot|can't|can not|may not)\s+be\s+(?:based|located))"
    rf"(?:\s+remotely)?(?:\s+(?:to|for|from){_WHOM})?\s+(?:in|from|of|within)\b{_TAIL}",
    # "you are not eligible for this position if you live in"
    rf"(?:(?:{_NO}|\bin)eligible|{_NO}(?:hire|hired|employ|consider|apply))\b[^.;]{{0,50}}\bif\s+{_WHO}(?:'re)?"
    rf"{_GLUE}\s+{_LIVE}\b{_TAIL}",
))
#: "anywhere in the US except", "in all US states except for": a word of exception straight after where people may be.
_EXCEPT = re.compile(
    r"\b(?:anywhere|nationwide|us|usa|united states|america|country|states?|zip codes?|locations?)[\s,(]*"
    r"\b(?:except(?:\s+for)?|excluding|excluded|other than|not including|with the exception of|aside from|"
    r"apart from|but not)\b(?:\s+the)?(?:\s+following)?(?:\s+states?)?(?:\s+of)?\s*[:,]?\s*$")
_ABOUT_HIRING = re.compile(
    rf"\b(?:hir(?:e|es|ing)|candidates?|applicants?|resid(?:e|ing|ents?)|employs|liv(?:e|ing)|remotely|{_JOB})\b"
    r"(?! (?:employees|workers|teams?|staff)\b)")
#: What an exception by state is often about instead: whom the employer serves and where it trades.
_SERVED = re.compile(
    r"\b(?:customers?|clients?|patients?|(?<!team )members?|clinics?|hospitals?|stores?|territor(?:y|ies)|"
    r"(?:serv|ship|sell|operat|deliver|provid)(?:e|es|s|ing)?)\b")
#: Something other than the job that differs by state: a benefit, a check, a paper asked for.
_BENEFIT = re.compile(
    r"\b(?:benefits?|(?:insurance|programs?)(?= (?:is|are|for)\b)|pto|time off|vacation|holidays?|leave|"
    r"plans?(?! to\b)|overtime|coverage|retirement|401|stipends?|reimburse\w*|perks?|"
    r"relocation|allowances?|sponsorship|visas?|tuition|discounts?|equity|stock|enrol\w*|"
    r"disclos\w*|resumes?|background|drug|screening)\b")
#: Where the clause that holds the list begins.
_CLAUSE = re.compile(r"[.;:\n\u2022*]")
#: A double negative, "only" or "outside of" beside a negation says the opposite of what a list after it seems to
#: ("we cannot hire anyone who does not live in", "we do not hire outside of"): left alone.
_UNSURE = re.compile(r"\b(?:not|never|n't)\s+(?:currently\s+)?(?:reside|live|resident|located|based)|"
                     r"\boutside(?:\s+of)?(?:\s+the)?(?:\s+following)?(?:\s+states?)?\s*[:,]?\s*$|\bonly\b")
#: What a sentence about pay, preference, offices, licences, travel, customers or the law is about: never a limit.
_NOT_A_LIMIT = re.compile(
    r"\$|\b(?:pay|paid|salary|salaries|wages?|compensation|range|ranges|bonus|stipend|prefer\w*|nice to have|"
    r"licen[cs]\w*|certif\w*|offices?|headquarter\w*|campus(?:es)?|travel\w*|fair chance|ordinance|laws?|"
    r"legislation|legal|statut\w*|arrest|conviction\w*|criminal|non-?compete|e-verify|smok\w*|tobacco|"
    r"transparency|e\.g\.|for example)\b", re.IGNORECASE)
#: One state alone is read only after a word of refusal or exception, near it.
_NEAR_NEGATION = re.compile(
    r"\b(?:not|never|unable|cannot|can't|don't|doesn't|won't|ineligible|unavailable|except|excluding|excluded|"
    r"other than|exception)\b", re.IGNORECASE)
_NEAR = 260
#: What ends the words in front of a list: "in", "from", "of", "include", "states", a colon or an open bracket. A list
#: that follows anything else ("visa sponsorship ... H1-B, OPT, or TN") is not of states people live in.
_LEADS_IN = re.compile(r"(?:\b(?:in|from|of|include|including|states|locations|following|where|are|is|within|"
                       r"except|excluding|than|provinces)\b|[:(,])\s*$")
_ENDS = re.compile(r"[.!?](?:\s|$)|\n\s*\n")
#: A figure of money straight after a list ("Based in Texas, Ohio: $100,000", "(CA, NY) $185,000"): a pay band by state.
_PAY_AFTER = re.compile(r"^[\s:)(\-\u2013\u2014]*[$\u20ac\u00a3]")


@dataclass(frozen=True)
class StateLimit:
    """One list of states a posting names: how it limits (`ONLY`: it hires in these; `NOT`: it does not hire in
    these), their codes and the list as the posting writes it."""

    kind: str
    codes: frozenset[str]
    listed: str


def _normal(text: str) -> str:
    """The text with "Washington, D.C." and "D.C." as the District of Columbia and "U.S." as US, so neither ends a
    sentence or reads as the state of Washington."""
    if "Washington" in text or "D.C" in text:
        text = _DC.sub("District of Columbia", text)
    return _US.sub("US", text) if "U.S." in text else text


def _tokens(text: str) -> list[tuple[int, int, str, str, bool]]:
    """Every state the text names, as (start, end, code, the words as written, whether it is a code): a name written
    with a capital, a two-letter code in capitals."""
    found = []
    for m in _TOKEN.finditer(text):
        word = m.group(0)
        if m.group("code"):
            if word in _CODES and text[m.start() - 1:m.start()] not in ("'", "."):
                found.append((m.start(), m.end(), word, word, True))
        else:
            found.append((m.start(), m.end(), _CODE_OF[word.lower()], word, False))
    return found


def _runs(text: str) -> list[list[tuple[int, int, str, str, bool]]]:
    """The lists of states in the text: states written one after another with only punctuation, bullets and the words
    that join them between. A code that is also a word counts only with a comma or line break beside it."""
    out: list[list] = []
    cur: list = []
    for tok in _tokens(text):
        gap = text[cur[-1][1]:tok[0]] if cur else ""
        if cur and tok[0] - cur[-1][1] <= _LONGEST_GAP and _JOIN.match(gap):
            cur.append(tok)
        else:
            if cur:
                out.append(cur)
            cur = [tok]
    if cur:
        out.append(cur)
    runs = []
    for run in out:
        kept = []
        for i, tok in enumerate(run):
            if tok[4] and tok[2] in _WORD_CODES:
                before = text[run[i - 1][1]:tok[0]] if i else ""
                after = text[tok[1]:run[i + 1][0]] if i + 1 < len(run) else ""
                if not (re.search(r"[,;\n]", before) or re.search(r"[,;\n]", after)):
                    continue
            kept.append(tok)
        if kept:
            runs.append(kept)
    return runs


def _sentence_start(text: str, at: int) -> int:
    """Where the sentence that holds `at` begins (no further back than `_CONTEXT`)."""
    low = max(0, at - _CONTEXT)
    start = low
    # the bullet or colon that leads straight into the list is no boundary of the sentence that introduces it
    at = len(text[:at].rstrip(" \t\n\u2022*-:,("))
    for m in _SENTENCE.finditer(text, low, at):
        start = m.end()
    return start


def _kind_of(before: str, after: str) -> str | None:
    """What the words in front of a list (`before`, its sentence so far) and after it (`after`, the rest of the
    sentence) make of it: `ONLY`, `NOT`, or None when it is no limit or cannot be told."""
    lowered = before.lower().replace("\u2019", "'").rstrip(" \t\n\u2022*-")
    line = lowered.rsplit("\n", 1)[-1]  # a heading on the line above is no part of what the sentence says
    if _NOT_A_LIMIT.search(line) or _PAY_AFTER.match(after) or not _LEADS_IN.search(lowered):
        return None
    if _LOCATION_FIELD.search(lowered):
        return ONLY
    clause = _CLAUSE.split(lowered.rstrip(" \t\n:(,"))[-1]
    if _BENEFIT.search(clause):
        return None
    if _EXCEPT.search(lowered):
        about = _ABOUT_HIRING.search(clause) and not _SERVED.search(clause) and not _NEGATION.search(clause)
        return NOT if about else None
    if _NEGATION.search(lowered):
        refuses = any(x.search(lowered) for x in _REFUSES) and not _UNSURE.search(lowered)
        return NOT if refuses else None
    if _ANYWHERE.search(line):
        return None
    if any(x.search(lowered) for x in _CLOSES):
        return ONLY
    must = _MUST.search(lowered)
    if must and _MUST_WHO.search(must["who"]) and not _SERVED.search(must["who"]):
        return ONLY
    return None


def _read(text: str) -> list[tuple[int, int, str, list]]:
    """Each list of states the text limits hiring by, as (where its sentence starts, where its first state is, its kind,
    its states as `_tokens` gives them), the lists of one sentence and kind joined, in the normalised text."""
    groups: dict[tuple[int, str, int], tuple[int, list]] = {}
    for run in _runs(text):
        if len(run) == 1 and not _NEAR_NEGATION.search(text, max(0, run[0][0] - _NEAR), run[0][0]):
            continue  # one state can only be an exclusion, which a word of refusal or exception stands before
        start = _sentence_start(text, run[0][0])
        end = _ENDS.search(text, run[-1][1])
        before = text[start:run[0][0]]
        kind = _kind_of(before, text[run[-1][1]:end.start() if end else len(text)])
        if kind is None and (start, ONLY, start) in groups and (
                re.search(r"[,;]\s*$", before) or _AND_LIVING.search(before.lower())):
            kind = ONLY  # the same list again after a remark in brackets ("CA (exempt only), CO, CT"), or a second one
        if kind is None or (kind == ONLY and len({tok[2] for tok in run}) < 2):
            continue
        # a closed list of one sentence is one list, whatever it is split by; each exclusion is a list of its own
        at, tokens = groups.setdefault((start, kind, start if kind == ONLY else run[0][0]), (run[0][0], []))
        tokens.extend(run)
    return [(start, at, kind, tokens) for (start, kind, _), (at, tokens) in groups.items()]


#: What `limits_in` found, by the text's length and hash (never the text, which is large): the gate asks again of the
#: same copy every time a role is judged, and the answer for a text never changes.
_KNOWN: dict[tuple[int, int], tuple[StateLimit, ...]] = {}
_KNOWN_MOST = 20_000


def limits_in(text: str | None) -> tuple[StateLimit, ...]:
    """The lists of states a posting's text limits hiring by (see the module). None or empty: none."""
    if not text:
        return ()
    key = (len(text), hash(text))
    if (known := _KNOWN.get(key)) is None:
        if len(_KNOWN) >= _KNOWN_MOST:
            _KNOWN.clear()
        known = _KNOWN[key] = _limits_of(text)
    return known


def _limits_of(text: str) -> tuple[StateLimit, ...]:
    found = []
    for _, _, kind, tokens in _read(_normal(text)):
        seen: dict[str, str] = {}
        for _, _, code, words, _ in tokens:
            seen.setdefault(code, words)
        if len(seen) < (MIN_CLOSED if kind == ONLY else 1) or (kind == NOT and len(seen) < 2 and len(tokens) == 1
                                                              and tokens[0][4]):
            continue  # a closed list of one or two states, or a lone code, is more often a town's or a visa's
        limit = StateLimit(kind, frozenset(seen), ", ".join(seen.values()))
        if limit not in found:
            found.append(limit)
    return tuple(found)


def home_state(place: str | None) -> str | None:
    """The code of the state a place is written with ("Madison, WI", "Madison, Wisconsin"): the last state it names,
    since a town can share a state's name ("Indiana, PA"). None when it names no state."""
    named = _tokens(_normal(place or ""))
    return named[-1][2] if named else None


def name_of(code: str) -> str:
    """A state's name, for a sentence."""
    return _NAME_OF.get(code, code)


def shut_out(limits: tuple[StateLimit, ...], code: str | None) -> str | None:
    """Why a posting with these limits is closed to a person living in the state `code`, in plain words with the states
    as the posting lists them, or None when it is not: a closed list that has no list with the state on it, or an
    exclusion that every list holds the state in. With no state (or no limit) nothing is shut out."""
    if not code:
        return None
    closed = [x for x in limits if x.kind == ONLY]
    if closed and not any(code in x.codes for x in closed):
        return (f"remote only for people living in {'; or '.join(x.listed for x in closed)}; "
                f"{name_of(code)} is not listed")
    barred = [x for x in limits if x.kind == NOT]
    if barred and all(code in x.codes for x in barred):
        return (f"not open to people living in {'; '.join(x.listed for x in barred)}; "
                f"{name_of(code)} is one of them")
    return None
