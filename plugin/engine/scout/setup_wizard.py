"""`scoutctl setup` — the terminal front end of Scout's setup (spec §4.3, §4.4).

Asks setup's questions, then calls `bootstrap auto`
in-process. Every outside effect goes through ``SetupDeps`` so the flow is
tested without a vault, a terminal or a real `claude`.
"""

from __future__ import annotations

import io
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, TextIO
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from scout.scripts.bootstrap_auto import TRY_FOLDER_REASON, AutoAction, Plan
from scout.scripts.budget_check import DEFAULT_DAILY_BUDGET_USD
from scout.scripts.connector_detect import Detection, DetectStatus
from scout.scripts.engine_pointer import EnginePointer

if TYPE_CHECKING:
    from scout.schedule import Schedule
    from scout.scripts.bootstrap import BootstrapConfig

CANCELLED = "Setup cancelled; nothing was written."
_DEFAULT_DAILY = f"${DEFAULT_DAILY_BUDGET_USD:g}"
HEADLESS_FLAGS = (
    "--yes --name NAME --email EMAIL [--connectors a,b] [--slack-id ID] [--github-username U] "
    "[--github-repos owner/repo,…] [--max-budget 5.00] [--daily-budget USD] [--timezone ZONE] [--no-first-run] "
    "[--no-auto-update] [--no-jobs]"
)
# needs_user_input name → (bootstrap auto flag, question)
_INPUTS = {
    "user_slack_id": ("--user-slack-id", "Your Slack member ID (Slack → your profile → ⋮ → Copy member ID)"),
    "github_username": ("--github-username", "Your GitHub username"),
    "github_repos": ("--github-repos", "GitHub repos to watch (owner/repo, comma-separated)"),
}


class Prompter(Protocol):
    def say(self, text: str) -> None: ...

    def ask(self, question: str, default: str = "") -> str: ...

    def confirm(self, question: str, default: bool) -> bool: ...


class TtyPrompter:
    """Prompts on /dev/tty: under `curl | bash` stdin is the pipe, not the user."""

    def __init__(self, tty: TextIO) -> None:
        self._tty = tty

    @classmethod
    def open(cls) -> TtyPrompter | None:
        """Open /dev/tty for reading and writing.

        The builtin ``open("/dev/tty", "r+")`` builds a buffered, seekable
        stream, and a tty isn't seekable — that raises ``io.UnsupportedOperation``
        (an ``OSError`` subclass) on every real terminal, so the wizard always
        reported "no terminal". Mirror ``getpass``: open the fd directly and
        wrap it in a non-seeking ``TextIOWrapper``.
        """
        try:
            fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
        except OSError:  # ENXIO: no controlling tty
            return None
        try:
            return cls(io.TextIOWrapper(io.FileIO(fd, "r+"), encoding="utf-8", write_through=True))
        except OSError:
            os.close(fd)
            return None

    def say(self, text: str) -> None:
        self._tty.write(text + "\n")
        self._tty.flush()

    def ask(self, question: str, default: str = "") -> str:
        suffix = f" [{default}]" if default else ""
        self._tty.write(f"{question}{suffix}: ")
        self._tty.flush()
        line = self._tty.readline()
        if line == "":
            raise EOFError("the terminal closed")
        return line.strip() or default

    def confirm(self, question: str, default: bool) -> bool:
        hint = "[Y/n]" if default else "[y/N]"
        while True:
            answer = self.ask(f"{question} {hint}").lower()
            if not answer:
                return default
            if answer in ("y", "yes"):
                return True
            if answer in ("n", "no"):
                return False


class HeadlessPrompter:
    """--yes: print, never ask; every question takes its default."""

    def say(self, text: str) -> None:
        print(text)

    def ask(self, question: str, default: str = "") -> str:
        return default

    def confirm(self, question: str, default: bool) -> bool:
        return default


class NoTerminal(Exception):
    """A question needed an answer and there is no terminal to ask on."""


class NoTerminalPrompter(HeadlessPrompter):
    """No /dev/tty and no --yes: prints, but the first question raises ``NoTerminal``.

    An upgrade asks nothing, so it runs to the end; a first install fails at its
    first question with the headless flags.
    """

    def ask(self, question: str, default: str = "") -> str:
        raise NoTerminal(question)

    def confirm(self, question: str, default: bool) -> bool:
        raise NoTerminal(question)


@dataclass
class SetupOptions:
    vault: Path
    instance_name: str = ""
    name: str = ""
    email: str = ""
    timezone: str = ""
    connectors: str | None = None  # None: detect (and ask unless --yes)
    slack_id: str = ""
    github_username: str = ""
    github_repos: str = ""
    max_budget: str = ""
    daily_budget: str = ""
    first_run: bool | None = None
    managed_by: str = ""  # "": claude-code on install, preserve on upgrade
    claude_bin: str = ""
    yes: bool = False
    auto_update: bool | None = None  # None: ask (default yes) for install.sh / claude-code installs
    no_jobs: bool = False  # passed to `bootstrap auto --no-jobs`: register no launchd/cron jobs


