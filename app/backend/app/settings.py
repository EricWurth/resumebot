"""The job-search app's settings: environment only, none of them secret values (a secret is a file path)."""

import logging
import os
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: The app's name. Shown on the page and in /health.
APP_NAME = "resumebot"
VERSION = "3.2.0"

#: The folder that is this install's own, outside the code (a local install: `app/scripts/local/stack.py` makes it and
#: starts the app with this variable set). It holds the settings file `.env` (the owner, the time zone, the paths of the
#: secret files, and the lanes' own settings: app/scout/lanes-local.mjs reads the same file), `secrets/`, the logs and
#: the lanes' folders. Named by this environment variable and nothing else. Unset (a test): there is no
#: such folder, and the settings come from the environment and a `.env` in the working folder.
DATA_DIR_VARIABLE = "RESUMEBOT_DATA_DIR"


def data_dir() -> Path | None:
    value = os.environ.get(DATA_DIR_VARIABLE, "").strip()
    return Path(value).expanduser() if value else None


def _env_files() -> tuple[str, ...]:
    folder = data_dir()
    return (".env", str(folder / ".env")) if folder else (".env",)


def _read(file: Path) -> str:
    try:
        return file.read_text(encoding="utf-8")
    except OSError:
        return ""


def _secret_file(name: str) -> str:
    folder = data_dir()
    return str(folder / "secrets" / name) if folder else f"/secrets/{name}"


class JobSearchSettings(BaseSettings):
    # The settings file is read as UTF-8, with or without the byte order mark that Windows tools (Notepad, PowerShell's
    # UTF-8) put at its start, never as the machine's own code page, which would garble a name with an accent in it.
    model_config = SettingsConfigDict(
        env_prefix="JOBSEARCH_", env_file=_env_files(), env_file_encoding="utf-8-sig", extra="ignore")

    #: Its own database. Empty falls back to DATABASE_URL (a test, never the install: the install sets this).
    database_url: str = ""
    #: The one person whose roles these are. Every role is unique per owner.
    owner: str = "owner"
    #: The scout's bearer token, as a file (chmod 600). Unset or unreadable: the MCP door refuses every call. Unset
    #: with a data folder: its `secrets/agent-token`.
    agent_token_file: str = Field(default_factory=lambda: _secret_file("agent-token"))
    #: The token of the door the owner's browser reads job sites through (docs/PRD.md 30.8), as a file (chmod
    #: 600). Its own, not the scout's: it opens two tools and nothing else. Unset or unreadable: the door refuses.
    browser_token_file: str = Field(default_factory=lambda: _secret_file("browser-token"))
    #: The token of the owner's own action door (docs/PRD.md path 50.2), as a file (chmod 600): a third token, so no
    #: lane's agent token and no browser token ever opens it. Made by `stack.py setup`. Unset or unreadable: the door
    #: answers 401 and nothing runs.
    owner_token_file: str = Field(default_factory=lambda: _secret_file("owner-token"))
    #: The key the mail login's app password is sealed with (`jobsearch/mail/seal.py`), as a file (chmod 600) in the
    #: install's secrets, never in the database. Missing: it is made the first time a login is saved.
    mail_key_file: str = Field(default_factory=lambda: _secret_file("mail-key"))
    #: Where the scout is woken (the scout's /wake address) and the shared secret file. Either unset: no wake;
    #: the scout's own check-in timer finds the open search.
    wake_url: str = ""
    wake_secret_file: str = Field(default_factory=lambda: _secret_file("wake-secret"))
    #: How often a search starts by itself, in hours (0: only when asked). Read once, as the first schedule of the
    #: Scout the boards mission; after that the mission's own schedule is the one (docs/PRD.md 18.4).
    interval_hours: float = 24.0
    #: Extra Host headers the MCP door accepts (comma-separated), e.g. "home.lan:*".
    mcp_allowed_hosts: str = ""
    #: Extra names the whole app answers to (comma-separated host names, "*.example.org" allowed, ports ignored),
    #: besides localhost, IP addresses, `.local` and `.lan` names, the MCP door's hosts and the public address
    #: (http_guard.py). The install's ALLOWED_HOSTS.
    allowed_hosts: str = ""
    public_url: str = ""
    #: Where searches are scheduled and dates are read (an IANA name such as "Europe/Paris"); the install sets it.
    #: Blank counts as unset. Unset means UTC. A name that is not a zone stops the app at start (`check_timezone`).
    timezone: str = "UTC"
    run_schedule: bool = True
    #: Debug mode (the owner, 2026-12-04: "new installs don't need that level of debug logging. thats for us"). Off by
    #: default; read at start, so a change takes effect at the next restart. On: crash dumps (`crash_dump.py`) and the
    #: engine's stall logger (`work/resources.py`). The install's JOBSEARCH_DEBUG.
    debug: bool = False
    #: The address of the local HTTP proxy the launcher's WireGuard tunnel (wireproxy) listens on, set by `stack.py` for
    #: the programs it starts when the owner gave a WireGuard config (docs/PRD.md 28.14). Blank: no tunnel is running.
    #: The install's EGRESS_PROXY.
    egress_proxy: str = ""
    #: The address of the tunnel's byte counter (wireproxy's `-i` listener, on loopback), set by `stack.py` for the
    #: engine only when the tunnel carries one (`fetch/tunnel_meter.py`). Blank: no counter.
    egress_info: str = ""
    #: Set by `stack.py` (JOBSEARCH_EGRESS_WANTED=1) when the owner gave a WireGuard config or a country: job searching
    #: goes through the tunnel or not at all (`egress.down`). Blank: no VPN is wanted and reads leave directly.
    egress_wanted: bool = False
    #: How many roles the catch-up after a tracker import keeps with the analyst at once (docs/PRD.md 2.9). Each is
    #: researched by one session, and the sessions are the pool's: set it to the number of them. One by default.
    #: The install's ANALYSTS.
    analysts: int = Field(default=1, ge=1, le=8)

    @model_validator(mode="before")
    @classmethod
    def _blank_timezone_is_unset(cls, data: object) -> object:
        """A blank JOBSEARCH_TIMEZONE line is the same as none: dropped, so the default applies and `timezone_is_set`
        is false."""
        if isinstance(data, dict) and not str(data.get("timezone") or "").strip():
            data = {k: v for k, v in data.items() if k != "timezone"}
        elif isinstance(data, dict):
            data = {**data, "timezone": str(data["timezone"]).strip()}
        return data

    @property
    def timezone_is_set(self) -> bool:
        return "timezone" in self.model_fields_set

    def check_timezone(self) -> None:
        """Run once at app start. An unknown zone name stops the app with a message naming the setting, instead of
        failing at the first use. An unset zone is allowed (UTC) and logged once."""
        if not self.timezone_is_set:
            logging.getLogger(__name__).warning(
                "JOBSEARCH_TIMEZONE is not set: times, days and the night's schedule are in UTC until it is set to "
                "your zone, e.g. Europe/Paris.")
            return
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise RuntimeError(
                f"JOBSEARCH_TIMEZONE is {self.timezone!r}, which is not a time zone name. Set it to an IANA name "
                "such as Europe/Paris, or remove the line to use UTC.") from None

    def token_path(self) -> Path:
        return Path(self.agent_token_file)

    def browser_token_path(self) -> Path:
        return Path(self.browser_token_file)

    def owner_token_path(self) -> Path:
        return Path(self.owner_token_file)


settings = JobSearchSettings()
