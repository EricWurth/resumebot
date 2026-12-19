"""The lines of a posting's requirement sections, cut by code (docs/PRD.md 26.12): one line for each non-blank line of
the posting's text under a requirement heading, verbatim and in order, numbered from 1 across the whole posting. The
analyst grades every one (`analysis.py`); it picks, merges and rewords none. Pure: the same text gives the same lines.

A part is `required` (Requirements, Qualifications, Education, Experience, Skills, Must-haves...) or `preferred`
(Preferred, Nice to have, Bonus...). A heading is never a line. Each line is kept in the shape of the structured
record's items (`{n, text, quote}`, with `part`), the quote being the line itself. A line that says of itself that it
is optional ("(preferred)", "MBA strongly preferred", "a plus", "nice to have") is a preferred line wherever it stands.
An item is read as an item: a bulleted label ("Expand Your Skills: ...") is never a heading, and the closing
equal-opportunity text and the sections that describe the job rather than ask for anything (what success looks like,
the career framework) end a part. The bullets a posting lists as its duties (its plain lines, when it has no bullet)
are no requirement line: `duty_bullets` finds them, so that an analysis that grades none can be refused. Nothing here
names a person, an employer or a term of anyone's search."""

import re
from dataclasses import dataclass

REQUIRED, PREFERRED = "required", "preferred"
#: The class of a line that can't be measured from a resume: in no count, earned or possible (docs/PRD.md 26.12).
NOT_MEASURABLE = "N"
PARTS = (REQUIRED, PREFERRED)

_BULLET = re.compile(r"^[-•*·▪‣◦–]\s*")
#: An apostrophe, a curly one, or the mark a bad decoding leaves in its place.
_AP = r"[^\w\s]?"
_PREFERRED = re.compile(
    r"preferred|nice[- ]to[- ]haves?|bonus|a plus|desired|set you apart|stand out|ways to stand|ideally|great if", re.I)
#: "We prefer", alone or after a requirement word ("Qualifications We Prefer"), is a preferred heading. Never searched
#: in a longer phrase: "The skills we prefer you have" leads the list the employer asks for.
_WE_PREFER = re.compile(r"^(?:(?:qualifications|skills|experience|requirements)\s+)?we prefer$", re.I)
#: The words of `_REQUIRED` that also name benefits, notices and the labels of items ("Expand your skills", "Minimum
#: age", "Travel required"): a phrase with only these in it is a heading when it is a known heading or stands alone.
_WEAK_REQUIRED = r"skills|basic|minimum|required"
_STRONG_REQUIRED = (
    rf"qualif|requirement|must[- ]haves?|need to see|what you(?: will|{_AP}ll|{_AP}d| would)? need|"
    rf"what you(?: will|{_AP}ll) have|what you{_AP}ve done|what we need|"
    rf"what (?:we|you){_AP}?(?:re| are) looking for|your expertise|describes? you|who you are|"
    rf"who we{_AP}?(?:re| are) looking for|look for|"
    rf"you(?:{_AP}ll| will)? bring|about you|ideal candidate|your background|what you have|"
    r"you have")
_REQUIRED = re.compile(rf"{_STRONG_REQUIRED}|{_WEAK_REQUIRED}", re.I)
_STRONG = re.compile(_STRONG_REQUIRED, re.I)
#: Sub-headings of a requirement part: they keep the part they sit in, or are required when they sit in none.
_SUB = re.compile(r"^(?:education|experience|certifications?|credentials?|licen[sc]es?)\b", re.I)
#: One of a few words, which is dropped from a line it opens ("Education: A degree"). A longer one with words after its
#: colon ("Experience with data platforms: A, B") is an item that keeps its label (`_is_long_sub_label`).
_SUB_SHORT = re.compile(
    r"^(?:education|experience|certifications?|credentials?|licen[sc]es?)\b"
    r"(?!\s+(?:with|in|of|using|as|on|for|at|to|from|by|managing|building|working|leading|coordinating)\b)"
    r"(?:[\s/&,-]+\w+){0,2}$", re.I)
#: A summary of the position ("Position Summary", "Role Overview", "Job Purpose"): it describes the job, asks nothing,
#: closes any requirement part and never opens one; its bullets are the duties.
_SUMMARY_WORDS = r"(?:position|role|job)\s+(?:summary|overview|purpose)"
#: Headings of any other part, tested before the requirement words ("Physical Job Requirements" ends a part).
_OTHER_FIRST = re.compile(
    rf"^(?:about\b(?!\s+you\b)|{_SUMMARY_WORDS}\b|physical\b|pay\b|compensation\b|salary\b|base salary\b|"
    r"benefits?\b|perks\b|why\b|how to apply\b|"
    r"equal opportunity\b|privacy\b|applicant privacy\b|compliance\b|working time\b|location\b|our\b|zone \d|"
    rf"general information\b|what we offer\b|what you(?:{_AP}ll| will) (?:gain|get|receive)\b|"
    r"career (?:framework|level|band)\b|core values\b|values framework\b|"
    r"what (?:does )?success looks? like\b|success in (?:this|the) role\b|measures of success\b)", re.I)
#: The rest: they end a part when nothing above made them a requirement heading.
_OTHER = re.compile(
    r"^(?:the role\b|role\b|job (?:summary|title|description|details)\b|summary\b|overview\b|"
    rf"(?:key |main |core |supervisory )?responsibilit|duties\b|what you{_AP}ll (?:be )?do|what you will (?:be )?do|"
    rf"what you{_AP}ll be doing|in this role\b|the impact\b|who we are\b|the team\b|seniority level\b|"
    r"employment type\b|industries\b|job function\b|impact\b)", re.I)
_MODS = r"(?:(?:minimum|basic|required|preferred|key|core|technical|desired|additional|bonus)\s+){0,2}"
#: What may follow a requirement heading's word after a slash, a comma or an "and", in the closed list of words a
#: heading uses ("Preferred Skills/Experience", "Nice-to-Haves / Strong Pluses", "Qualifications, Capabilities, and
#: Skills"); never any other word, so "Experience, Python, Java" is a line.
_HEADWORD = (r"(?:(?:strong )?pluses|skills?|experience|qualifications?|capabilit(?:y|ies)|abilities|knowledge|"
             r"requirements?|education|competenc(?:y|ies)|certifications?|licen[sc]es?|credentials?|expertise|"
             r"background|attributes|traits|strengths)")