@dataclass
class KeptDraft:
    definition: dict[str, Any]
    inputs: dict[str, str]


@dataclass
class Answers:
    instance_name: str = "Scout"
    name: str = ""
    email: str = ""
    timezone: str = ""
    connectors: set[str] = field(default_factory=set)
    slack_id: str = ""
    github_username: str = ""
    github_repos: str = ""
    max_budget: str = "5.00"
    daily_budget: str = ""
    auto_update: bool | None = None  # None: leave scout-config.yaml's auto_update alone
    drafts: list[KeptDraft] = field(default_factory=list)


@dataclass
class SetupDeps:
    plan: Callable[[Path], Plan]
    pointer: Callable[[], EnginePointer | None]  # the engine pointer, if any
    git_identity: Callable[[], tuple[str, str]]
    host_zone: Callable[[], str | None]
    detect_connectors: Callable[[], dict[str, Detection]]
    list_uncovered: Callable[[], dict[str, Any]]
    draft: Callable[[str, set[str]], dict[str, Any]]  # (server name, keys kept earlier in this setup)
    invoke: Callable[[list[str]], int]
    add_custom: Callable[[dict[str, Any], dict[str, str]], dict[str, Any]]
    first_briefing_slot: Callable[[], str | None]
    has_token: Callable[[], bool]  # a long-lived Claude token is stored for scheduled runs (#267)
    cron_missing: Callable[[], bool] = lambda: False  # Linux with no `crontab`: the schedule can't be installed
    cron_stopped: Callable[[], bool] = lambda: False  # Linux with `crontab` but no cron service: nothing would start
    signed_in: Callable[[], bool | None] = lambda: None  # Claude Code has a login; None: couldn't tell
    sign_in: Callable[[], None] = lambda: None  # `claude auth login` on the user's terminal
    next_briefing: Callable[[], str | None] = lambda: None  # when the schedule's next briefing starts, in words
    enabled: Callable[[], set[str]] = set  # the connectors an existing vault reads
    stored_inputs: Callable[[], dict[str, str]] = dict  # what its connectors asked for before, by input name
    # (turn on, turn off, inputs) for an existing vault; the outcome as `connectors enable` prints it
    change_connectors: Callable[[set[str], set[str], dict[str, str]], dict[str, Any]] = lambda on, off, inputs: {}


def invoke_scoutctl(args: list[str]) -> int:
    """Run a scoutctl command in this process; its output goes to the terminal."""
    from typer.main import get_command

    from scout.cli import app

    try:
        rv = get_command(app).main(args=args, prog_name="scoutctl", standalone_mode=False)
    except Exception as e:  # Click usage errors carry an exit_code
        code = getattr(e, "exit_code", None)
        if code is None:
            raise
        sys.stderr.write(f"error: {e}\n")
        return int(code)
    return rv if isinstance(rv, int) else 0


def _git_identity() -> tuple[str, str]:
    def get(key: str) -> str:
        try:
            out = subprocess.run(["git", "config", "--global", key], capture_output=True, text=True, check=False)
        except OSError:
            return ""
        return out.stdout.strip()

    return get("user.name"), get("user.email")


def _cron_missing() -> bool:
    return sys.platform.startswith("linux") and shutil.which("crontab") is None


def _cron_stopped() -> bool:
    from scout.linux_host import cron_running

    return sys.platform.startswith("linux") and cron_running() is False


def _sign_in(claude_bin: str) -> None:
    """`claude auth login` on /dev/tty: under `curl | bash` this process's stdin is the script, not the user."""
    with open("/dev/tty", "rb") as keys, open("/dev/tty", "wb") as screen:
        subprocess.run([claude_bin, "auth", "login"], stdin=keys, stdout=screen, stderr=screen, check=False)


