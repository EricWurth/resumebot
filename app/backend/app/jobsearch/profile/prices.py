"""What the dollar figures are worked out from (Agent Settings, docs/PRD.md 16.6, the owner, 2026-11-21): the price of a
million tokens of each model the app runs (`agent_models.MODELS`), what one web search costs, and what a session that
reported no cost is guessed at. They are the profile's Settings (`prices`, `web_search_usd`, `fallback_input_usd`,
`fallback_output_usd`), and each default is what the figures were worked out from before they were on the screen: the
one place a number of them is written. Dollars per million tokens: fresh input, cache read, cache write (5 minutes,
1 hour) and output; a model is priced by `key_of`. A price is at least 0 (0: free) and has no most."""

from pydantic import BaseModel, ConfigDict

from app.jobsearch.profile import agent_models

FIELDS = ("input", "cache_read", "write_5m", "write_1h", "output")
_SONNET = {"input": 2.0, "cache_read": 0.2, "write_5m": 2.5, "write_1h": 4.0, "output": 10.0}
_HAIKU = {"input": 0.1, "cache_read": 0.01, "write_5m": 0.125, "write_1h": 0.2, "output": 0.5}
#: Opus has been priced as Sonnet is; it is a row of its own so the owner can say otherwise.
DEFAULT_TABLE = {agent_models.OPUS: _SONNET, agent_models.SONNET: _SONNET, agent_models.HAIKU: _HAIKU}
#: What one web search costs, dollars.
WEB_SEARCH_USD = 0.01
#: Rough prices (input, output) in dollars per million tokens, used only when a session's result gave no cost.
FALLBACK_INPUT_USD, FALLBACK_OUTPUT_USD = 3.0, 15.0


class Price(BaseModel):
    """What a million tokens of one model cost, in dollars."""

    model_config = ConfigDict(extra="ignore")
    input: float
    cache_read: float
    write_5m: float
    write_1h: float
    output: float


def defaults() -> dict[str, Price]:
    return {model: Price(**row) for model, row in DEFAULT_TABLE.items()}


def _amount(value, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return default
    return float(value)


def read(stored) -> dict[str, dict]:
    """The whole table from what was stored: every model of `agent_models.MODELS`, a model or a price that is not stored
    (or is no number, or is under 0) as the default, and a model the app does not run left out."""
    stored = stored if isinstance(stored, dict) else {}
    out: dict[str, dict] = {}
    for model, row in DEFAULT_TABLE.items():
        got = stored.get(model)
        got = got.model_dump() if isinstance(got, Price) else got
        got = got if isinstance(got, dict) else {}
        out[model] = {f: _amount(got.get(f), row[f]) for f in FIELDS}
    return out


def key_of(model: str | None) -> str:
    """Which model's price a model id is on: Haiku's, Opus's, else Sonnet's (every other model is priced as Sonnet)."""
    name = (model or "").lower()
    if "haiku" in name:
        return agent_models.HAIKU
    if "opus" in name:
        return agent_models.OPUS
    return agent_models.SONNET