_JOIN = r"(?:\s*[/,]\s*|,?\s+(?:and|&)\s+)"
#: A heading alone on its line, with no colon: only these exact phrases, so "Experience with SQL" is a line.
_BARE_HEADING = re.compile(
    rf"^{_MODS}(?:qualifications?|requirements?|skills|education|experience|must[- ]haves?|nice[- ]to[- ]haves?|"
    rf"we prefer|qualifications we prefer|knowledge{_JOIN}skills(?:{_JOIN}abilities)?|"
    r"(?:position |job )?description\s*(?:and|&)\s*requirements|"
    rf"bonus(?: points)?|what you{_AP}ll bring|who you are|required|preferred|minimum|basic|what we need to see|"
    rf"what you(?:(?: will|{_AP}ll|{_AP}d| would) need(?: to [\w ]{{1,25}})?| need)|what you(?: will|{_AP}ll) have|"
    rf"what you{_AP}ve done|here{_AP}s what you need|what we need|what we look for|"
    rf"what (?:we|you){_AP}?(?:re| are) looking for|who we{_AP}?(?:re| are) looking for|what you have|"
    rf"what you(?: will|{_AP}ll)? bring(?: to [\w ]{{1,25}})?|this (?:might|may|could) describe you|"
    r"your expertise|what will set you apart|"
    r"ways to stand out(?: from the crowd)?|job requirements|ideal candidate|about you|your background)"
    rf"(?:{_JOIN}{_HEADWORD}){{0,3}}(?:\s+(?:and|&)\s+\w+)?$"
    rf"|^(?:{_SUMMARY_WORDS}|about (?:the (?:company|role|job|team)|us|you|this role|\w+(?: \w+)?)|(?:the )?role|"
    r"job (?:summary|title|description)|summary|overview|(?:key |main |core )?responsibilities|duties|"
    r"supervisory responsibilit(?:y|ies)|"
    rf"what you{_AP}ll (?:be )?do(?:ing)?|what you will (?:be )?do(?:ing)?|what you(?:{_AP}ll| will) be doing|"
    rf"in this role,? you will|the impact you(?: will|{_AP}ll) have|benefits|perks|what we offer(?: you)?|"
    r"compensation(?: and benefits)?|pay|salary|base salary range|pay (?:range )?transparency[\w ,]*|"
    r"zone \d pay range|physical (?:job )?(?:demands|requirements)|compliance|general information|"
    r"applicant privacy notice|working time|location|job details|join us on|download our app|"
    rf"why (?:join us|you{_AP}ll love it|[\w ]{{1,25}}\??)|how to apply|our (?:culture|values|mission)[\w ]*|"
    r"equal opportunity(?: employer)?|who we are|the team|seniority level|employment type|industries|job function|"
    r"career (?:framework|level|band)|(?:core )?values(?: framework)?|"
    rf"what you(?: will|{_AP}ll) (?:gain|get|receive)(?: [\w ]{{1,25}})?)$",
    re.I)
#: A line of the boilerplate that closes a posting (equal opportunity, the salary notice): ends a part, is no line.
_BOILERPLATE = re.compile(
    r"equal opportunit|equal employment|\beoe\b|affirmative action|does not discriminate|base salary range|"
    r"minimum gross base salary|salary range for|pay range for|reasonable accommodation|protected veteran|"
    r"without regard to (?:race|colou?r|sex|gender|religion)|regardless of (?:race|colou?r|gender|sex|religion)|"
    r"(?:tobacco|smoke|nicotine)[- ]free|drug[- ]free (?:workplace|environment|campus)", re.I)
#: A heading of what success looks like in the role, alone on its line: a picture of the first year, nothing asked.
_SUCCESS = re.compile(
    r"^(?:what (?:does )?success looks? like(?: (?:in|for) (?:this|the) (?:role|position|job))?|"
    r"success in (?:this|the) role|measures of success|how we measure success)\s*[?:]?$", re.I)
#: An item that says of itself that it is optional: "(preferred)", "MBA strongly preferred", "Python is a plus",
#: "nice to have". Only the item's own mark: "preferred" before a noun ("the client's preferred tools") is not one.
_BRACKETED_MARK = r"\(\s*(?:strongly |highly )?(?:preferred|a plus|nice[- ]to[- ]have)\s*\)"
_ITEM_PREFERRED = re.compile(
    rf"{_BRACKETED_MARK}"
    r"|\b(?:is|are|be|being)\s+(?:(?:strongly|highly|also|very|definitely|generally)\s+)?preferred\b"
    r"|\bpreferred,?\s+(?:but\s+)?(?:is\s+)?not\b"
    r"|\bpreferred[\s.,:!]*$"
    r"|\ba (?:big |huge |definite )?plus\b"
    r"|\bnice[- ]to[- ]haves?\b", re.I)
#: What makes such a line a mixed one that stays required: it also asks for something ("degree required; master's
#: preferred", "minimum five years, ten preferred"), or it has a second clause that may hold the required half.
_ITEM_ASKS = re.compile(
    r"(?<!not )(?<!not strictly )(?<!n't )(?<!n’t )\brequired\b|\brequires?\b|\bmust\b|\bminimum\b|;", re.I)
#: A second sentence is one too ("Bachelor's degree in business. Master's degree preferred."), and so is a mark inside a
#: bracket that holds more than the mark ("Python (C++ is a plus)").
_SENTENCE_BREAK = re.compile(r"[.!?]\s+(?=[A-Z0-9(\"'“‘])")
_BRACKET_WITH_WORDS = re.compile(rf"(?!{_BRACKETED_MARK})\([^()]*\)", re.I)
_HAS_BRACKETED_MARK = re.compile(_BRACKETED_MARK, re.I)
_TITLE_WORD = r"(?:[A-Z][^\s]*|and|or|of|the|for|&)"
#: A line of a few Title Case words that ends in a requirement word ("Required Job Qualifications"), or in a bracket
#: that says so ("Must-Have Pantry Staples (Minimum Qualifications)"), with no bullet: a heading.
_TITLED = re.compile(
    rf"^{_TITLE_WORD}(?:\s+{_TITLE_WORD}){{0,5}}\s+(?i:qualifications?|requirements?|skills)$"
    r"|^[^()]{1,50}\((?i:minimum|preferred|required|basic|desired)[^()]{0,30}\)$")