def default_deps(claude_bin: str = "") -> SetupDeps:
    from scout import __version__
    from scout.config import host_timezone_name
    from scout.scripts import connector_detect, connector_draft, connector_probes, connector_uncovered
    from scout.scripts.bootstrap import resolve_claude_bin
    from scout.scripts.bootstrap_auto import detect
    from scout.scripts.custom_connector_ops import add
    from scout.scripts.engine_pointer import read_pointer

    claude = resolve_claude_bin(claude_bin)
    plugin_root = Path(__file__).parent.parent.parent

    def vault() -> Path:
        from scout import paths

        return paths.data_dir()

    def pointer() -> EnginePointer | None:
        return read_pointer(home=Path.home())

    def detect_connectors() -> dict[str, Detection]:
        return connector_detect.detect(
            connector_probes.resolve_registry(),
            mcp_list_output=connector_detect.run_claude_mcp_list(claude),
            run_bash=connector_detect.run_bash_probe,
        )

    def list_uncovered() -> dict[str, Any]:
        return connector_uncovered.find_uncovered(
            connector_detect.run_claude_mcp_list(claude),
            registry=connector_probes.resolve_registry(),
            custom_servers=connector_uncovered.custom_connector_servers(vault()),
            custom_tools=connector_uncovered.custom_connector_tools(vault()),
        )

    def draft(server: str, taken: set[str]) -> dict[str, Any]:
        return connector_draft.draft(server, plugin_root=plugin_root, vault=vault(), claude_bin=claude, taken=taken)

    def add_custom(definition: dict[str, Any], inputs: dict[str, str]) -> dict[str, Any]:
        return add(
            vault(), dict(definition), plugin_root=plugin_root, plugin_version=__version__, inputs=inputs
        ).to_json()

    def schedule() -> Schedule:
        from scout.schedule import load_default_schedule, load_schedule

        path = vault() / ".scout-state" / "schedule.yaml"
        return load_schedule(path) if path.exists() else load_default_schedule()

    def first_briefing_slot() -> str | None:
        sched = schedule()
        return next((k for k in sorted(sched.keys()) if sched[k].type.value == "briefing"), None)

    def has_token() -> bool:
        from scout import claude_auth

        return claude_auth.status().mode == "token"

    def signed_in() -> bool | None:
        from scout.claude_login import read_login_state

        state = read_login_state(claude)
        return state.logged_in if state.known else None

    def next_briefing() -> str | None:
        from scout.schedule import next_fire_per_slot

        sched = schedule()
        fires = next_fire_per_slot(sched, now=datetime.now(UTC), window_hours=8 * 24)
        return next(
            (f"{when:%A} at {when:%H:%M}" for key, when in fires if sched[key].type.value == "briefing"),
            None,
        )

    def config() -> BootstrapConfig:
        from scout.scripts.bootstrap import config_from_vault

        return config_from_vault(vault(), plugin_root=plugin_root, plugin_version=__version__)

    def change_connectors(on: set[str], off: set[str], inputs: dict[str, str]) -> dict[str, Any]:
        from scout.scripts.shipped_connector_ops import change

        return change(
            vault(), on=on, off=off, inputs=inputs, plugin_root=plugin_root, plugin_version=__version__
        ).to_json()

    return SetupDeps(
        plan=detect,
        pointer=pointer,
        git_identity=_git_identity,
        host_zone=host_timezone_name,
        detect_connectors=detect_connectors,
        list_uncovered=list_uncovered,
        draft=draft,
        invoke=invoke_scoutctl,
        add_custom=add_custom,
        first_briefing_slot=first_briefing_slot,
        has_token=has_token,
        cron_missing=_cron_missing,
        cron_stopped=_cron_stopped,
        signed_in=signed_in,
        sign_in=lambda: _sign_in(claude),
        next_briefing=next_briefing,
        enabled=lambda: set(config().enabled_connectors),
        stored_inputs=lambda: {k: str(v or "") for k, v in config().connector_inputs.items()},
        change_connectors=change_connectors,
    )


def auto_argv(a: Answers, managed_by: str) -> list[str]:
    argv = [
        "bootstrap",
        "auto",
        "--no-interactive",
        "--yes",
        "--managed-by",
        managed_by,
        "--instance-name",
        a.instance_name,
        "--user-name",
        a.name,
        "--user-email",
        a.email,
        "--connectors",
        ",".join(sorted(a.connectors)),
    ]
    if a.timezone:
        argv += ["--timezone", a.timezone]
    for flag, value in (
        ("--user-slack-id", a.slack_id),
        ("--github-username", a.github_username),
        ("--github-repos", a.github_repos),
    ):
        if value:
            argv += [flag, value]
    argv += ["--max-budget", a.max_budget]
    return [*argv, *_auto_update_flag(a.auto_update)]


def _auto_update_flag(value: bool | None) -> list[str]:
    if value is None:
        return []
    return ["--auto-update" if value else "--no-auto-update"]


# Engines that update themselves when auto_update is on (spec §7.2). Scout.app
# updates its own engine and a dev checkout belongs to its owner, so neither is asked.
_SELF_UPDATING = ("install.sh", "claude-code")
_AUTO_UPDATE_QUESTION = (
    "Keep Scout up to date automatically? Each stable release installs about a day after it's published"
)


def _ask_auto_update(p: Prompter, opts: SetupOptions, managed_by: str) -> bool | None:
    if opts.auto_update is not None:
        return opts.auto_update
    if managed_by not in _SELF_UPDATING:
        return None
    return True if opts.yes else p.confirm(_AUTO_UPDATE_QUESTION, True)


def _ask_required(p: Prompter, question: str, default: str, check: Callable[[str], bool], why: str) -> str:
    while True:
        value = p.ask(question, default)
        if check(value):
            return value
        p.say(why)


def _email_ok(text: str) -> bool:
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+", text))


