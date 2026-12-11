"""The model and effort of each kind of agent (Agent Settings, docs/PRD.md 16.6): the owner's choice, kept in the
profile's Settings as `agent_models`, a sparse map from the kind's key to a model and an effort. A kind the owner chose
nothing for runs on the default here, which is what the runner ran on before the choice was on the screen. The models
offered are the ones the app already knows how to run (`MODELS`); the runner is told the choice by the app
(`GET /agent/session-settings` and a seat's hand-out), never by its environment."""

from dataclasses import dataclass

from app.jobsearch.profile import work_order

#: The models a kind may run on, by the id Claude Code takes: the ones the app already runs.
OPUS, SONNET, HAIKU = "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"
MODELS = (OPUS, SONNET, HAIKU)
#: `claude --effort <level>`; "none" leaves it to the CLI's own default.
EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
NONE = "none"


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    #: What the kind does, in a line for the screen.
    hint: str
    model: str
    effort: str
    #: "agents" for a kind of session, "writing" for a step of the writer.
    group: str = "agents"


def _agent(key: str, label: str, hint: str, model: str, effort: str) -> Kind:
    return Kind(key, label, hint, model, effort)


def _step(key: str, label: str, model: str, effort: str = NONE) -> Kind:
    return Kind(key, label, "", model, effort, "writing")


#: Every kind of agent, in the order the screen lists them. The writer's steps are keyed `<process>:<step>`, the way the
#: seats register (`writing/seats.py`; a test keeps this list and that registry the same).
KINDS: tuple[Kind, ...] = (
    _agent("main", "Main agents", "Searching, researching roles, finding gaps, the coach and learning sites; also the "
           "parser when it works out a recipe.", SONNET, "medium"),
    _agent("titles", "Title check", "Judges the titles of postings that passed the gates.", HAIKU, "low"),
    _agent("parser", "Parser", "Splits a pasted posting or an imported resume.", HAIKU, "low"),
    _agent("checker", "Role check", "Check my roles on What to look for.", HAIKU, "low"),
    _agent("researcher", "Employer researcher", "Reads an employer's public pages.", HAIKU, "low"),
    _agent("mail", "Mail reader", "Classes the job mail the rules could not settle.", HAIKU, "low"),
    _agent("browser_reader", "Browser worker", "Works the queue of browser items.", SONNET, "medium"),
    _agent("pathfinder", "Pathfinder", "Maps a job site in the browser.", SONNET, "medium"),
    _step("jobsearch_packet:Plan", "Packet: plan", OPUS),
    _step("jobsearch_packet:Compose", "Packet: compose", OPUS),
    _step("jobsearch_packet:Facts_1", "Packet: check the facts", SONNET),
    _step("jobsearch_packet:Fix", "Packet: fix", SONNET, "low"),
    _step("jobsearch_packet:Facts_2", "Packet: check the facts again", SONNET),
    _step("jobsearch_packet:Arbitrate", "Packet: rule on the findings", OPUS),
    _step("jobsearch_packet:Final_fix", "Packet: final fixes", SONNET, "low"),
    _step("jobsearch_library_part:Write_lines", "Story library: resume lines", OPUS),
    _step("jobsearch_library_part:Write_letters", "Story library: letter blocks", OPUS),
    _step("jobsearch_library:Check_1", "Story library: check the facts", SONNET),
    _step("jobsearch_library:Fix", "Story library: fix lines", OPUS, "low"),
    _step("jobsearch_library:Check_2", "Story library: check the fixes", SONNET),
)
BY_KEY = {k.key: k for k in KINDS}


def seat_key(process: str, element: str) -> str:
    return f"{process}:{element}"


def choice(chosen: dict, key: str) -> tuple[str, str]:
    """The model and the effort `key` runs on: the owner's choice (`Settings.agent_models`), else the default. A choice
    names both, or one of them: what it leaves out is the default's."""
    kind = BY_KEY[key]
    got = chosen.get(key)
    return (getattr(got, "model", None) or kind.model, getattr(got, "effort", None) or kind.effort)


def effort_or_none(effort: str) -> str | None:
    return None if effort == NONE else effort


def for_runner(s) -> dict:
    """What the runner is told at the start of each session (`GET /agent/session-settings`): the model and effort of
    every kind of session, the longest a session may run (minutes), the most steps of one that does not use the browser,
    a browser session's own limit in minutes (None: no limit), and the minutes the runner is held at Claude's usage
    limit when its words give no time (`usage_limit_retry_minutes`). `s` is the profile's Settings."""
    kinds = {k.key: dict(zip(("model", "effort"), choice(s.agent_models, k.key), strict=True))
             for k in KINDS if k.group == "agents"}
    return {"kinds": kinds, "longest_session_minutes": s.longest_session_minutes, "most_steps": s.most_steps,
            "browser_session_minutes": s.browser_session_minutes,
            "usage_limit_retry_minutes": s.usage_limit_retry_minutes}


def listing(s) -> dict:
    """What Agent Settings shows of the models (`GET /agent-kinds/models`): the models and efforts that can be chosen,
    and each kind with what it does, its default and what it runs on now; the kinds of work the pool hands out, in the
    order they are known by (`work_order.listing`: the order in force is the Settings'). `s` is the profile's
    Settings."""
    return {"models": list(MODELS), "efforts": list(EFFORTS), "work": work_order.listing(), "kinds": [
        {"key": k.key, "label": k.label, "hint": k.hint, "group": k.group,
         "default": {"model": k.model, "effort": k.effort},
         **dict(zip(("model", "effort"), choice(s.agent_models, k.key), strict=True))} for k in KINDS]}