#: A few Title Case words and then the mark alone ("Certifications (Preferred)", "Domain Knowledge (Preferred)"): that
#: heads a list, where "Asset management experience (preferred)" is an item of one.
_TITLED_MARK = re.compile(rf"^(?:\d+[.)]\s*)?{_TITLE_WORD}(?:\s+{_TITLE_WORD}){{0,5}}\s*(?i:{_BRACKETED_MARK})$")
#: A heading that names what the candidate can do by a capability word: "Expected Capabilities", "Core Competencies",
#: "Technical Proficiencies", "Expected Capabilities & Tooling Fluency", or "Competencies" alone. The word is never
#: taken inside a longer phrase, and only a modifier that asks something of the candidate may stand before it, so "Our
#: capabilities", "Platform Capabilities" and "Proficiency in Python" are not headings. Tested with nothing after the
#: colon (`_kind` `alone`): "Technical Proficiency: Comfort with VoIP" is an item and keeps its label.
_CAPABILITY_WORD = r"(?:capabilit(?:y|ies)|competenc(?:y|ies)|proficienc(?:y|ies)|fluency)"
_CAPABILITY = re.compile(
    r"^(?:competencies|(?:(?:expected|required|preferred|desired|key|core|technical)\s+)"
    rf"{{1,2}}{_CAPABILITY_WORD})(?:\s+(?:and|&)\s+(?:[\w-]+\s+){{0,2}}{_CAPABILITY_WORD})?$", re.I)
#: What closes a posting, which a part opened by a capability heading also ends at (a part opened by any other heading
#: is cut as it always was). A competencies list sits last in many postings, or ahead of parts the splitter has no
#: heading for, and what follows it is no requirement: pay and travel notices, ad tags, recruiter notices, the
#: location list, the success, duty and summary headings. Only forms the log shows after such a list. The ones that
#: stand at the start of a line are tested there, so "Time management" and "Pay attention to detail" stay lines.
_CAPABILITY_END = re.compile(
    r"compensation range|on-target earnings|recruitment scams?|unsolicited (?:employment )?offers|"
    r"^(?:#[a-z]|apply (?:now|here)\b|note to third[- ]party recruiters|(?:time|job) type\b|"
    r"posting (?:start|end) date\b|travel (?:required|percentage)\b|"
    r"success (?:measures|in (?:this|the) role)\b|what success looks like\b|measures of success\b|"
    r"anticipated weekly hours\b|essential (?:duties|functions)\b|"
    r"job role summary\b|other (?:duties|information)\b|additional locations\b|what we bring\b|"
    r"our approach to compensation\b|"
    r"(?:[\w ,]{1,30} )?pay ranges?\s*:?$)", re.I)
#: The heading-like lines that close a requirement part of any kind, found by the audit of 2026-12 in the lines of
#: stored requirements: an ad tag, a notice of how to apply, the posting's meta lines, a pay-range heading and the
#: bare headings of pay, benefits, work conditions and the first months. Only the line's own shape, short and with no
#: closing stop, so a sentence that holds "compensation range" or "apply now" is a line as before. A later heading of
#: a requirement part opens a part again.
_PART_END = re.compile(
    r"^(?:#[a-z]|(?:apply (?:now|here)\b|note to third[- ]party recruiters|(?:time|job) type\b|"
    r"posting (?:start|end) date\b|(?:anticipated|scheduled) weekly hours\b|"
    r"additional locations\b|job role summary\b|what we bring\b|success measures\b|measures of success\b)"
    r"[^.]{0,60}$)", re.I)
#: A closing heading alone on its line (nothing after its colon): `_kind` ends the part at it.
_END_BARE = re.compile(
    rf"^(?:(?:[\w ,]{{1,30}} )?pay ranges?|(?:base |target |posted |annual base )?(?:salary|pay)(?: range)?|"
    r"(?:our )?(?:total rewards|benefits|company benefits|perks)(?: (?:and|&) (?:perks|benefits))?|"
    r"company overview|"
    r"our commitment(?: to [\w ]{1,40})?|"
    rf"how we{_AP}ll take care of you|"
    r"(?:in )?(?:your|the) first (?:\d+ days|year|\d+ months?|month)|first \d+ days|\d+[- ]day plan)$", re.I)
_PHRASE = re.compile(r"^([^:\n]{1,60}?)\s*:\s*")
#: A line wrapped in quotes, straight or curly, alone on its line ("I am the person Acme is looking for."): a posting
#: that titles its parts by statements.
_QUOTED = re.compile(r"^[\"“”‘’'«»]\s*(.+?)\s*[\"“”‘’'«»]$")
#: A short lead-in sentence that says what comes under it is who the employer wants: it ends in "looking for" ("The
#: person we're looking for", "What we're looking for in you"). Never one that opens with "if", "not" or "when".
_LOOKING_FOR = re.compile(
    r"\blooking for(?: (?:in|on|from) (?:you|a candidate|an ideal candidate|this role|the role|your resume|"
    r"your background)| you to bring)?$", re.I)
#: "...you must have", "...you'll also have", "It would be great if you had": what the candidate has.
_YOU_HAVE = re.compile(rf"\byou(?: must| should| will|{_AP}ll|{_AP}ve)?(?: also)? (?:have|bring|had)$", re.I)
#: A line that starts so is a sentence about something else ("If this is not what you're looking for").
_NOT_A_LEAD_IN = re.compile(r"(?:if|not|when|unless)\b", re.I)
#: "You are", "You have" and the like, alone or with "someone who": a lead-in to a list of what the candidate is or has.
#: Only the whole line, so "You are responsible for the team" is a line.
_YOU_ARE = re.compile(
    rf"^you(?:{_AP}re| are| have|{_AP}ve| will have|{_AP}ll have| will bring|{_AP}ll bring| bring)"
    r"(?: (?:someone|a person|the person|the one|a candidate|an individual)(?: (?:who|that))?)?$", re.I)