def _valid_zone(zone: str) -> bool:
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def _ask_timezone(p: Prompter, opts: SetupOptions, deps: SetupDeps) -> str:
    if opts.timezone or opts.yes:
        return opts.timezone
    host = deps.host_zone()
    if host and p.confirm(
        f"Scout follows this computer's timezone ({host}), so it stays right when you travel. Keep it?", True
    ):
        return ""
    return _ask_required(
        p, "Timezone to pin (IANA name, e.g. Europe/Berlin)", "", _valid_zone, "That isn't an IANA zone name."
    )


def _float_ok(text: str, *, allow_blank: bool) -> bool:
    if not text:
        return allow_blank
    try:
        return float(text) > 0
    except ValueError:
        return False


def _session_budget_ok(text: str) -> bool:
    """Above 0 and written as the run scripts take it: `1e1` and `inf` are floats, but the install refuses them."""
    from scout.scripts.bootstrap import PLAIN_NUMBER

    return bool(PLAIN_NUMBER.fullmatch(text)) and float(text) > 0


def _flag_problem(opts: SetupOptions) -> str | None:
    """A flag the install would ignore or only fail on halfway, or None. The questions check their own answers."""
    from scout.scripts.connector_probes import normalize_connector_keys, resolve_registry

    if opts.timezone and not _valid_zone(opts.timezone):
        return f"--timezone {opts.timezone!r} isn't an IANA zone name (e.g. Europe/Berlin)."
    if opts.max_budget and not _session_budget_ok(opts.max_budget):
        return f"--max-budget {opts.max_budget!r} isn't a plain amount above 0 (e.g. 5.00)."
    known = set(resolve_registry(data_dir=opts.vault))
    unknown = normalize_connector_keys(_split(opts.connectors or "")) - known
    if unknown:
        return f"--connectors: unknown {', '.join(sorted(unknown))}. Known: {', '.join(sorted(known))}."
    return None


def _split(text: str) -> set[str]:
    return {part.strip() for part in text.split(",") if part.strip()}


# connector key → (the name people know it by, how to connect it when it isn't a claude.ai connector)
_TOOLS = {
    "slack": ("Slack", ""),
    "calendar": ("Google Calendar", ""),
    "email": ("Gmail", ""),
    "linear": ("Linear", ""),
    "drive": ("Google Drive", ""),
    "granola": ("Granola", ""),
    "fathom": ("Fathom", "add its MCP server to Claude Code"),
    "github": ("GitHub", "install GitHub's `gh` command, then run `gh auth login`"),
    "claude_sessions": ("Your Claude Code sessions on this computer", "none here yet"),
    "telegram": ("Telegram, to message you", "needs a bot first; see Scout's README"),
}
_ONLY_SENDS = {"telegram"}  # Scout writes to it; it has nothing to read
_CONNECT_HERE = "https://claude.ai/settings/connectors"
_PICK = "Type a number to turn a tool on or off, r to look again, or press enter to continue"
NO_TOOLS = "With no tool on, Scout has nothing to read, and its briefings will be close to empty."


def _tool_name(key: str) -> str:
    return _TOOLS.get(key, (key, ""))[0]


def _tool_hint(key: str, status: DetectStatus, on: bool) -> str:
    if status is DetectStatus.CONNECTED:
        return "" if on else " (connected, not on)"
    if status is DetectStatus.UNKNOWN:
        return " (couldn't check)"
    if status is DetectStatus.NEEDS_AUTH:
        return f" (sign in again at {_CONNECT_HERE}, or through /mcp in Claude Code)"
    return f" (not connected: {_TOOLS.get(key, ('', ''))[1] or 'connect it to Claude'})"


def _pick_connectors(p: Prompter, deps: SetupDeps, dets: dict[str, Detection], on: set[str]) -> set[str]:
    """Show every tool and let the owner turn them on and off. ``r`` checks again, for a tool connected meanwhile."""
    on = set(on)
    while True:
        names = sorted(dets)
        p.say("Tools Scout can read (✓ is on):")
        for i, k in enumerate(names, 1):
            p.say(f"  {i} [{'✓' if k in on else ' '}] {_tool_name(k)}{_tool_hint(k, dets[k].status, k in on)}")
        p.say(f"Missing one? Connect it at {_CONNECT_HERE}, then type r.")
        raw = p.ask(_PICK)
        if not raw:
            # The question is worth asking only where there was something to turn on.
            if on - _ONLY_SENDS or not names:
                return on
            p.say(NO_TOOLS)
            if p.confirm("Continue without any?", True):
                return on
            continue
        if raw.strip().lower() == "r":
            before = {k for k, d in dets.items() if d.status is DetectStatus.CONNECTED}
            dets = deps.detect_connectors()
            on |= {k for k, d in dets.items() if d.status is DetectStatus.CONNECTED} - before
            continue
        for part in raw.replace(",", " ").split():
            if part.isdigit() and 1 <= int(part) <= len(names):
                on ^= {names[int(part) - 1]}


_NEEDS = {"slack": ["user_slack_id"], "github": ["github_username", "github_repos"]}
_SLACK_ID = re.compile(r"[UW][A-Z0-9]+")


