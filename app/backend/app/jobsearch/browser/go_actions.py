"""The steps of Launch in Browser's playbook (`playbooks/jobsearch/go.bpmn`) as the process engine's actions. Only the
registrations are here: each action loads `browser/go.py`, which opens the owner's browser, when it runs and not
before, so
`process.load_actions` (wherever the library is built, the page program too) loads no runner."""

from process_engine.models import ProcInstance
from process_engine.registry import actions as registry
from sqlalchemy.ext.asyncio import AsyncSession

SOURCE = "backend/app/jobsearch/browser/go.py"


def _action(name: str):
    """A thin async function that runs `go.<name>` with the run's owner and the data it was given. The step opens its
    own sessions, as `go` does, so the one given here is not used."""

    async def run(session: AsyncSession, instance: ProcInstance, data: dict) -> dict:
        from app.jobsearch.browser import go

        return await getattr(go, name)(data["owner"], data)

    run.__name__ = name
    return run


def _register() -> None:
    for action, step, inputs, outputs, words in (
        ("jobs.go_begin", "step_begin", ["owner"], [],
         "Begins a run of Launch in Browser: its status starts fresh and is kept at once for the page."),
        ("jobs.go_turn", "step_turn", ["owner"], [],
         "Waits for a turn of the pipeline, so Launch sees the day's list rebalanced."),
        ("jobs.go_check", "step_check", ["owner"], ["left"],
         "Lists the day's Ready to Launch roles in the order they are taken (the roles Go opened before first, then "
         "the board's order), after the owner's mail moved any role already applied for; answers how many are "
         "waiting."),
        ("jobs.go_examine", "step_examine", ["owner"], ["left"],
         "Checks the next role: the owner's mail, then whether its posting is still active, in code and, when code "
         "cannot tell, through the page browser; a role that passes joins the roles to open, and the answer is how "
         "many roles are still waiting."),
        ("jobs.go_wait_packets", "step_wait_packets", ["owner", "poll", "wait"], [],
         "Asks for the packets of the roles checked in the lap, all together, and waits until each is done, failed or "
         "past the longest wait with no progress."),
        ("jobs.go_lap", "step_lap", ["owner"], ["fill"],
         "Answers whether a role dropped out while the run went, so the day's list is refilled."),
        ("jobs.go_refill", "step_refill", ["owner"], ["again", "round"],
         "Rebalances the day's list and answers whether a role that moved up into Ready to Launch is waiting to be "
         "taken and which lap this was."),
        ("jobs.go_open_all", "step_open_all", ["owner"], [],
         "Reads each prepared role again (still Ready to Launch, packet built, the owner's mail, its posting in code "
         "alone) and opens the roles in one new window of the browser chosen for Launch, every tab in queue order."),
        ("jobs.go_hand_over", "step_hand_over", ["owner"], [],
         "Ends the run's checks and hands the opened tabs to the owner, then waits for a turn of the pipeline."),
        ("jobs.go_finish", "step_finish", ["owner"], [],
         "Says so when the run opened nothing and has nothing to say why, and ends the run."),
    ):
        registry.register(action, _action(step), inputs=inputs, outputs=outputs, description=words, source=SOURCE)


_register()