#: A markdown heading ("## What We Look For in a Candidate").
_MARKDOWN = re.compile(r"^#{1,6}\s+(.+?)\s*#*$")
#: A lead-in or quoted line is a heading only while it is about this short.
_LEAD_IN_WORDS = 12
#: The heading of the part that lists what the job does, alone on its line ("Responsibilities", "Key Responsibilities",
#: "Essential Duties and Responsibilities", "What you'll do"): the bullets under it are the posting's duties.
_DUTY_WORD = r"(?:responsibilit(?:y|ies)|duties)"
_DUTY_MODS = (r"(?:your|the|key|main|core|primary|principal|essential|major|job|roles?|position|supervisory|"
              r"management|specific|technical)")
#: Also the other ways the audit of 2026-12 found postings head their duties: "Responsibilities include:", "Roles and
#: Responsibilities", "Essential Functions", "What will you do in this role?", "What you'll own", "A Typical Day", "A
#: Day in the Life", with a closing bracket ("What You'll Do (Role Expectations)") or a dash tail allowed.
_DUTIES_HEADING = re.compile(
    rf"^(?:(?:{_DUTY_MODS}\s+){{0,3}}{_DUTY_WORD}(?:\s*(?:and|&|/)\s*{_DUTY_WORD})?"
    r"(?:\s+include(?:,?\s+but (?:are )?not limited to)?)?(?:\s*[–—-]\s*what you(?: will|'ll|’ll) be doing)?|"
    rf"roles?\s+(?:and|&)\s+(?:key\s+|core\s+)?{_DUTY_WORD}|"
    rf"{_SUMMARY_WORDS}(?:\s+(?:and|&)\s+(?:key |core )?{_DUTY_WORD})?|"
    r"essential functions(?:\s+(?:and|&|of)\s+(?:the\s+)?(?:job\s+)?(?:responsibilit(?:y|ies)|duties|job))?|"
    rf"what you(?: will|{_AP}ll)(?: be)? (?:do(?:ing)?|own|responsible for)"
    rf"(?:\s+(?:at|here|for|in)\s+[\w&' .’-]{{1,30}})?|"
    r"what will you (?:be )?do(?:ing)?(?: in this role)?|what your responsibilities will be|"
    rf"(?:a typical day|(?:a )?day in the life|(?:your|the) day[- ]to[- ]day)|in this role,? you(?: will|{_AP}ll))"
    r"(?:\s*\([^()]{1,40}\))?\s*[?:]?$", re.I)
#: The headings of that list that a posting also prints over its qualifications ("Roles Responsibilities"): the bullets
#: under one say which it is (`_heads_qualification_bullets`).
_ROLES_HEADING = re.compile(rf"^(?:roles\s+|roles?\s+(?:and|&)\s+(?:key\s+|core\s+)?){_DUTY_WORD}$", re.I)
#: A duty bullet that is the catch-all every posting ends its duties with, which the analyst leaves out ("Other duties
#: as assigned", "Perform additional duties as required").
_CATCH_ALL_DUTY = re.compile(
    r"\bother (?:[\w-]+ )?duties\b|\bduties as (?:assigned|required|needed)\b|\badditional duties\b", re.I)


@dataclass(frozen=True)
class Line:
    n: int
    part: str
    text: str


@dataclass(frozen=True)
class DutyBullet:
    heading: str  # the duties heading the bullet stands under, as the posting writes it
    text: str


def _is_capability(heading: str) -> bool:
    return _CAPABILITY.match(heading.strip()) is not None


def _kind(phrase: str, current: str | None, capability: bool = False, *,
          alone: bool = True) -> tuple[bool, str | None, bool]:
    """`(a known heading, the part it opens, whether a capability heading opened it)`; `capability` says whether one
    opened the part `current`, which a sub-heading or a heading that is not known leaves as it is. A heading that is
    not known is not a heading here. `alone` is False for a phrase with its line after it ("Technical Proficiency:
    Comfort with VoIP systems"): the capability headings below are then the label of an item, not a heading, so the
    line keeps its label."""
    if _OTHER_FIRST.match(phrase) and not _PREFERRED.search(phrase):
        return True, None, False
    if alone and _END_BARE.match(phrase.strip()):
        return True, None, False
    if _WE_PREFER.match(phrase.strip()):
        return True, PREFERRED, False
    if _PREFERRED.search(phrase):
        return True, PREFERRED, _is_capability(phrase)
    if _REQUIRED.search(phrase) or (alone and _is_capability(phrase)):
        return True, REQUIRED, _is_capability(phrase)
    if _SUB.match(phrase):
        return True, current or REQUIRED, capability and current is not None
    if _OTHER.match(phrase):
        return True, None, False
    return False, current, capability


def _unquoted(text: str) -> str | None:
    """A whole line in quotes, without them and without its closing stop; None when the line is not one."""
    m = _QUOTED.match(text)
    return m.group(1).strip().rstrip(".:!").strip() if m else None


def _lead_in(text: str) -> str | None:
    """The part a short line opens when, less any closing stop, it is a lead-in to what the employer wants of the
    candidate (preferred when it says "ideally" or "great if", else required); None when it is not one."""
    text = text.strip().rstrip(".:!").strip()
    marked = re.sub(r"\s*\((?:required|preferred|minimum|a must)\)$", "", text, flags=re.I)
    if marked != text and (opened := _lead_in(marked)) is not None:
        return PREFERRED if re.search(r"\(preferred\)$", text, re.I) else opened
    if not 0 < len(text.split()) <= _LEAD_IN_WORDS or _NOT_A_LEAD_IN.match(text):
        return None
    if (_OTHER_FIRST.match(text) or _OTHER.match(text)) and not _PREFERRED.search(text):  # "The impact you will have"
        return None
    if not (_LOOKING_FOR.search(text) or _YOU_ARE.match(text) or _YOU_HAVE.search(text)):
        return None
    return PREFERRED if _PREFERRED.search(text) else REQUIRED


def _is_bare_heading(text: str) -> bool:
    text = text.strip()
    return len(text.split()) <= 7 and (
        _BARE_HEADING.match(text) or _CAPABILITY.match(text) or _END_BARE.match(text)) is not None