def _ask_input(p: Prompter, name: str) -> str:
    """One value a tool needs. Blank is allowed, and said out loud: Slack and GitHub find little without it."""
    while True:
        value = p.ask(_INPUTS[name][1]).strip()
        if name == "user_slack_id" and value and not _SLACK_ID.fullmatch(value):
            p.say("That isn't a member ID: it starts with U or W and has only capitals and digits, like U01AB2CD3EF.")
            continue
        if not value and name != "github_repos":
            tool = "slack" if name == "user_slack_id" else "github"
            p.say(
                f"  Without it Scout can't tell which {_tool_name(tool)} items are yours. Add it later with: "
                f"scoutctl connectors enable {tool} --input {name}=…"
            )
        return value


def _ask_inputs(p: Prompter, connectors: set[str], given: dict[str, str]) -> dict[str, str]:
    values = dict(given)
    for connector in sorted(connectors):
        for name in _NEEDS.get(connector, []):
            if not values.get(name):
                values[name] = _ask_input(p, name)
    return values


def _ask_connectors(p: Prompter, opts: SetupOptions, deps: SetupDeps, a: Answers) -> None:
    if opts.connectors is not None:
        a.connectors = _split(opts.connectors)
    else:
        dets = deps.detect_connectors()
        a.connectors = {k for k, d in dets.items() if d.status is DetectStatus.CONNECTED}
        if not opts.yes:
            a.connectors = _pick_connectors(p, deps, dets, a.connectors)
        elif not a.connectors - _ONLY_SENDS:
            p.say(f"{NO_TOOLS} Connect some at {_CONNECT_HERE}, then run `scoutctl connectors setup`.")
    values = {
        "user_slack_id": opts.slack_id,
        "github_username": opts.github_username,
        "github_repos": opts.github_repos,
    }
    if not opts.yes:
        values = _ask_inputs(p, a.connectors, values)
    a.slack_id, a.github_username, a.github_repos = (
        values["user_slack_id"],
        values["github_username"],
        values["github_repos"],
    )


SIGNED_OUT = "Claude Code isn't signed in on this computer, and Scout's runs use its login."


def _offer_sign_in(p: Prompter, opts: SetupOptions, deps: SetupDeps) -> None:
    """Before the questions: signed out, no tool shows as connected and every run fails at once."""
    if opts.yes or deps.has_token() or deps.signed_in() is not False:
        return
    p.say(SIGNED_OUT)
    try:
        if not p.confirm("Sign in now? It opens your browser", True):
            return
    except NoTerminal:  # every other answer came as a flag; the end of setup says it again
        return
    try:
        deps.sign_in()
    except (OSError, KeyboardInterrupt):  # Ctrl-C reaches the sign-in too: it ends that, not setup
        pass
    p.say("Signed in." if deps.signed_in() else "Still not signed in. You can finish setup and sign in after it.")


LIMITS_NOTE = (
    "Two limits keep Scout from using too much of your Claude plan. The dollar amounts are its own estimate, not a "
    "bill. Press enter to keep the usual ones."
)


def _gather(opts: SetupOptions, p: Prompter, deps: SetupDeps, managed_by: str) -> Answers | None:
    a = Answers()
    _offer_sign_in(p, opts, deps)
    git_name, git_email = deps.git_identity()
    if opts.yes:
        a.instance_name = opts.instance_name or "Scout"
        a.name, a.email = opts.name, opts.email
        if not a.name or not a.email:
            p.say(f"--yes needs --name and --email. Headless flags: {HEADLESS_FLAGS}")
            return None
    else:
        a.instance_name = opts.instance_name or p.ask("Name this Scout instance", "Scout")
        a.name = opts.name or _ask_required(p, "Your name", git_name, bool, "Scout needs a name for commits.")
        a.email = opts.email or _ask_required(
            p, "Your email", git_email, _email_ok, "That doesn't look like an email address."
        )
    a.timezone = _ask_timezone(p, opts, deps)
    _ask_connectors(p, opts, deps, a)
    if opts.yes:
        listing = deps.list_uncovered()
        names = [s["name"] for s in listing.get("servers") or []]
        if names:
            p.say(f"You also have {', '.join(names)} connected — run `scoutctl connectors setup` to add them.")
    else:
        a.drafts = offer_uncovered(p, deps)
    if not opts.yes and not (opts.max_budget and opts.daily_budget):
        p.say(LIMITS_NOTE)
    a.max_budget = opts.max_budget or (
        "5.00"
        if opts.yes
        else _ask_required(
            p,
            "Budget per session, USD",
            "5.00",
            _session_budget_ok,
            "Enter an amount above 0.",
        )
    )
    a.daily_budget = opts.daily_budget or (
        ""
        if opts.yes
        else _ask_required(
            p,
            f"Daily budget, USD (blank keeps {_DEFAULT_DAILY})",
            "",
            lambda v: _float_ok(v, allow_blank=True),
            "Enter an amount above 0, or leave it blank.",
        )
    )
    a.auto_update = _ask_auto_update(p, opts, managed_by)
    return a


