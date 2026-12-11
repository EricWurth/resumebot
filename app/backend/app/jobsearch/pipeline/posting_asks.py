"""The owner's yes on an AI-aimed posting ask (docs/PRD.md 43.11).

The analyst lists the sentences planted in a posting (`role.analysis['posting_asks']`); an `ai` one is never acted on
unless the owner says yes on that role. The yes is kept on the role (`Opportunity.posting_asks_yes`) as the normalized
text of the ask, apart from `analysis`, so a new research does not lose it. The page's route sets or clears it; the
packet build reads it (`included`). Services flush; the route commits."""

import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import DomainError
from app.jobsearch.actors import actor_name
from app.jobsearch.models import Opportunity
from app.trail import service as trail


class NoSuchRole(DomainError):
    status = 404


class NotAnAiAsk(DomainError):
    status = 422


def normalize(ask: str) -> str:
    """The key an ask is kept under: its words with single spaces, lower case."""
    return re.sub(r"\s+", " ", ask or "").strip().casefold()


#: Words that address an AI plainly (never a bare "agent", "model" or "bot": a sales agent or a role model is a person).
_AI_CUES = re.compile(
    r"\bA\.?I\.?(?=\W|$)|\bLLMs?\b|\bGPT\b|\bChatGPT\b|\bchat\s?bots?\b|\bartificial intelligence\b"
    r"|\blanguage models?\b|\b(?:if|when) you(?:'re| are) (?:an? )?(?:bot|assistant|agent|automated)\b", re.IGNORECASE)


def addressed_to_ai(item: dict) -> bool:
    """Whether a listed ask is aimed at an AI: the analyst said `ai`, or its quote or ask plainly addresses one. A
    posting can steer the analyst's label, so code holds such an ask for the owner's yes whatever the label says."""
    if item.get("to") == "ai":
        return True
    return bool(_AI_CUES.search(f"{item.get('quote') or ''} {item.get('ask') or ''}"))


def listed(role: Opportunity) -> list[dict]:
    """The role's asks as code treats them: each as the analyst wrote it, its `to` made `ai` when it addresses an AI."""
    return [{**a, "to": "ai"} if a.get("to") != "ai" and addressed_to_ai(a) else a
            for a in (role.analysis or {}).get("posting_asks") or [] if isinstance(a, dict)]


def ai_asks(role: Opportunity) -> list[dict]:
    """The asks of the role's research aimed at an AI (`addressed_to_ai`)."""
    return [a for a in listed(role) if a.get("to") == "ai"]


def yes_set(role: Opportunity) -> list[str]:
    """The normalized asks the owner said yes to, in the order he said them."""
    return [k for k in role.posting_asks_yes or [] if isinstance(k, str)]


def included(role: Opportunity, ask: str) -> bool:
    """Whether the owner said yes to this ask on this role."""
    return normalize(ask) in yes_set(role)


def _shown(role: Opportunity, ask: str) -> str:
    """The ask as the analyst wrote it, when the role's research lists it for an AI; else a refusal (422)."""
    key = normalize(ask)
    shown = next((str(a.get("ask")) for a in ai_asks(role) if normalize(str(a.get("ask") or "")) == key), None)
    if not key or shown is None:
        raise NotAnAiAsk("the posting has no such ask for an AI")
    return shown


async def check(session: AsyncSession, owner: str, role_id: uuid.UUID, ask: str) -> None:
    """Refuse what `set_yes` would refuse (404 for no such role, 422 for an ask the research does not list for an AI),
    reading only: the page's route calls it on a reader, so the writer's turn is taken only to write."""
    role = await session.scalar(select(Opportunity).where(Opportunity.id == role_id, Opportunity.owner == owner))
    if role is None:
        raise NoSuchRole("no such role")
    _shown(role, ask)


async def set_yes(session: AsyncSession, owner: str, role_id: uuid.UUID, ask: str, yes: bool) -> Opportunity:
    """Say yes (or take it back) to one `ai` ask of the role, named by its words. An ask the role's research does not
    list as `ai` is refused (422); saying the same thing twice changes nothing. A line in the role's history says it.
    A packet already written is not rebuilt: the next one uses it."""
    role = await session.scalar(select(Opportunity).where(Opportunity.id == role_id, Opportunity.owner == owner)
                                .execution_options(populate_existing=True))
    if role is None:
        raise NoSuchRole("no such role")
    key = normalize(ask)
    shown = _shown(role, ask)
    have = yes_set(role)
    if yes == (key in have):
        return role
    role.posting_asks_yes = [*have, key] if yes else [k for k in have if k != key]
    name = f"{role.title} at {role.company}"
    await trail.record(
        session, owner, event="posting_ask_included" if yes else "posting_ask_left_out", actor="person",
        who=await actor_name(session, owner), link=("opportunity", role.id),
        sentence=(f"You said yes to the posting's ask of AI tools for \"{shown}\" on {name}: the next packet adds it."
                  if yes else f"You left out the posting's ask of AI tools for \"{shown}\" on {name}."))
    await session.flush()
    return role