def _is_item_label(phrase: str) -> bool:
    """Whether a phrase that matches `_REQUIRED` only by a weak word ("Expand Your Skills", "Strong analysis and
    process management skills", "Minimum age") and is no known heading is the label of an item when its line follows
    it. A heading that names a requirement part by a strong word ("Qualifications", "What you need"), an exact heading
    ("Technical Skills") and a phrase that opens another part are never labels."""
    phrase = re.sub(r"^\W+", "", phrase)  # a bullet mark the bullet list does not know ("●")
    return (_REQUIRED.search(phrase) is not None and _STRONG.search(phrase) is None
            and _PREFERRED.search(phrase) is None and _OTHER_FIRST.match(phrase) is None
            and not _is_bare_heading(phrase))


def _is_long_sub_label(phrase: str) -> bool:
    """Whether a phrase with words after its colon is a sub-heading only by its first word ("Experience with data
    platforms", "Education, Training and Work Experience"): the label of an item. It opens the part a sub-heading
    opens, and the line is kept whole."""
    return (_SUB.match(phrase) is not None and _SUB_SHORT.match(phrase) is None
            and _PREFERRED.search(phrase) is None and _REQUIRED.search(phrase) is None)


#: The dress of a heading: markdown stars and underscores, rules, a trailing colon or dash, and a separator that puts a
#: section label after another label ("Role | Requirements", "Job Description - Qualifications"). Only the part after
#: the last separator is read as the heading. Two trailing dots or more are dress ("Who You Are..."); one full stop ends
#: a sentence, so "Strong SQL skills." and the last word of a wrapped line ("requirements.") are no heading.
_HEADING_MARKUP = re.compile(r"^[\s*_~=#>|\-–—•·]+|(?:[\s*_~=#>|:\-–—•·…]|\.{2,}(?!\.))+$")
_HEADING_SEPARATOR = re.compile(r"\s*\|\s*|\s+[–—-]\s+")
#: A bracket at the end of a heading that names the part ("What you'll need to thrive (Requirements)"): the bracket's
#: word is the heading. A bracket that is only a mark ("Certifications (Preferred)") is no such name.
_PAREN_HEAD = re.compile(
    r"\(\s*((?:(?:minimum|basic|required|preferred|key|core)\s+)?(?:requirements?|qualifications?|must[- ]haves?|"
    r"responsibilit(?:y|ies)|duties))\s*\)\s*:*$", re.I)
#: Words of an item in front of a separator ("7 years project management - Preferred"): that line is an item with its
#: own mark, so the mark after the dash is no heading.
_ITEM_WORDS = re.compile(r"\b(?:experience|knowledge|degree|proficiency|certifications?|skills?|years?)\b", re.I)
#: A heading is about this short, once its dress is off.
_HEADING_WORDS = 7


def _normalised_heading(line: str) -> str | None:
    """The heading a dressed-up line is ("**REQUIREMENTS**", "Role | Requirements", "Requirements —"), or None when
    the line is not one or is already plain (so nothing the plain readings cut changes). It is a heading only when it
    is one of the exact heading phrases or a Title Case line ending in a requirement word."""
    plain = line.strip()
    if len(plain.split()) > _HEADING_WORDS + 3:
        return None
    if (paren := _PAREN_HEAD.search(plain)) is not None and len(plain[:paren.start()].split()) <= _HEADING_WORDS:
        return paren.group(1)
    parts = [_HEADING_MARKUP.sub("", part) for part in _HEADING_SEPARATOR.split(_HEADING_MARKUP.sub("", plain))]
    if len(parts) > 1 and "|" not in plain and any(_is_item_before_a_separator(x) for x in parts[:-1]):
        return None
    norm = next((part for part in reversed(parts) if part), "")
    if not norm or norm == plain.rstrip(":").strip() or len(norm.split()) > _HEADING_WORDS:
        return None
    cased = norm.title() if norm.isupper() or norm.islower() else norm
    return norm if _is_bare_heading(norm) or _TITLED.match(cased) else None


def _is_item_before_a_separator(words: str) -> bool:
    """Whether what stands before a dash or a bar is an item ("7 years project management") and not a section label
    ("Role", "Job Description", "Technical Skills")."""
    words = words.strip()
    if not words or _is_bare_heading(words) or _TITLED.match(words):
        return False
    return len(words.split()) > _HEADING_WORDS or any(c.isdigit() for c in words) or (
        len(words.split()) > 1 and _ITEM_WORDS.search(words) is not None)


#: What a qualification bullet holds ("5+ years of", "Bachelor's degree", "Proficiency in", "Strong ...").
_QUAL_LIKE = re.compile(
    r"\b(?:\d+\+?\s*(?:-\s*\d+\s*)?years?\b|years? of\b|bachelor|master\W?s\b|degree\b|ph\.?d\b|certifi|licen[sc]e"
    r"|proficien|experience (?:with|in|of|using)\b|knowledge of\b|ability to\b|strong\b|skilled\b|familiarity\b|"
    r"understanding of\b|expertise\b|background in\b|proven\b|demonstrated\b|working knowledge\b|hands-on\b)", re.I)
#: A short line with at least this many bullets under it that ask for something is the heading of a requirement part.
_FALLBACK_BULLETS = 3


def _heads_qualification_bullets(heading: str, following: list[str]) -> bool:
    """Whether a short unbulleted line that no list of headings knows ("Your Toolkit", "The Essentials") is a heading
    by its shape: it is no sentence, it opens no other part, and the bullets right under it are at least three, at
    least half of them qualification-like. `following` is the lines after it."""
    heading = heading.rstrip(":").strip()
    if not heading or len(heading.split()) > _HEADING_WORDS or heading[-1] in ".!?,;" or _BOILERPLATE.search(heading):
        return False
    known, opened, _ = _kind(heading, None)
    if (known and opened is None) or _SUCCESS.match(heading):
        return False
    if _DUTIES_HEADING.match(heading) and not _ROLES_HEADING.match(heading):
        return False
    bullets: list[str] = []
    for nxt in following:
        if _BULLET.match(nxt) is None:
            break
        bullets.append(_BULLET.sub("", nxt).strip())
    asking = sum(1 for b in bullets if _QUAL_LIKE.search(b))
    return asking >= _FALLBACK_BULLETS and asking * 2 >= len(bullets)