_SIGN_IN = (
    "sign in first: in Claude Code run /mcp (or claude.ai ▸ Settings ▸ Connectors), "
    "then run `scoutctl connectors setup`."
)


_RETRY = "Retry with `scoutctl connectors setup`."
# Fixed copy per failed draft status. The draft's `message` (claude's stderr, or
# text a model wrote) is never echoed: it could carry a dead end to the user.
# Spec §4.2: `no_read_tools` and `invalid` both read as "couldn't find anything to read".
_DRAFT_FAILED = {
    "no_read_tools": "Scout couldn't find anything to read in {name} yet. " + _RETRY,
    "invalid": "Scout couldn't find anything to read in {name} yet. " + _RETRY,
    "timeout": "Drafting {name} took too long. " + _RETRY,
}
# A ready-made connector left out of a draft, by its `skipped[].reason`.
_SKIPPED = {
    "not_offered": "not available on this account, so Scout left it out.",
    "no_answer": "didn't answer, so Scout left it out for now. " + _RETRY,
}
_DRAFT_DIDNT_FINISH = "Drafting {name} didn't finish. " + _RETRY
# C0 and C1 control characters (ESC, BEL, CR, CSI …): model-written text must not
# drive the terminal (colours, cursor moves, OSC title or hyperlink sequences).
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def strip_controls(text: object) -> str:
    """``text`` as a string with every C0/C1 control character removed."""
    return _CONTROL_RE.sub("", str(text))


def offer_uncovered(p: Prompter, deps: SetupDeps) -> list[KeptDraft]:
    """Offer every connected server no connector reads; return the drafts the user keeps."""
    listing = deps.list_uncovered()
    if listing.get("error"):
        p.say(f"Couldn't list your other connected tools ({listing['error']}). Run `scoutctl connectors setup` later.")
        return []
    servers = listing.get("servers") or []
    if not servers:
        return []
    p.say("Also connected: " + ", ".join(s["name"] for s in servers) + ".")
    kept: list[KeptDraft] = []
    kept_keys: set[str] = set()  # not in the vault until apply_drafts, so each draft is told
    for s in servers:
        name = s["name"]
        if s["status"] != "connected":
            p.say(f"  {name}: {_SIGN_IN}")
            continue
        ready = s.get("ready_made")
        parts = f" ({', '.join(c['display_name'] for c in ready['connectors'])})" if ready else ""
        if not p.confirm(f"  Add {name}{parts}?", True):
            continue
        p.say("    checking your account…" if ready else "    drafting (about 30 s)…")
        result = deps.draft(name, set(kept_keys))
        status = result.get("status")
        if status == "needs_auth":
            p.say(f"    {name}: {_SIGN_IN}")
            continue
        if status != "drafted":
            p.say("    " + _DRAFT_FAILED.get(str(status), _DRAFT_DIDNT_FINISH).format(name=name))
            continue
        for x in result.get("skipped", []):
            p.say(f"    {x['display_name']}: {_SKIPPED[x['reason']]}")
        summary = {x["key"]: x for x in result.get("summary", [])}
        for d in result.get("definitions", []):
            label = strip_controls(d["display_name"])
            if d["key"] in kept_keys:
                p.say(
                    f"    {label}: a connector named {d['key']} is already in this setup. "
                    "Retry with `scoutctl connectors setup` after setup."
                )
                continue
            line = summary.get(d["key"], {})
            p.say(f"    {label} · {strip_controls(line.get('scans', ''))} · {strip_controls(line.get('looks_up', ''))}")
            inputs = {n: p.ask(f"    {n.replace('_', ' ')} for {label}") for n in d.get("needs_user_input", [])}
            if p.confirm("    Keep it?", True):
                kept.append(KeptDraft(d, inputs))
                kept_keys.add(d["key"])
    return kept


def apply_drafts(drafts: list[KeptDraft], p: Prompter, deps: SetupDeps) -> int:
    """Add each kept draft with `custom add`; return how many are live."""
    applied = 0
    for k in drafts:
        out = deps.add_custom(k.definition, k.inputs)
        label = strip_controls(k.definition.get("display_name", k.definition.get("key", "")))
        status = out.get("status")
        if status in ("applied", "unchanged"):
            applied += 1
            p.say(f"  Added {label}.")
        elif status == "busy":
            p.say(f"  {label}: a Scout session is running. Run `scoutctl connectors setup` again when it finishes.")
        else:
            issues = "; ".join(f"{i['path']}: {i['message']}" for i in out.get("issues", []))
            p.say(f"  {label}: {out.get('message') or status}{(' — ' + issues) if issues else ''}")
    return applied


