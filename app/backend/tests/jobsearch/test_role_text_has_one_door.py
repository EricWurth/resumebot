"""A role's text has one door (docs/PRD.md 58, wave 3 lane 3): no code outside `postings/text.py` reads a role's
`description` or a posting's `text` except the places named below, each with its reason. A posting has no `text` column
since migration 0196 (the posting's text is its cleansed copy and its raw row); a role's `description` is kept only
where no posting holds the text. A reader that asks "what text does this role have" asks `postings/text.py` (`held`,
`own_text`, `role_texts`, `has_text`, `role_is_thin`, `role_has_text_sql`, `role_thin_sql`) and a reader
of a posting's text asks `role_postings.working_text` (the cleansed copy).

The scan reads every module of `app/jobsearch` and of the restricted board code with the parser: a read is an
attribute `description` (any receiver) or an attribute `text` of `JobPosting` or of a name that holds a posting, in a
load context, outside `defer(...)`/`load_only(...)` (a deferral reads nothing) and outside docstrings and
comments. A write is not a read. **The allowlist only shrinks:** a new read anywhere fails this test, and a read moved
to the door must come off the list in the same commit (the counts are exact)."""

import ast
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
SCANNED = ("app/jobsearch", "restricted_runbooks/code")
#: The door: the one module that reads a role's description and its postings' texts across the layers.
DOOR = "app/jobsearch/postings/text.py"
POSTING_NAMES = {"posting", "p", "post", "best", "kept", "other", "twin", "away", "keep", "row", "held_posting",
                 "found"}

#: (file, kind, receiver) -> (how many reads, why it is allowed). `description` is a role's, `text` a posting's.
ALLOWED: dict[tuple[str, str, str], tuple[int, str]] = {
    # --- not a role's description or a posting's text -------------------------------------------------------------
    ("app/jobsearch/profile/schema.py", "description", "self"): (1, "a target role's own description (the profile)"),
    ("app/jobsearch/profile/views.py", "description", "r"): (1, "a target role's own description (the profile)"),
    ("app/jobsearch/doors/tools.py", "description", "conn"): (1, "an agent connection's own description (the roster)"),
    ("app/jobsearch/gating/gate_facts.py", "description", "Opportunity"): (
        1, "the columns the gate step stands on, listed for `as_read.lock`: not a read of a value"),
    ("app/jobsearch/resume/parse.py", "text", "p"): (6, "the resume parser's own method"),
    ("app/jobsearch/writing/docs_render.py", "text", "p"): (1, "a run of a rendered document"),
    ("app/jobsearch/work/instruction_files.py", "text", "row"): (4, "an instruction file's version"),
    ("app/jobsearch/work/housekeeping.py", "text", "row"): (1, "a raw copy's row (`RawPosting.text`)"),
    ("app/jobsearch/postings/same_role.py", "text", "row"): (2, "the digest's own `text` column of a statement"),
    ("restricted_runbooks/code/*/capture.py", "text", "row"): (1, "a raw copy's row (`RawPosting.text`)"),
    ("app/jobsearch/postings/raw_copies.py", "text", "row"): (1, "`restored`: a raw row's own `text`"),
}


def _skipped(tree: ast.AST) -> set[int]:
    """The nodes inside `defer(...)`, `load_only(...)` and `defer=` (a deferral names a column, it reads none)."""
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in ("defer", "load_only", "undefer"):
                skip |= {id(sub) for sub in ast.walk(node)}
        if isinstance(node, ast.keyword) and node.arg == "defer":
            skip |= {id(sub) for sub in ast.walk(node)}
    return skip


def reads() -> Counter:
    """Every read of a role's description or a posting's text outside the door: `(file, kind, receiver) -> count`."""
    found: Counter = Counter()
    for folder in SCANNED:
        for path in sorted((BACKEND / folder).rglob("*.py")):
            rel = path.relative_to(BACKEND).as_posix()
            if rel == DOOR:
                continue
            parts = rel.split("/")
            if parts[:2] == ["restricted_runbooks", "code"] and len(parts) > 3:
                rel = "/".join(parts[:2] + ["*"] + parts[3:])  # a board's own folder is not named in the key
            tree = ast.parse(path.read_text(encoding="utf8"))
            skip = _skipped(tree)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Attribute) or id(node) in skip or not isinstance(node.ctx, ast.Load):
                    continue
                receiver = ast.unparse(node.value)
                if node.attr == "description":
                    found[(rel, "description", receiver)] += 1
                elif node.attr == "text" and (receiver == "JobPosting" or receiver in POSTING_NAMES):
                    found[(rel, "text", receiver)] += 1
    return found


def test_no_code_outside_the_door_reads_a_roles_description_or_a_postings_text_but_the_named_places():
    exists = {folder for folder in SCANNED if (BACKEND / folder).is_dir()}  # the export has no restricted folder
    allowed = {key: n for key, (n, _) in ALLOWED.items() if any(key[0].startswith(folder) for folder in exists)}
    found = reads()
    new = {key: n for key, n in found.items() if n > allowed.get(key, 0)}
    assert not new, f"a read of a role's text outside the door (ask postings/text.py or role_postings): {sorted(new)}"
    stale = {key: (n, found.get(key, 0)) for key, n in allowed.items() if found.get(key, 0) < n}
    assert not stale, f"the allowlist only shrinks: lower these counts (allowed, found): {sorted(stale.items())}"


def test_every_allowed_read_names_its_reason():
    assert all(reason.strip() for _, reason in ALLOWED.values())