#: A line shorter than this is never taken for a repeat: "Python" printed under two lists is two short lines.
_REPEAT_FROM = 25
#: What a bulleted label that opens the preferred part is: the mark alone or a heading ("Preferred:", "Preferred
#: Qualifications:"), not an item's own label ("Preferred fields of study: A, B" marks its line only).
_PREFERRED_ONLY = re.compile(
    r"^(?:preferred|nice[- ]to[- ]haves?|ideally|great if|set you apart|(?:ways to )?stand out)$", re.I)
#: A line that opens with a preferred mark ("Nice to Have. Knowledge of X; Y", "Preferred knowledge of X"), and holds no
#: required, must or minimum, is a preferred line whatever punctuation follows it.
_OPENS_PREFERRED = re.compile(r"^(?:preferred|nice[- ]to[- ]haves?|ideally|great if)\b", re.I)
_NEEDS = re.compile(r"(?<!not )(?<!n't )(?<!n\u2019t )\b(?:required|requires?|must|minimum)\b", re.I)


def _opens_by_its_label(label: str) -> bool:
    label = label.strip()
    return _is_bare_heading(label) or _PREFERRED_ONLY.match(label) is not None


def _closes_a_part(line: str) -> bool:
    """Whether a line is one of the heading-like lines that close any part (`_PART_END`): short, no closing stop."""
    if _PART_END.match(line) is None:
        return False
    return line.startswith("#") or (len(line.split()) <= 9 and not line.endswith("."))


def _says_preferred(line: str) -> bool:
    """Whether an item calls itself optional and asks for nothing else: a preferred line, in whatever part it stands."""
    if _OPENS_PREFERRED.match(line) and not _NEEDS.search(line):
        return True
    if _ITEM_ASKS.search(line) or _SENTENCE_BREAK.search(line):
        return False
    return _ITEM_PREFERRED.search(_BRACKET_WITH_WORDS.sub(" ", line)) is not None


#: A heading of what the candidate knows, with no colon ("Knowledge/Skills/Abilities"), which some postings print empty
#: above their duties (`_is_above_the_duties`).
_KNOWLEDGE = re.compile(rf"^knowledge{_JOIN}skills\b", re.I)


def _is_above_the_duties(lines: list[str], at: int) -> bool:
    """Whether the line at `at` is a knowledge heading printed empty between the duties' own heading and the duties: a
    duties heading is open with no bullet under it yet, and most of the bullets right under the line say what the person
    does. Such a line is no heading: the duties under it stay duties."""
    line = _HEADING_MARKUP.sub("", lines[at])
    if not _KNOWLEDGE.match(line) or not _is_bare_heading(line) or ":" in lines[at]:
        return False
    for before in reversed(lines[:at]):
        words = _HEADING_MARKUP.sub("", before)
        if _DUTIES_HEADING.match(words):
            break
        if _BULLET.match(before) or _opens_another_part(words):
            return False
    else:
        return False
    does = total = 0
    for after in _join_lone_marks(lines[at + 1:]):
        if _BULLET.match(after) is None:
            break
        first = next(iter(_BULLET.sub("", after).lower().replace(",", " ").split()), "")
        total += 1  # "Lead the team", "Leads the team", "Responsible for the team"
        does += first == "responsible" or not _DUTY_VERBS.isdisjoint(
            (first, first.removesuffix("s"), first.removesuffix("es")))
    return does * 2 > total


def split(text: str | None) -> list[Line]:
    """The posting's requirement lines (`Line.n` counts from 1 in the order they stand). A line that repeats, word for
    word, an earlier line of the same part is left out (class 11 of the 2026-12 audit)."""
    out: list[Line] = []
    kind: str | None = None
    capability = False  # a capability heading opened the part `kind`: it also ends at `_CAPABILITY_END`
    section = 0  # counts the headings met: a line repeated in one part only is one line
    seen: set[tuple[int, str]] = set()
    lines = [x for x in (r.strip() for r in (text or "").replace("\r", "").split("\n")) if x]
    for at, line in enumerate(lines):
        if kind is None and _is_above_the_duties(lines, at):
            continue
        if _MARKDOWN.match(line) is None and (_BULLET.match(line) is None or line.startswith(("**", "__"))):
            if (norm := _normalised_heading(line)) is not None:  # a heading in dress (stars, casing, "A | B")
                _, kind, capability = _kind(norm, kind, capability)
                section += 1
                continue
        if (hashed := _MARKDOWN.match(line)) is not None:  # a markdown heading: never a line
            heading = hashed.group(1)
            if (opened := _lead_in(heading)) is not None:
                kind, capability = opened, False
            else:
                _, kind, capability = _kind(heading, kind, capability)
            section += 1
            continue
        bulleted = _BULLET.match(line) is not None
        line = _BULLET.sub("", line).strip()
        if _BOILERPLATE.search(line) or (capability and _CAPABILITY_END.search(line)) or _closes_a_part(line):
            kind, capability = None, False
            section += 1
            continue
        if not bulleted and (quoted := _unquoted(line)) is not None and len(quoted.split()) <= _LEAD_IN_WORDS:
            # A quoted line alone is a title: of a requirement part when it says so, else it ends the part before it.
            if (opened := _lead_in(quoted)) is not None:
                kind, capability = opened, False
            elif _is_bare_heading(quoted) or _TITLED.match(quoted):
                _, kind, capability = _kind(quoted, kind, capability)
            else:
                kind, capability = None, False
            section += 1
            continue
        if not bulleted and (opened := _lead_in(line)) is not None:
            kind, capability = opened, False
            section += 1
            continue
        if (not bulleted and len(line.split()) <= 7 and _TITLED.match(line)
                and not (_HAS_BRACKETED_MARK.search(line) and not _TITLED_MARK.match(line))):
            _, kind, capability = _kind(line, kind, capability)
            section += 1
            continue
        if not bulleted and _SUCCESS.match(line):  # what success looks like: a picture of the role, nothing asked
            kind, capability = None, False
            section += 1
            continue
        if _is_bare_heading(line):
            _, kind, capability = _kind(line, kind, capability)
            section += 1
            continue
        if kind is None and not bulleted and _heads_qualification_bullets(line, lines[at + 1:]):
            kind, capability = PREFERRED if _PREFERRED.search(line) else REQUIRED, False  # a heading by its shape
            section += 1
            continue
        while (m := _PHRASE.match(line)) and len(m.group(1).split()) <= 8:
            rest = line[m.end():].strip()
            known, opened, opened_by_capability = _kind(m.group(1), kind, capability, alone=not rest)
            if known and rest and bulleted and opened == PREFERRED and not _opens_by_its_label(m.group(1)):
                break  # "Bonus plan: ..." is a benefit: only a heading or a leading label makes a bullet preferred
            if known and rest and (bulleted or kind == REQUIRED) and _is_item_label(m.group(1)):
                break  # a bulleted item, or any item in a required part, keeps its label ("Expand Your Skills: ...")
            if known and rest and _is_long_sub_label(m.group(1)):
                kind, capability = opened, opened_by_capability
                break
            if known:
                kind, capability, line = opened, opened_by_capability, rest
                section += 1
            elif not rest:  # an unknown heading with a colon and nothing after it: a sub-heading, the part goes on
                line = ""
                section += 1  # a line may be repeated under it
            else:
                break
        if kind and sum(c.isalnum() for c in line) >= 2:
            key = (section, " ".join(line.casefold().split()))
            if len(line) > _REPEAT_FROM and key in seen:
                continue
            seen.add(key)
            out.append(Line(len(out) + 1, PREFERRED if _says_preferred(line) else kind, line))
    return out