def run_connectors_setup(vault: Path, p: Prompter, deps: SetupDeps) -> int:
    """`scoutctl connectors setup`: turn Scout's own connectors on or off, then offer the "Also connected" tools."""
    if not (vault / "scout-config.yaml").exists():
        p.say(f"No Scout vault at {vault}. Set Scout up first: run `scoutctl setup`.")
        return 2
    try:
        before = deps.enabled()
        dets = {k: d for k, d in deps.detect_connectors().items() if k in _TOOLS}
        chosen = _pick_connectors(p, deps, dets, before & set(dets))
        on, off = chosen - before, (before & set(dets)) - chosen
        inputs = _ask_inputs(p, on, deps.stored_inputs()) if on else {}
    except (EOFError, KeyboardInterrupt):
        p.say("Nothing was changed.")
        return 1
    code = _change_connectors(p, deps, on, off, inputs) if on or off else 0
    try:
        kept = offer_uncovered(p, deps)
    except (EOFError, KeyboardInterrupt):
        p.say("No other tool was added." if on or off else CANCELLED)
        return 1
    apply_drafts(kept, p, deps)
    if not (on or off or kept):
        p.say("Nothing changed.")
    return code


def _change_connectors(p: Prompter, deps: SetupDeps, on: set[str], off: set[str], inputs: dict[str, str]) -> int:
    asked = {name for key in on for name in _NEEDS.get(key, [])}
    out = deps.change_connectors(on, off, {k: v for k, v in inputs.items() if v and k in asked})
    if out.get("status") in ("applied", "unchanged", "deferred", "conflict"):
        for verb, keys in (("On", on), ("Off", off)):
            if keys:
                p.say(f"{verb}: {', '.join(_tool_name(k) for k in sorted(keys))}.")
        p.say(str(out.get("message") or ""))
        return 0
    if out.get("status") == "busy":
        p.say("A Scout session is running, so nothing was changed. Run this again when it finishes.")
        return 4
    issues = "; ".join(i["message"] for i in out.get("issues", []))
    p.say(f"Nothing was changed: {issues or out.get('message') or out.get('status')}")
    return 1


def _in_plugin_cache(ptr: EnginePointer) -> bool:
    """The pointer's engine is a Claude Code plugin-cache copy (what install.sh runs)."""
    cache = (Path.home() / ".claude" / "plugins" / "cache").resolve()
    return any(Path(x).resolve().is_relative_to(cache) for x in (ptr.python, ptr.engine_root))


def _upgrade_managed_by(opts: SetupOptions, ptr: EnginePointer | None) -> str | None:
    """The --managed-by an upgrade passes, or None to leave the vault's engine alone.

    A recorded manager is never taken over by --managed-by (install.sh passes
    it on every re-run). It is passed explicitly, not as `preserve`: across
    interpreters `preserve` resolves to unknown. install.sh and claude-code
    engines live in a per-version plugin-cache venv, so after a release the
    pointer names another python yet is the same install.
    """
    requested = opts.managed_by or "preserve"
    if ptr is None:
        return requested
    if ptr.python == str(Path(sys.executable).absolute()):
        return requested if ptr.managed_by == "unknown" else ptr.managed_by
    if ptr.managed_by in ("install.sh", "claude-code"):
        return ptr.managed_by
    if ptr.managed_by == "unknown" and _in_plugin_cache(ptr):
        return requested
    return None


def _say_engine_kept(p: Prompter, opts: SetupOptions, ptr: EnginePointer) -> None:
    """The vault's recorded engine is another one: leave it, and say how to change that."""
    from scout.scripts.install_schedule_plist import resolve_scoutctl_bin

    env = f"SCOUT_DATA_DIR={shlex.quote(str(opts.vault))}"
    p.say(
        f"Found your vault at {opts.vault}. Its engine is managed by {ptr.managed_by} ({ptr.engine_root}), "
        "so this run leaves it and the scheduled runs as they are."
    )
    p.say(f"  To upgrade that engine: {env} {shlex.quote(ptr.scoutctl)} bootstrap upgrade")
    p.say(
        f"  To move the vault to this engine instead: {env} {shlex.quote(str(resolve_scoutctl_bin()))} "
        f"bootstrap upgrade --managed-by {opts.managed_by or 'claude-code'}"
    )


def _set_daily_budget(answers: Answers, p: Prompter, deps: SetupDeps) -> None:
    """Write the daily budget, then name both caps: they are different numbers (#229).

    ``--max-budget`` caps one session (``claude --max-budget-usd``); the daily
    budget is what the budget check gates on. A failed write is said out loud,
    because the budget check would otherwise run on its default unannounced.
    """
    daily = f"{_DEFAULT_DAILY} per day (the default)"
    if answers.daily_budget:
        if deps.invoke(["budget", "set", "--daily-usd", answers.daily_budget]) == 0:
            daily = f"${answers.daily_budget} per day"
        else:
            p.say(
                f"Couldn't save the daily budget; scheduled runs use {_DEFAULT_DAILY} a day until you run: "
                f"scoutctl budget set --daily-usd {answers.daily_budget}"
            )
    p.say(f"Budget: ${answers.max_budget} per session, {daily}.")


