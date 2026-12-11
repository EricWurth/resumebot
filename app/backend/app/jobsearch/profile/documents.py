"""The owner's own documents (docs/PRD.md paths 8 and 9): the master resume, application info, and the writing rules
anything in their name follows. Stored as versions like the profile (`profile/store.py`), shown under Me.

- **resume**: the master every tailored resume is cut from. Each bullet keeps its note: the confirmation that says
  how it may be used (a packet writer obeys it, a reader sees it on request). Each role lists the tools used in it.
  Evidence lives in the role where it was
  earned: each role has its own list, never printed, and an entry used in several jobs is listed under each of them
  (the owner decided this). Anything not tied to work is a project.
- **about**: the facts forms ask for (contact, work authorization). They are shown and saved with the master resume,
  on one page, with no standing answers.
- **writing**: five sections, in the order Me shows them: rules for your voice, rules for ATS
  screening, the rules for the resume (Global, then one list for each section of the resume, then a list for each target
  role), the rules for cover letters (the same shape: Global, then one list for each part of the letter, then a list
  for each target role), and settings for QA of documentation (the review steps, the drift patterns, what a reviewer
  flags, the phrases that must never appear, which of the app's style rules are switched off, the owner's own
  certifications and licences, and rules for humanizing). Each rule is one point. `rules_for` hands a job the sections
  it needs.

Nothing here holds anyone's data: a new install's documents are empty, apart from the four starter rules for ATS
screening that `profile_store.ensure_starter_writing` saves once (`STARTER_ATS`).
"""

import math
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.jobsearch.profile import integrity, style_rules
from app.jobsearch.profile.base import Note, Part
from app.jobsearch.profile.never_write import built_in_on

DOCUMENT_KINDS = ("resume", "about", "writing")
#: The least page margin the Word export may be given, in inches. There is no most: the margin is the owner's call.
MARGIN_LEAST = 0.25


class Line(Part):
    """A line of the resume with the note that governs its use ("approved phrasing", "never in writing")."""

    text: str
    note: str = ""


class Bullet(Line):
    #: The heading it sat under inside the role ("Team leadership"), for grouping; never printed as a subhead.
    group: str = ""


class Evidence(Part):
    title: str
    text: str


class Role(Part):
    employer: str
    location: str = ""
    title: str
    start: str = ""
    end: str = ""
    #: One plain line of scope under the title.
    intro: str = ""
    #: What the employer is, in a half line ("regional logistics company").
    descriptor: str = ""
    #: Left off a resume unless something in it serves a qualification the posting asks for.
    optional: bool = False
    note: str = ""
    #: The tools used in this job, so a form's "years with this tool" is answerable from the role's dates.
    tools: list[str] = []
    bullets: list[Bullet] = []
    #: Detail from this job for tailoring, never printed. An id is cited like a bullet's.
    evidence: list[Evidence] = []


class Competency(Part):
    area: str
    items: list[str] = []


class Education(Part):
    degree: str
    school: str = ""
    note: str = ""


class Rule(Part):
    says: str