#: Where a sentence ends and the next begins (the stop stays with the first).
_SENTENCES = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(\"'“‘])")


def cut_at(text: str | None, starts: list[tuple[str, str]]) -> list[Line]:
    """The requirement lines of a text cut at the first words of its sections, `starts` as `(part, first words)` (a
    part is `required`, `preferred` or `duties`): for a text `split` finds no line in, whose sections a ranker named by
    their first words. Each start is located verbatim, case and all; one that is not in the text, or is in it twice, is
    ignored. A section runs to the next start (a `duties` start ends the section before it and makes no line); its lines
    are its non-blank lines, and the sentences of each, in order, numbered from 1. Pure."""
    text = (text or "").replace("\r", "")
    found = sorted((text.find(words), part) for part, words in dict.fromkeys(starts)
                   if words and text.count(words) == 1)
    out: list[Line] = []
    for i, (at, part) in enumerate(found):
        if part not in PARTS:
            continue
        end = found[i + 1][0] if i + 1 < len(found) else len(text)
        for raw in text[at:end].split("\n"):
            for sentence in _SENTENCES.split(raw.strip()):
                line = _BULLET.sub("", sentence.strip()).strip()
                if sum(c.isalnum() for c in line) >= 2:
                    out.append(Line(len(out) + 1, part, line))
    return out


def as_items(lines: list[Line]) -> list[dict]:
    """The lines in the shape of the structured record's items: `{n, text, quote}`, and the part."""
    return [{"n": x.n, "part": x.part, "text": x.text, "quote": x.text} for x in lines]


#: A heading that is no part of the requirements but ends the duties: what the employer values.
_DUTY_END = re.compile(r"^what we value$", re.I)


def _opens_another_part(text: str) -> bool:
    """Whether a plain line that is not a duties heading is the heading of any other part (requirements, preferred,
    the company, benefits, what success looks like...), by the same readings `split` uses. A heading `split` has no part
    for ("Leadership", "Delivery:") is a group of the duties and ends nothing, and so is a sentence."""
    if _DUTY_END.match(text.rstrip(":").strip()):
        return True
    if _lead_in(text) is not None:  # it has its own length: "You may be a good fit if you have:" is nine words
        return True
    if len(text.split()) > 8:
        return False
    bare = _normalised_heading(text) or text.rstrip(":").strip()
    if _is_bare_heading(bare) or _TITLED.match(bare) or _SUCCESS.match(bare) or _lead_in(bare) is not None:
        return True
    m = _PHRASE.match(text)
    if m is None or len(m.group(1).split()) > 8 or _DUTIES_HEADING.match(m.group(1).strip()):
        return False  # "Responsibilities: lead the team" is a sentence of the duties' own part
    return _kind(m.group(1), None, alone=not text[m.end():])[0]


def _takes_lone_mark(line: str) -> bool:
    """Whether a bullet mark alone on the line before belongs to this line: not when it has a mark of its own, and not
    when it is a heading (the mark was then an empty bullet), or the heading would be read as a bullet."""
    if _BULLET.match(line) or _MARKDOWN.match(line):
        return False
    return not (_DUTIES_HEADING.match(line.rstrip(":").strip()) or _opens_another_part(line))


def _join_lone_marks(lines: list[str]) -> list[str]:
    """The non-blank lines with a bullet mark that stands alone on its line joined to the line after it (a text whose
    marks and words came apart), so the bullet is read as one; a mark the line after does not take is dropped."""
    out: list[str] = []
    mark = ""
    for line in lines:
        if _BULLET.match(line) and not _BULLET.sub("", line).strip():
            mark = mark or line
            continue
        out.append(f"{mark} {line}" if mark and _takes_lone_mark(line) else line)
        mark = ""
    return out


#: A line wholly in markdown stars, a colon or dash after them allowed ("**Responsibilities**:", "*Duties*"). One star
#: and a space is a bullet's mark ("* Run the team"), so a single star counts only when the words touch it.
_STARRED = re.compile(r"^(\*(?!\s)|\*{2,3})\s*([^*\s][^*]*?)\s*\1[\s:–—-]*$")


def _starred_heading(line: str) -> str | None:
    """The heading a line in markdown stars is, without them, or None. Two or three stars make a heading of any line;
    one star may be a bullet that ends in a footnote's mark ("*Keep the books*"), so it needs a heading's words."""
    m = _STARRED.match(line)
    if m is None:
        return None
    words = m.group(2)
    if len(m.group(1)) == 1 and not (_DUTIES_HEADING.match(words.rstrip(":").strip()) or _opens_another_part(words)):
        return None
    return words