LOGIN_NOTE = (
    "Scheduled runs use your Claude login. When it runs out, `scoutctl health` says so; sign in again with: "
    "claude auth login"
)


def _first_briefing(opts: SetupOptions, p: Prompter, deps: SetupDeps, *, reads_something: bool) -> None:
    """The end of setup: start the first briefing or say when it comes, and where to look for it."""
    ready = deps.has_token() or deps.signed_in() is not False
    first = opts.first_run
    if first is None:
        first = False
        if ready and not opts.yes:
            try:
                first = p.confirm("Run your first briefing now?", reads_something)
            except (NoTerminal, EOFError, KeyboardInterrupt):
                # Something was already written (bootstrap ran above): not a cancel, just "no" to one optional,
                # final question. No terminal (every answer came as a flag) reads the same way.
                first = False
    slot = deps.first_briefing_slot()
    if not ready:
        p.say(f"{SIGNED_OUT} Until you run `claude auth login`, no briefing can run.")
    if first and slot:
        if deps.invoke(["schedule", "fire-now", slot]) == 0:
            p.say(
                "Your first briefing is running in the background, and you can close this window. It takes a while: "
                "Scout reads your tools first."
            )
            p.say(f"  Your list will be in {opts.vault / 'action-items'}, one file for each day.")
            p.say("  To see how the run went: scoutctl runs")
        return
    if first:
        p.say("No briefing slot in your schedule; the first scheduled run will be the first briefing.")
    elif opts.no_jobs:
        p.say("No scheduled jobs were installed (--no-jobs); runs start only when you fire them.")
    else:
        when = deps.next_briefing()
        p.say(f"Your first briefing is scheduled for {when}." if when else "No briefing is in your schedule.")
        p.say(f"  Your list will be in {opts.vault / 'action-items'}, one file for each day.")
    if slot:
        p.say(f"  To run it sooner: scoutctl schedule fire-now {slot}")


def run_setup(opts: SetupOptions, prompter: Prompter, deps: SetupDeps) -> int:
    p = prompter
    ptr = deps.pointer()
    if ptr is not None and ptr.managed_by == "scout-app":
        p.say("Scout.app manages this engine — open Scout.app to set up or change Scout.")
        return 2
    plan = deps.plan(opts.vault)
    if plan.action is AutoAction.REFUSED:
        p.say(f"Can't set up Scout in {opts.vault}: {plan.reason}")
        return 2
    if plan.action is AutoAction.UPGRADE:
        managed_by = _upgrade_managed_by(opts, ptr)
        if managed_by is None:
            assert ptr is not None  # only a pointer to another engine is left alone
            _say_engine_kept(p, opts, ptr)
            return 0
        p.say(f"Found your vault at {opts.vault}, upgrading.")
        upgrade_argv = ["bootstrap", "auto", "--no-interactive", "--yes", "--managed-by", managed_by]
        if opts.claude_bin:
            upgrade_argv += ["--claude-bin", opts.claude_bin]
        if opts.no_jobs:
            upgrade_argv.append("--no-jobs")
        code = deps.invoke([*upgrade_argv, *_auto_update_flag(opts.auto_update)])
        if code in (0, 1):
            p.say("To change which tools Scout reads: scoutctl connectors setup")
        return code
    if not opts.no_jobs and deps.cron_missing():
        # Before the questions: the jobs stage would fail with the vault half made and the answers lost.
        from scout.scripts.install_cron import NO_CRONTAB

        p.say(f"Can't set up Scout yet: {NO_CRONTAB}. To set up without scheduled runs, pass --no-jobs.")
        return 2
    if problem := _flag_problem(opts):
        p.say(problem)
        return 2
    install_managed_by = opts.managed_by or "claude-code"
    if plan.reason == TRY_FOLDER_REASON:
        p.say(f"Found the Scout folder `scoutctl try` started in {opts.vault}; finishing it.")
    try:
        answers = _gather(opts, p, deps, install_managed_by)
    except NoTerminal:
        p.say(f"No terminal to ask questions on. Run it headless: scoutctl setup {HEADLESS_FLAGS}")
        return 2
    except (EOFError, KeyboardInterrupt):
        p.say(CANCELLED)
        return 1
    if answers is None:
        return 2
    install_argv = auto_argv(answers, install_managed_by)
    if opts.claude_bin:
        install_argv += ["--claude-bin", opts.claude_bin]
    if opts.no_jobs:
        install_argv.append("--no-jobs")
    code = deps.invoke(install_argv)
    if code not in (0, 1):
        return code
    _set_daily_budget(answers, p, deps)
    apply_drafts(answers.drafts, p, deps)
    if not deps.has_token():
        p.say(LOGIN_NOTE)
    if not opts.no_jobs and deps.cron_stopped():
        from scout.scripts.install_cron import CRON_STOPPED

        p.say(CRON_STOPPED)
    _first_briefing(opts, p, deps, reads_something=bool(answers.connectors - _ONLY_SENDS or answers.drafts))
    return code