class Resume(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = ""
    summary_variants: list[Line] = []
    achievements: list[Line] = []
    philosophy: str = ""
    competencies: list[Competency] = []
    roles: list[Role] = []
    education: list[Education] = []
    projects: list[Line] = []
    awards: list[Line] = []
    notes: list[Note] = []


def master_texts(r: Resume) -> dict[str, str]:
    """The text of each master resume line, by its id: a bullet, an achievement, a project, an award, a summary variant,
    a role's evidence entry, a role (its title and employer) and an education entry. What a class or a grade cites by id
    is shown as these words (on a role's Requirements, and in Find Gaps)."""
    text = {b.id: b.text for role_ in r.roles for b in role_.bullets}
    text |= {x.id: x.text for x in [*r.achievements, *r.projects, *r.awards, *r.summary_variants]}
    text |= {e.id: f"{e.title}: {e.text}" for role_ in r.roles for e in role_.evidence}
    text |= {x.id: f"{x.title}, {x.employer}" for x in r.roles}
    text |= {e.id: f"{e.degree}, {e.school}" for e in r.education}
    return text


class About(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = ""
    location: str = ""
    #: The location to give on a form for a remote or out-of-town role, when it differs ("the metro area").
    metro_location: str = ""
    address: str = ""
    phone: str = ""
    email: str = ""
    links: list[str] = []
    work_authorization: str = ""
    sponsorship: str = ""
    current_company: str = ""
    notes: list[Note] = []


class Banned(Part):
    """A phrase that must never appear in anything written in the owner's name, in plain words. The packet check matches
    it ignoring case, as whole words, with its simple variants (`never_write.phrase_pattern`)."""

    phrase: str
    why: str = ""


class LegacyPattern(Part):
    """A "Never write" entry from before phrases were plain words that was a regular expression. Kept as it was and
    enforced exactly as before, until the owner places it (a built-in check, a plain phrase, or dropped). `regex`:
    `pattern` is a case-insensitive regular expression; otherwise a plain phrase, matched ignoring case."""

    pattern: str
    regex: bool = False
    why: str = ""


class Drift(Part):
    name: str
    looks_like: str = ""
    fix: str = ""


class Credential(Part):
    """The name of a certification or licence of the owner's field, checked beside the app's own list
    (`integrity.CREDENTIALS`): a packet that names it when the master does not hold it is refused."""

    name: str


def _at_least(least: float, what: str):
    """A validator for a number the owner types: refused only below `least`, in words (NaN is refused too)."""
    def check(v: float) -> float:
        if not (math.isfinite(v) and v >= least):
            raise PydanticCustomError(
                "too_small", "{what} must be at least {least}", {"what": what, "least": f"{least:g}"})
        return v
    return check


class LineLengths(BaseModel):
    """How long a line of the resume may be, in words (Resume Rules, docs/PRD.md 19.5). The library writer is told these
    numbers, and code holds every library line and every drafted bullet to them. The defaults are the app's own standard
    for a short line; the owner changes them."""

    model_config = ConfigDict(extra="forbid")
    #: The most words in a bullet.
    bullet_most: int = 30
    #: The most words in an achievement (one printed line).
    achievement_most: int = 18
    #: The most words in a scope line (the line under a role's title).
    scope_most: int = 35
    #: The fewest words in a bullet or achievement, unless it is a wording the owner approved.
    fewest: int = 10
    #: A bullet in a tailored resume longer than this is noted (never refused).
    packet_bullet_note: int = 45

    @field_validator("bullet_most", "achievement_most", "scope_most", "fewest", "packet_bullet_note")
    @classmethod
    def _words(cls, v: int) -> int:
        return int(_at_least(1, "a number of words")(v))


class LetterShape(BaseModel):
    """The shape of a cover letter and of the story blocks it is made from (Cover Letter Rules). The writers are told
    these numbers; the letter's length is held only by the owner's own limits (`Limits`), these are what the
    writer aims at where they set none."""

    model_config = ConfigDict(extra="forbid")
    #: The words in a story block, from and to.
    block_words_fewest: int = 60
    block_words_most: int = 110
    #: The blocks in a letter, from and to.
    blocks_fewest: int = 2
    blocks_most: int = 3
    #: The words in the letter's body where the owner's rules set no length, from and to.
    words_fewest: int = 250
    words_most: int = 330
    #: The rows in the resume's Core Competencies, from and to.
    competency_rows_fewest: int = 3
    competency_rows_most: int = 4

    @field_validator("*")
    @classmethod
    def _count(cls, v: int) -> int:
        return int(_at_least(1, "a number")(v))


#: What Resume Rules, Cover Letter Rules and Document Creation Rules hold until the owner sets another (`Limits`,
#: `PacketFiles`; the owner, 2026-11-21: no hidden configuration): the "I" check's two numbers, the pattern a saved
#: file or folder is named by, the longest a name part is let run, and the formats a packet is saved in. Each is
#: today's value, written once, here.
I_IN_A_ROW = 2
I_SHARE_PERCENT = 50
FILE_PATTERN = "{name}_{kind}"
FILE_PATTERN_UNNAMED = "resume_{company_together}_{kind}_v{version}"
FOLDER_PATTERN = "{company}_{role}"
NAME_PART_MOST = 60
#: The formats a packet's resume and letter can be saved in: the file extension, then what the screen calls it.
FORMATS = (("pdf", "PDF"), ("docx", "Word"))
FORMATS_DEFAULT = ("pdf", "docx")
#: The parts a saved file's name may use, and a role's folder's name: what each stands for is on the screen.
FILE_PARTS = ("name", "company", "company_together", "role", "kind", "version")
FOLDER_PARTS = ("name", "company", "role")
_PART = re.compile(r"\{(\w*)\}")
_NOT_IN_A_NAME = re.compile(r'[\\/:*?"<>|\r\n\t]')


def _whole_or(default: int, v, least: int = 1) -> int:
    """A stored whole number of a setting that has a least: anything else reads as the default, and never fails the
    load."""
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) or v < least or v != int(v):
        return default
    return int(v)


def _pattern_or(default: str, v, parts: tuple[str, ...], needs: str = "") -> str:
    """A stored name pattern, or the default when it is no text, names a part this release does not have, has a brace
    that is no part, a character no file name can hold, or lacks the part it needs (a file's name needs its `kind`, so
    the
    resume and the letter do not share one name)."""
    if not isinstance(v, str) or not v.strip() or _NOT_IN_A_NAME.search(v):
        return default
    named = _PART.findall(v)
    rest = _PART.sub("", v)
    if any(n not in parts for n in named) or "{" in rest or "}" in rest:
        return default
    if needs and needs not in named:
        return default
    return v.strip()


class Limits(BaseModel):
    """What the packet is held to, in numbers the owner sets (Resume Rules, Cover Letter Rules). The page and word
    limits are empty until set, and a packet is then held to none: the app never reads a number out of the owner's
    sentences. The "I" check holds a cover letter block: it fails when this many sentences in a row open with "I", or
    when this share of them do. A stored value that is none of that reads as the default."""

    model_config = ConfigDict(extra="ignore")
    #: The most pages the resume may run. Empty: no limit.
    resume_pages_most: int | None = None
    #: The fewest and the most words in the cover letter's body. Empty: no limit.
    letter_words_fewest: int | None = None
    letter_words_most: int | None = None
    #: A block fails when this many sentences in a row open with "I".
    i_in_a_row: int = I_IN_A_ROW
    #: A block fails when at least this percent of its sentences open with "I" (it has more than one sentence).
    i_share_percent: int = I_SHARE_PERCENT

    @field_validator("resume_pages_most", "letter_words_fewest", "letter_words_most", mode="before")
    @classmethod
    def _empty_or_whole(cls, v):
        return None if v is None else (_whole_or(0, v) or None)

    @field_validator("i_in_a_row", "i_share_percent", mode="before")
    @classmethod
    def _whole(cls, v, info):
        return _whole_or(cls.model_fields[info.field_name].default, v)


class PacketFiles(BaseModel):
    """Where a finished packet is saved and what its files are called (Document Creation Rules). `folder` is where each
    finished packet's resume and letter go, one folder to a role; empty: nothing is saved. The patterns name the parts
    they may use in braces (`FILE_PARTS`, `FOLDER_PARTS`). A stored value that is none of that reads as the default."""

    model_config = ConfigDict(extra="ignore")
    folder: str = ""
    #: A file's name, without its extension. It must hold `{kind}` (Resume or CoverLetter).
    file_pattern: str = FILE_PATTERN
    #: The same, for a master resume that has no name to put in it.
    file_pattern_unnamed: str = FILE_PATTERN_UNNAMED
    #: A role's folder name.
    folder_pattern: str = FOLDER_PATTERN
    #: A company, role or name part is cut to this many characters, so a long title cannot push a path past what
    #: Windows allows.
    part_most: int = NAME_PART_MOST
    #: The formats each packet is saved in: `pdf` and `docx`.
    formats: list[str] = list(FORMATS_DEFAULT)

    @field_validator("folder", mode="before")
    @classmethod
    def _folder(cls, v):
        return v.strip() if isinstance(v, str) else ""

    @field_validator("file_pattern", mode="before")
    @classmethod
    def _file(cls, v):
        return _pattern_or(FILE_PATTERN, v, FILE_PARTS, "kind")

    @field_validator("file_pattern_unnamed", mode="before")
    @classmethod
    def _unnamed(cls, v):
        return _pattern_or(FILE_PATTERN_UNNAMED, v, FILE_PARTS, "kind")

    @field_validator("folder_pattern", mode="before")
    @classmethod
    def _folder_name(cls, v):
        return _pattern_or(FOLDER_PATTERN, v, FOLDER_PARTS)

    @field_validator("part_most", mode="before")
    @classmethod
    def _part(cls, v):
        return _whole_or(NAME_PART_MOST, v)

    @field_validator("formats", mode="before")
    @classmethod
    def _formats(cls, v):
        known = [f for f, _ in FORMATS]
        got = [f for f in dict.fromkeys(v if isinstance(v, list) else []) if f in known]
        return [f for f in known if f in got] or list(FORMATS_DEFAULT)


#: The sections of the resume the owner can name and put in order: the key (the layout's own field) and the name it
#: prints by default, in the order it prints by default.
RESUME_BLOCKS = (
    ("summary", "Professional Summary"),
    ("competencies", "Core Competencies"),
    ("achievements", "Selected Achievements"),
    ("roles", "Professional Experience"),
    ("education", "Education"),
)


class SectionName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Which section: one of `RESUME_BLOCKS`.
    key: str
    #: The heading it prints under.
    name: str


class DocumentLook(BaseModel):
    """How the built resume looks (Document Creation Rules, docs/PRD.md 19.5): the font, the sizes, the spacing, and the
    order and names of its sections. The defaults are the values of `templates/document.resume.layout.yaml`, the look
    the app has always built. Sizes and spaces are in points. The font names the Word file's; the PDF travels with its
    own."""

    model_config = ConfigDict(extra="forbid")
    font: str = "Calibri"
    size: float = 10.5
    name_size: float = 16
    contact_size: float = 9.5
    headline_size: float = 11.5
    heading_size: float = 11
    heading_before: float = 8
    heading_after: float = 2
    line_after: float = 2
    bullet_after: float = 1
    sections: list[SectionName] = Field(default_factory=lambda: [SectionName(key=k, name=n) for k, n in RESUME_BLOCKS])

    @field_validator("font")
    @classmethod
    def _font(cls, v: str) -> str:
        if not v.strip():
            raise PydanticCustomError("font", "the font needs a name")
        return v.strip()

    @field_validator("size", "name_size", "contact_size", "headline_size", "heading_size")
    @classmethod
    def _size(cls, v: float) -> float:
        return float(_at_least(1, "a size in points")(v))

    @field_validator("heading_before", "heading_after", "line_after", "bullet_after")
    @classmethod
    def _space(cls, v: float) -> float:
        return float(_at_least(0, "a space in points")(v))

    @model_validator(mode="after")
    def _sections(self) -> "DocumentLook":
        keys = [s.key for s in self.sections]
        if sorted(keys) != sorted(k for k, _ in RESUME_BLOCKS):
            raise PydanticCustomError("sections", "the resume's sections are each named once: {names}",
                                      {"names": ", ".join(n for _, n in RESUME_BLOCKS)})
        if any(not s.name.strip() for s in self.sections):
            raise PydanticCustomError("sections", "every section needs a name to print")
        for s in self.sections:
            s.name = s.name.strip()
        return self


class Writing(BaseModel):
    """The writing rules, one list of one-point rules for each section (docs/PRD.md 19.5)."""

    model_config = ConfigDict(extra="forbid")
    #: Rules for your voice.
    voice_rules: list[Rule] = []
    #: Rules for ATS screening.
    ats_rules: list[Rule] = []
    #: Rules for interviews (docs/PRD.md 15.2.14): the owner's own interview habits, one point to a rule. Only interview
    #: prep reads them, with the voice rules.
    interview_rules: list[Rule] = []
    #: The resume rules, Global: what applies to the whole resume (length, margins, fonts, file type, section order,
    #: dates). The document rules (margins, page layout) that Settings once held are here too.
    resume_global: list[Rule] = []
    #: The rules for each section of the resume, in the order it prints them.
    resume_header: list[Rule] = []
    resume_summary: list[Rule] = []
    resume_competencies: list[Rule] = []
    resume_achievements: list[Rule] = []
    resume_experience: list[Rule] = []
    resume_education: list[Rule] = []
    #: Rules that apply only when tailoring a resume for one target role, by the role's id (`profile.TargetRole`). A
    #: role deleted in Search Settings keeps its rules here: they are the owner's words, shown with a note, never
    #: dropped.
    role_rules: dict[str, list[Rule]] = {}
    #: The page margin in inches, on all four sides of the Word resume and cover letter (under Global). Empty: the
    #: export keeps its own margins. A version saved before this was added loads without it.
    page_margin_inches: float | None = None
    #: How long the resume's lines may be (Resume Rules).
    line_lengths: LineLengths = Field(default_factory=LineLengths)
    #: The shape of a cover letter (Cover Letter Rules).
    letter_shape: LetterShape = Field(default_factory=LetterShape)
    #: How the built resume looks (Document Creation Rules).
    look: DocumentLook = Field(default_factory=DocumentLook)
    #: The cover letter rules, Global: what applies to the whole letter (length, tone, when a letter is written at all,
    #: file type).
    letter_global: list[Rule] = []
    #: The rules for each part of the letter, in the order it prints them.
    letter_header: list[Rule] = []
    letter_greeting: list[Rule] = []
    letter_opening: list[Rule] = []
    letter_body: list[Rule] = []
    letter_closing: list[Rule] = []
    letter_signoff: list[Rule] = []
    #: Rules that apply only when writing a letter for one target role, by the role's id: a map of its own, apart from
    #: the resume's. Kept for a role since deleted, as the resume's are.
    letter_role_rules: dict[str, list[Rule]] = {}
    #: Settings for QA of documentation: the phrases that must never appear (checked by code), the steps of the review,
    #: the patterns reviewers catch, what a reviewer flags for the owner instead of fixing, and rules for humanizing.
    banned: list[Banned] = []
    #: The "Never write" entries that were regular expressions, from before phrases were plain words: kept as they were
    #: and enforced as before, shown read-only until the owner places them.
    legacy_patterns: list[LegacyPattern] = []
    review_steps: list[Rule] = []
    drift_patterns: list[Drift] = []
    review_flags: list[Rule] = []
    humanizing: list[Rule] = []
    #: The ids of the app's style rules (`style_rules.STYLE_RULES`) the owner has switched off. Empty is every rule on,
    #: which is how a version saved before the switches loads. An id this release does not know is kept and ignored.
    style_off: list[str] = []
    #: The ids of the four built-in never-write checks (`never_write.BUILT_IN`) the owner has switched off. Empty is
    #: every check on, which is how a version saved before the switches loads. An id this release does not know is kept
    #: and ignored.
    built_in_off: list[str] = []
    #: The words behind each style rule that is a list of phrases, by the rule's id (`style_rules.STYLE_RULES`): the
    #: owner's own list, which starts as the app's. A rule with none stored, or one stored that is no list of words,
    #: reads as the app's list; an emptied list is the owner's choice and finds nothing.
    style_words: dict[str, list[str]] = Field(default_factory=style_rules.default_words)
    #: What the packet is held to (Resume Rules, Cover Letter Rules): pages, words, and the "I" check.
    limits: Limits = Field(default_factory=Limits)
    #: Where a finished packet is saved and what its files are called (Document Creation Rules).
    files: PacketFiles = Field(default_factory=PacketFiles)
    #: The owner's own certification and licence names, checked beside the app's list.
    credentials: list[Credential] = []
    notes: list[Note] = []

    @field_validator("built_in_off", mode="before")
    @classmethod
    def _built_in_off(cls, v):
        return [i for i in dict.fromkeys(v) if isinstance(i, str)] if isinstance(v, list) else []

    @field_validator("style_words", mode="before")
    @classmethod
    def _style_words(cls, v):
        return style_rules.read_words(v)

    @field_validator("limits", "files", mode="before")
    @classmethod
    def _part_or_default(cls, v):
        return v if isinstance(v, dict | BaseModel) else {}

    @field_validator("page_margin_inches")
    @classmethod
    def _margin(cls, v: float | None) -> float | None:
        # Written this way round so that NaN is refused too.
        if v is not None and not (math.isfinite(v) and v >= MARGIN_LEAST):
            raise PydanticCustomError(
                "page_margin", "page margins must be at least {least} inches", {"least": MARGIN_LEAST})
        return v


#: The sections of the writing rules, in the order Me shows them: the key, then the name it goes by on the page and in
#: what a writer or reviewer is handed.
WRITING_SECTIONS = (
    ("voice", "Rules for your voice"),
    ("ats", "Rules for ATS screening"),
    ("format", "Rules for the resume, by section"),
    ("letters", "Rules for cover letters"),
    ("interview", "Rules for interviews"),
    ("qa", "Settings for QA of documentation"),
)
#: What is under Settings for QA of documentation, in order: the field and the name it goes by.
QA_PARTS = (
    ("review_steps", "The review every packet gets"),
    ("drift_patterns", "Drift reviewers catch"),
    ("review_flags", "Flagged for you, not fixed"),
    ("banned", "Never write"),
    ("humanizing", "Humanizing documents"),
)
#: What the writer is told of the checks that ship with the app, beside Never write (the page shows them as "Checked
#: automatically"), then the three integrity checks it is always held to (the page does not list them) and the style
#: rules that are on.
CHECKED_AUTOMATICALLY = "Checked automatically"
ALWAYS_CHECKED_NAME = "Always checked"
STYLE_ON_NAME = "Style rules on"
_SECTION_RULES = {"voice": "voice_rules", "ats": "ats_rules", "interview": "interview_rules"}
#: The four rules a new install's Rules for ATS screening start with (saved once by
#: `profile_store.ensure_starter_writing`). The owner edits them like any rule.
STARTER_ATS = (
    Rule(id="one-column", says="Use one column."),
    Rule(id="section-names", says="Use the standard section names: Professional Summary, Core Competencies, "
                                  "Professional Experience, Education."),
    Rule(id="no-tables", says="Put nothing in a table, a text box, a header or a footer."),
    Rule(id="hide-nothing", says="Hide nothing: no white text, no tiny text, no text off the page."),
)
#: The parts of the rules for the resume, in the order the resume prints them after Global: the field and the name the
#: section goes by (the resume's own headings; Header is the name and contact line).
RESUME_SECTIONS = (
    ("resume_header", "Header"),
    ("resume_summary", "Summary"),
    ("resume_competencies", "Core Competencies"),
    ("resume_achievements", "Selected Achievements"),
    ("resume_experience", "Experience"),
    ("resume_education", "Education"),
)
#: The parts of the rules for the cover letter, in the order the letter prints them after Global: the field and the name
#: the part goes by.
LETTER_SECTIONS = (
    ("letter_header", "Header"),
    ("letter_greeting", "Greeting"),
    ("letter_opening", "Opening"),
    ("letter_body", "Body"),
    ("letter_closing", "Closing"),
    ("letter_signoff", "Sign-off"),
)
GLOBAL_NAME = "Global"


def role_rules_name(role_name: str) -> str:
    """What the rules for one target role are called wherever they are shown."""
    return f"For {role_name} roles"


#: Which sections each job is handed: drafting a resume, drafting a cover letter, reviewing a
#: document.
JOB_SECTIONS = {
    "resume": ("voice", "ats", "format"),
    "letter": ("voice", "letters"),
    "review": ("qa",),
    "interview": ("voice", "interview"),
}


def rules_for(writing: Writing, *jobs: str, role: tuple[str, str] | None = None) -> dict:
    """The writing rules these jobs need, each section under its name, in the page's order: a section's rules as their
    words, the rules for the resume and for the cover letter each as Global and then each part under its name, and
    Settings for QA of documentation as its named parts. A writer session that does several jobs (drafts a resume and a
    letter, and reviews them) is handed them together, and a section two of them need comes once. `role` is the target
    role the posting matched, as (id, name): its rules come last in the rules for the resume and in the rules for the
    cover letter, each when it has any."""
    unknown = [j for j in jobs if j not in JOB_SECTIONS]
    if unknown:
        raise ValueError(f"no job called {unknown[0]!r}; the jobs are {', '.join(JOB_SECTIONS)}")
    wanted = {key for job in jobs for key in JOB_SECTIONS[job]}
    out: dict = {}
    for key, name in WRITING_SECTIONS:
        if key not in wanted:
            continue
        if key == "qa":
            out[name] = _qa(writing)
        elif key == "format":
            out[name] = _by_part(writing, writing.resume_global, RESUME_SECTIONS, writing.role_rules, role)
        elif key == "letters":
            out[name] = _by_part(writing, writing.letter_global, LETTER_SECTIONS, writing.letter_role_rules, role)
        else:
            out[name] = [r.says for r in getattr(writing, _SECTION_RULES[key])]
    return out


def _qa(writing: Writing) -> dict:
    """Settings for QA of documentation as the writer is handed them. Under Never write come the owner's phrases and
    then any older pattern kept from before phrases were plain words; the checks the app runs on every draft follow
    (the four kinds of text, the three integrity checks, and the style rules that are on), so a draft is written clear
    of them."""
    out = {part: [_as_said(item) for item in getattr(writing, field)] for field, part in QA_PARTS}
    out["Never write"] += [_as_said(item) for item in writing.legacy_patterns]
    out[CHECKED_AUTOMATICALLY] = [{"name": c.name, "rule": c.rule} for c in built_in_on(writing)]
    out[ALWAYS_CHECKED_NAME] = [{"name": c.name, "rule": c.rule} for c in integrity.ALWAYS_CHECKED]
    out[STYLE_ON_NAME] = [{"name": r.name, "rule": style_rules.told(r, writing)} for r in style_rules.on(writing)]
    return out


def _by_part(writing: Writing, global_rules: list[Rule], parts, by_role: dict[str, list[Rule]],
             role: tuple[str, str] | None) -> dict:
    """The rules for a document (the resume, the cover letter): Global, then each part under its name, then the rules
    for the matched target role when it has any."""
    out = {GLOBAL_NAME: [r.says for r in global_rules],
           **{part: [r.says for r in getattr(writing, field)] for field, part in parts}}
    if role and by_role.get(role[0]):
        out[role_rules_name(role[1])] = [r.says for r in by_role[role[0]]]
    return out


def _as_said(item) -> object:
    """A rule as its words; a banned phrase or a drift pattern as its fields, without the id."""
    return item.says if isinstance(item, Rule) else item.model_dump(mode="json", exclude={"id"})


MODELS = {"resume": Resume, "about": About, "writing": Writing}


class Documents(BaseModel):
    resume: Resume = Field(default_factory=Resume)
    about: About = Field(default_factory=About)
    writing: Writing = Field(default_factory=Writing)