#: A summary heading alone ("Position Summary"): the plain lines under it introduce the job and are no duty.
_SUMMARY_HEADING = re.compile(rf"^{_SUMMARY_WORDS}$", re.I)
#: Plain lines under a duties heading that are no duty: an introduction of the employer or the role, a candidate
#: profile, pay, a requirement, a notice, a lead-in that ends without its list (found by reading the lines a replay
#: over researched postings newly counted, docs/PRD.md 26.12).
_NOT_A_DUTY = re.compile(
    r"\b(?:is|are) (?:currently )?(?:seeking|looking for|hiring|searching for)\b|\bideal candidate\b|"
    r"^(?:we|join|about|this (?:position|role|job|is)|let.s|the (?:right|ideal|successful) candidate|who you are|"
    r"most of|your|our|\w+ values)\b|"
    rf"^you(?! (?:will|{_AP}ll|are going to|can|should|must|may)\b)|"
    r"\$\s?\d|\bwe encourage\b|\bsalary\b|\bremote(?:ly)?\b|\b\d\+? years\b|"
    r"\b(?:will have|includes?|the following|such as|are)\W*$|"
    r"^(?:ability|experience|proficien|knowledge|strong|bachelor|degree|minimum|years|must|proven|demonstrated)",
    re.I)
#: Verbs a short duty opens with. Left out: words that open a group's name as often ("Design review", "Process and
#: documentation", "Audit and controls", "Research").
_DUTY_VERBS = frozenset(
    "act administer advise analyse analyze apply approve assess assist attend bring build champion coach "
    "collaborate communicate complete comply conduct contribute co-own coordinate create define deliver develop "
    "diagnose direct draft drive enable ensure escalate establish evaluate evolve execute facilitate foster gather "
    "guide handle help hire identify implement improve influence inform integrate investigate keep launch lead "
    "learn leverage maintain make manage map measure mentor monitor negotiate operate optimize organize oversee own "
    "participate partner perform prepare present prioritize produce promote protect provide recommend reconcile "
    "recruit report represent resolve respond run schedule secure serve set shape share solve strengthen supervise "
    "support sustain take teach track train translate troubleshoot turn understand update use validate verify work "
    "write".split())
#: The share of the time a group of duties takes, at the end of its name ("Drive improvement (25%)").
_TIME_SHARE = re.compile(r"%\)$")


def _stopped(line: str) -> bool:
    return line.endswith((".", ";"))


def _may_be_a_name(line: str) -> bool:
    """Whether a plain line has the shape of a group's name: up to seven words and no stop."""
    return len(line.split()) <= 7 and not _stopped(line)


def _short_duty(line: str) -> bool:
    """Whether a line of a few words with no stop can be a duty and not a group's name: it opens with a verb, is not
    written in title case (a later word of four letters or more is in lower case) and ends with no share of the time."""
    first, *rest = (w.strip(",") for w in line.split())
    return (first.lower() in _DUTY_VERBS and any(len(w) > 3 and w.isalpha() and w.islower() for w in rest)
            and not _TIME_SHARE.search(line))


def _plain_duties(found: list[DutyBullet]) -> list[DutyBullet]:
    """The duties among the plain lines `_plain_duty` took. A line of up to seven words with no stop is a group's name,
    unless the list is written with no stops (no more than half of its other lines end with one) and the line reads as
    a duty (`_short_duty`)."""
    sure = [d for d in found if not _may_be_a_name(d.text)]
    if 2 * sum(_stopped(d.text) for d in sure) > len(sure):
        return sure
    return [d for d in found if not _may_be_a_name(d.text) or _short_duty(d.text)]


def _plain_duty(line: str) -> bool:
    """Whether a plain line under a duties heading may be a duty: three words or more, not a lead-in that ends in a
    colon and not one of the lines `_NOT_A_DUTY` reads. `_plain_duties` then drops the groups' names."""
    if len(line.split()) < 3 or sum(c.isalnum() for c in line) < 8 or line.endswith(":"):
        return False
    return not (_CATCH_ALL_DUTY.search(line) or _NOT_A_DUTY.search(line))


def duty_bullets(text: str | None) -> list[DutyBullet]:
    """The bullets the posting lists under a responsibilities heading ("Responsibilities", "Key Responsibilities",
    "Duties", "What you'll do"), in order, less the catch-all ("Other duties as assigned"): the duties the analyst
    grades, one item for each. The part ends at the next heading of another part and at the closing boilerplate; a
    heading the splitter has no part for is a group of the duties and does not end it. Bulleted lines count; a posting
    whose duties parts hold no bulleted line at all has instead the plain lines under them (`_plain_duties`), when
    there are two or more: a lone line is an introduction or a paragraph of prose, and a paragraph, a line, is one duty,
    never split into sentences. None counts under a summary heading, and a posting with any bulleted duty keeps
    exactly its bullets, numbered as before. A bullet mark alone on its line belongs to the line after it, unless
    that line is a heading. Pure, and cut by the same readings as `split`."""
    out: list[DutyBullet] = []
    plain_out: list[DutyBullet] = []
    bulleted_under = False
    heading: str | None = None
    summary = False
    lines = [x for x in ((r.strip()) for r in (text or "").replace("\r", "").split("\n")) if x]
    lines = _join_lone_marks(lines)
    for at, line in enumerate(lines):
        if heading and _is_above_the_duties(lines, at):
            continue
        hashed = _MARKDOWN.match(line)
        starred = _starred_heading(hashed.group(1) if hashed else line)  # a heading, not a bullet
        bulleted = starred is None and _BULLET.match(line) is not None
        line = starred or _BULLET.sub("", line).strip()
        if _BOILERPLATE.search(line):
            heading = None
        elif bulleted:
            if heading:
                bulleted_under = True
            if heading and sum(c.isalnum() for c in line) >= 2 and not _CATCH_ALL_DUTY.search(line):
                out.append(DutyBullet(heading, line))
        else:
            plain = starred or (hashed.group(1) if hashed else line).strip()
            if (not starred and not hashed and _ROLES_HEADING.match(plain.rstrip(":").strip())
                    and _heads_qualification_bullets(plain, lines[at + 1:])):  # `split` opens the required part
                heading = None
            elif _DUTIES_HEADING.match(plain.rstrip(":").strip()):
                heading = plain.rstrip(":").strip()
                summary = _SUMMARY_HEADING.match(plain.rstrip(":").strip()) is not None
            elif _opens_another_part(plain):
                heading = None
            elif heading and not summary and not starred and not hashed and _plain_duty(plain):
                plain_out.append(DutyBullet(heading, plain))
    if out or bulleted_under:
        return out
    plain_out = _plain_duties(plain_out)
    return plain_out if len(plain_out) > 1 else []
