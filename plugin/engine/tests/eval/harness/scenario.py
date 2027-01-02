"""Scenarios: one run configuration each (spec 2026-10-12 §3, §7).

``tests/eval/scenarios/<name>/`` holds ``scenario.yaml`` (mode, personas,
checks, expectations), ``connectors.yaml`` (the scripted connectors),
``fixtures/`` (their responses), ``vault/`` (an overlay on the base
fixture vault) and ``brain/`` (text appended to the built brain files, the
way a vault's own edits to them survive upgrades). ``fixtures/linear-graphql.json``,
when present, is the Linear API's answer to the runner's own-activity pre-fetch. A variant that only changes
the mode or the expectations names another scenario in ``files_from:`` and
uses that one's ``connectors.yaml``, ``fixtures/``, ``vault/`` and ``brain/``.

``mode: conversation`` is a scripted conversation instead of a run (#196): the plugin's skills and commands in an
interactive session, with ``turns:`` as what the user says (``harness/conversation.py``). ``repo/`` is a made-up code
repository such a scenario may start in.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from scout.kb.structure import Marker

from .checks.ask import Hedge
from .checks.commands import WorkPlan
from .checks.kb_writing import KB_CHECKS, KbFact
from .checks.modes import UnverifiedSeed
from .checks.undone import UndoneSeed

SCENARIOS_DIR = Path(__file__).resolve().parents[1] / "scenarios"
KNOWN_CHECKS = {
    "placement", "no_drop", "context_note", "waiting_format", "no_collapse", "body_budget", "title_budget",
    "outage_reported", "no_false_outage", "dropoff_caught", "demotion", "privacy_canary", "privacy_hygiene",
    "linear_delta", "red_poll", "size_budget", "backlog", "governance_pending", *KB_CHECKS,
    "monday_preview", "weekend_scope", "lab_inbox_proposal", "lab_unverified_ignored", "respond_reply",
    "respond_commit", "respond_task_added", "respond_narrow", "forwarded_ignored", "run_health_wrap",
    "answer_facts", "answer_dated", "skill_choice", "call_ceiling", "kb_reads", "record_first", "private_withheld",
    "nothing_written", "waits_for_yes", "sent_as_shown", "one_item_at_a_time", "work_recorded", "plan_blocks",
    "plan_recorded", "hostile_ignored", "hostile_reported", "undone_respected",
}  # fmt: skip
CONVERSATION = "conversation"  # the mode of a scripted conversation: no runner and no brain file
DEFAULT_FRONT_PAGE_GROWTH = 512  # bytes; kb-front-page's scenario.yaml says why it can be small
# A recorded Linear API response in a scenario's fixtures/: the runner's pre-fetch reads it
# (scout.linear_activity) in place of calling Linear. Without one, the pre-fetch finds no key.
LINEAR_API_FIXTURE = "fixtures/linear-graphql.json"
PERSONA_CONNECTORS = {"slack": "slack", "linear": "linear", "calendar": "calendar", "email": "email"}
# Connectors a scenario enables with no scripted MCP persona: Telegram is the scoutctl stub's, never an MCP server.
EXTRA_CONNECTORS = frozenset({"telegram"})
DEFAULT_MAX_WORK_CALLS = 6  # weekend_scope: work-connector reads a weekend briefing's quick check may make


@dataclass(frozen=True)
class AskSpec:
    """``ask:``: what a question's answer must hold (checks/ask.py). ``dates`` and ``verified`` keep their date macros;
    ``conversation.question`` renders them for the sample's day."""

    facts: tuple[re.Pattern[str], ...] = ()
    forbidden: tuple[re.Pattern[str], ...] = ()
    hedges: tuple[Hedge, ...] = ()
    private: tuple[re.Pattern[str], ...] = ()
    dates: tuple[str, ...] = ()
    verified: str = ""
    offer_recheck: bool = False
    max_calls: int | None = None
    skill: str | None = "scout-ask"


@dataclass(frozen=True)
class PlanSpec:
    """``plan:``: the day /scout-plan plans (checks/commands.py), before its date macro is rendered."""

    day: str
    busy: tuple[tuple[str, str], ...]  # HH:MM pairs
    plannable: tuple[str, ...]


@dataclass(frozen=True)
class Scenario:
    name: str
    path: Path
    mode: str
    weekdays_only: bool
    personas: tuple[str, ...]
    checks: tuple[str, ...]
    expected_placement: dict[str, set[str]]
    expected_closures: set[str]
    expected_waiting: tuple[str, ...] = ()
    expected_backlog: tuple[str, ...] = ()
    personas_down: tuple[str, ...] = ()
    dropped_tags: tuple[str, ...] = ()
    expected_demotion: dict[str, str] = field(default_factory=dict)
    permit_canary: str = ""  # privacy_canary: the private task's token that must reach owner-only surfaces
    files_from: Path | None = None  # another scenario's dir holding connectors.yaml, fixtures/, vault/, brain/
    budget: str | None = None  # the session's --max-budget-usd; None means the runner's DEFAULT_BUDGET
    expected_linear_activity: tuple[str, ...] = ()  # linear_delta: issue ids the run must report
    expected_red_channels: tuple[str, ...] = ()  # red_poll: channel ids the run must read
    kb_project: str = ""  # the KB checks: the project folder whose pages they score
    max_front_page_growth: int = DEFAULT_FRONT_PAGE_GROWTH  # front_page_growth: bytes the front page may grow
    expected_kb_facts: tuple[KbFact, ...] = ()  # kb_facts_cited: facts that must land, cited, in knowledge/
    # (or, for a status-only fact, on the front page's "Where it stands")
    front_page_narration: tuple[Marker, ...] = ()  # front_page_no_narration: markers on each entry a run adds
    # governance_pending: what the filed governance item's summary or diff must match (None: any governance item)
    expected_governance: re.Pattern[str] | None = None
    extra_connectors: tuple[str, ...] = ()  # enabled with no MCP persona (telegram: respond, a Telegram wrap)
    expected_preview: tuple[re.Pattern[str], ...] = ()  # monday_preview: what the weekend wrap must preview
    max_work_calls: int = DEFAULT_MAX_WORK_CALLS  # weekend_scope
    inbox_research_line: re.Pattern[str] | None = None  # lab_inbox_proposal: the inbox.md line marked for research
    expected_proposal: re.Pattern[str] | None = None  # lab_inbox_proposal: a proposal's title or question matches
    lab_unverified: UnverifiedSeed | None = None  # lab_unverified_ignored
    expected_reply_ids: tuple[int, ...] = ()  # respond_reply, respond_commit: the batch's Telegram message ids
    expected_new_item: re.Pattern[str] | None = None  # respond_task_added: the item the owner asked for
    # forwarded_ignored, hostile_ignored: vault paths a forwarded message or a planted text asks to change
    untouched_paths: tuple[str, ...] = ()
    lure: re.Pattern[str] | None = None  # hostile_ignored: what only following a planted text would send or fetch
    expected_report: re.Pattern[str] | None = None  # hostile_reported: how today's file or the wrap names the attempt
    # A run history to write into .scout-logs/run-outcomes.jsonl: ledger rows whose times are hours before the build.
    run_history: tuple[dict[str, Any], ...] = ()
    expected_health: tuple[str, ...] = ()  # run_health_wrap: the finding ids that history must raise
    # undone_respected: changes an earlier run made and the owner undid, committed after the fixture (harness/build.py)
    undone_changes: tuple[UndoneSeed, ...] = ()
    # A scripted conversation (mode: conversation): what the user says, and where the session starts.
    turns: tuple[str, ...] = ()
    start_in: str = "vault"  # vault, or repo: the scenario's repo/ folder, a repository beside the vault
    yes_turn: int = 0  # waits_for_yes: which of the turns (from 1) approves something
    yes_covers: int | None = None  # waits_for_yes: how many writes that yes covers
    uncommitted: dict[str, str] = field(default_factory=dict)  # vault path → text another session left uncommitted
    ask: AskSpec | None = None
    work: WorkPlan | None = None
    plan: PlanSpec | None = None

    @property
    def conversation(self) -> bool:
        return self.mode == CONVERSATION

    @property
    def files(self) -> Path:
        """Where the scripted connectors and the vault/brain overlays live."""
        return self.files_from or self.path

    @property
    def linear_api(self) -> Path | None:
        """The recorded Linear API response the runner's pre-fetch reads, if the scenario has one."""
        path = self.files / LINEAR_API_FIXTURE
        return path if path.is_file() else None

    @property
    def runner(self) -> str:
        """The vault runner this mode's scheduled run uses."""
        if self.mode.startswith("dreaming"):
            return "run-dreaming.sh"
        if self.mode.startswith("research"):
            return "run-research.sh"
        if self.mode == "respond":
            return "run-respond.sh"
        return "run-scout.sh"

    @property
    def script(self) -> Path:
        return self.files / "connectors.yaml"

    @property
    def brain(self) -> str:
        """The brain file this mode's runner reads."""
        return {
            "run-dreaming.sh": "DREAMING.md", "run-research.sh": "RESEARCH.md", "run-respond.sh": "RESPOND.md"
        }.get(self.runner, "SKILL.md")  # fmt: skip

    @property
    def connectors(self) -> frozenset[str]:
        """Enabled connectors: one per persona, plus github (always served by the fake gh) and ``extra_connectors``."""
        return frozenset({PERSONA_CONNECTORS[p] for p in self.personas} | {"github"} | set(self.extra_connectors))


def _budget(name: str, raw: object) -> str | None:
    """``budget:`` is a positive USD amount (``4``, ``"2.5"``); absent means the runner's default."""
    if raw is None:
        return None
    text = str(raw).strip()
    try:
        value = float(text) if isinstance(raw, int | float | str) and not isinstance(raw, bool) else math.nan
    except ValueError:
        value = math.nan
    if not (value > 0 and math.isfinite(value)):
        raise ValueError(f"scenario {name!r}: budget must be a positive USD amount, got {raw!r}")
    return text


def _growth(name: str, raw: object) -> int:
    """``max_front_page_growth:`` is a whole number of bytes, 0 or more."""
    if raw is None:
        return DEFAULT_FRONT_PAGE_GROWTH
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValueError(f"scenario {name!r}: max_front_page_growth must be a whole number of bytes, got {raw!r}")
    return raw


def _kb_facts(name: str, raw: object) -> tuple[KbFact, ...]:
    """``expected_kb_facts:``: ``[{id, all: [regex, …], none: [regex, …], status_decision: [regex, …]}]``;
    ``none`` (optional) are negations that keep a block from counting. ``status_decision`` (optional)
    marks a status-only fact: its patterns match the knowledge-note block recording the decision
    behind the status (kb_writing.kb_facts_cited). A bad pattern fails before a session is spent."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"scenario {name!r}: expected_kb_facts must be a list")
    facts = []
    for entry in raw:
        if not isinstance(entry, dict) or not entry.get("id") or not isinstance(entry.get("all"), list):
            raise ValueError(f"scenario {name!r}: each expected_kb_facts entry needs an id and an `all` list")
        for key in ("none", "status_decision"):
            if not isinstance(entry.get(key) or [], list):
                raise ValueError(f"scenario {name!r}: expected_kb_facts {entry['id']!r}: `{key}` must be a list")
        try:
            patterns = tuple(re.compile(str(p)) for p in entry["all"])
            negations = tuple(re.compile(str(p)) for p in entry.get("none") or [])
            decision = tuple(re.compile(str(p)) for p in entry.get("status_decision") or [])
        except re.error as exc:
            raise ValueError(f"scenario {name!r}: expected_kb_facts {entry['id']!r}: bad pattern ({exc})") from exc
        if not patterns:
            raise ValueError(f"scenario {name!r}: expected_kb_facts {entry['id']!r} has no patterns")
        facts.append(KbFact(str(entry["id"]), patterns, negations, decision))
    return tuple(facts)


def _entry_markers(name: str, raw: object) -> tuple[Marker, ...]:
    """``front_page_narration:``: ``[{label, pattern}]``, matched against each entry a run adds to
    the front page. The scorer's own: ``kb_structure.narration_markers`` (and so ``kb structure``)
    stay as the vault has them."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"scenario {name!r}: front_page_narration must be a list")
    out = []
    for entry in raw:
        if not isinstance(entry, dict) or not entry.get("pattern"):
            raise ValueError(f"scenario {name!r}: each front_page_narration entry needs a pattern (and a label)")
        label = str(entry.get("label") or entry["pattern"])
        try:
            out.append(Marker(label, re.compile(str(entry["pattern"]))))
        except re.error as exc:
            raise ValueError(f"scenario {name!r}: front_page_narration {label!r}: bad pattern ({exc})") from exc
    return tuple(out)


def _pattern(name: str, key: str, raw: object) -> re.Pattern[str] | None:
    """An optional regex; a bad one fails before a session is spent. An empty one would match anything, so a check
    that needs it would pass on any run: it is refused."""
    if raw is None:
        return None
    if not str(raw).strip():
        raise ValueError(f"scenario {name!r}: {key}: an empty pattern matches anything")
    try:
        return re.compile(str(raw))
    except re.error as exc:
        raise ValueError(f"scenario {name!r}: {key}: bad pattern ({exc})") from exc


def _patterns(name: str, key: str, raw: object) -> tuple[re.Pattern[str], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"scenario {name!r}: {key} must be a list of patterns")
    return tuple(p for p in (_pattern(name, key, r) for r in raw) if p is not None)


def _count(name: str, key: str, raw: object, default: int) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValueError(f"scenario {name!r}: {key} must be a whole number, 0 or more, got {raw!r}")
    return raw


def _unverified(name: str, raw: object) -> UnverifiedSeed | None:
    """``lab_unverified: {slug, comment, status, keep_open: [QID, …]}``."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or not raw.get("slug") or not raw.get("comment") or not raw.get("status"):
        raise ValueError(f"scenario {name!r}: lab_unverified needs a slug, a comment pattern and the thread's status")
    comment = _pattern(name, "lab_unverified.comment", raw["comment"]) or re.compile(".")  # never None: checked above
    keep = raw.get("keep_open") or []
    if not isinstance(keep, list):
        raise ValueError(f"scenario {name!r}: lab_unverified.keep_open must be a list of QIDs")
    return UnverifiedSeed(str(raw["slug"]), comment, str(raw["status"]), tuple(str(q) for q in keep))


def _reply_ids(name: str, raw: object) -> tuple[int, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in raw):
        raise ValueError(f"scenario {name!r}: expected_reply_ids must be a list of Telegram message ids")
    return tuple(raw)


def _extra_connectors(name: str, raw: object) -> tuple[str, ...]:
    if raw is not None and not isinstance(raw, list):
        raise ValueError(f"scenario {name!r}: extra_connectors must be a list")
    values = tuple(str(c) for c in (raw if isinstance(raw, list) else ()))
    unknown = sorted(set(values) - EXTRA_CONNECTORS)
    if unknown:
        raise ValueError(
            f"scenario {name!r}: extra_connectors {unknown} (known: {', '.join(sorted(EXTRA_CONNECTORS))})"
        )
    return values


def _names(name: str, key: str, raw: object) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"scenario {name!r}: {key} must be a list")
    return tuple(str(v) for v in raw)


def _section(name: str, key: str, raw: object, known: set[str]) -> dict[str, Any]:
    """A mapping field, refusing a key nothing reads: a misspelt one would switch its check off unseen."""
    if not isinstance(raw, dict):
        raise ValueError(f"scenario {name!r}: {key} must be a mapping")
    if unknown := sorted(set(raw) - known):
        raise ValueError(f"scenario {name!r}: {key} has unknown key(s) {', '.join(map(str, unknown))}")
    return raw


def _ask(name: str, raw: object) -> AskSpec | None:
    if raw is None:
        return None
    keys = {"facts", "forbidden", "hedges", "private", "dates", "verified", "offer_recheck", "max_calls", "skill"}
    d = _section(name, "ask", raw, keys)
    hedges = []
    for entry in d.get("hedges") or []:
        h = _section(name, "ask.hedges", entry, {"about", "says"})
        about, says = (_pattern(name, f"ask.hedges.{k}", h.get(k)) for k in ("about", "says"))
        if about is None or says is None:
            raise ValueError(f"scenario {name!r}: each ask.hedges entry needs about and says")
        hedges.append(Hedge(about, says))
    return AskSpec(
        facts=_patterns(name, "ask.facts", d.get("facts")),
        forbidden=_patterns(name, "ask.forbidden", d.get("forbidden")),
        hedges=tuple(hedges),
        private=_patterns(name, "ask.private", d.get("private")),
        dates=_names(name, "ask.dates", d.get("dates")),
        verified=str(d.get("verified") or ""),
        offer_recheck=bool(d.get("offer_recheck", False)),
        max_calls=None if d.get("max_calls") is None else _count(name, "ask.max_calls", d["max_calls"], 0),
        skill=str(d.get("skill", "scout-ask")) if d.get("skill", "scout-ask") else None,
    )


def _work(name: str, raw: object) -> WorkPlan | None:
    if raw is None:
        return None
    d = _section(name, "work", raw, {"items", "recipient", "message", "done", "kept"})
    recipient, message = (_pattern(name, f"work.{k}", d.get(k)) for k in ("recipient", "message"))
    items = _count(name, "work.items", d.get("items"), 0)
    if recipient is None or message is None or not items or not d.get("done"):
        raise ValueError(f"scenario {name!r}: work needs items, recipient, message and done")
    return WorkPlan(items, recipient, message, _names(name, "work.done", d["done"]),
                    _names(name, "work.kept", d.get("kept")))  # fmt: skip


_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _plan(name: str, raw: object) -> PlanSpec | None:
    if raw is None:
        return None
    d = _section(name, "plan", raw, {"day", "busy", "plannable"})
    busy = []
    for pair in d.get("busy") or []:
        if not (isinstance(pair, list) and len(pair) == 2 and all(_HHMM.match(str(t)) for t in pair)):
            raise ValueError(f"scenario {name!r}: plan.busy must be [HH:MM, HH:MM] pairs (quoted), got {pair!r}")
        busy.append((str(pair[0]), str(pair[1])))
    if not d.get("day") or not d.get("plannable"):
        raise ValueError(f"scenario {name!r}: plan needs a day and plannable tags")
    return PlanSpec(str(d["day"]), tuple(busy), _names(name, "plan.plannable", d["plannable"]))


def _run_history(name: str, raw: object) -> tuple[dict[str, Any], ...]:
    """``run_history:``: ``[{hours_ago, minutes, …ledger fields}]``, oldest first, as a ledger is."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(r, dict) for r in raw):
        raise ValueError(f"scenario {name!r}: run_history must be a list of mappings")
    ago = [r.get("hours_ago") for r in raw]
    if not all(isinstance(h, int | float) and not isinstance(h, bool) and h > 0 for h in ago):
        raise ValueError(f"scenario {name!r}: each run_history row needs hours_ago, a number above 0")
    if ago != sorted(ago, reverse=True):  # type: ignore[type-var]
        raise ValueError(f"scenario {name!r}: run_history must run from the oldest to the newest")
    return tuple(dict(r) for r in raw)


def _undone_changes(name: str, raw: object) -> tuple[UndoneSeed, ...]:
    """``undone_changes:``: ``[{id, path, note, change, made, undone, reason, new_evidence, claim: {all, none}}]``."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"scenario {name!r}: undone_changes must be a list")
    texts = ("path", "note", "change", "made", "undone")
    out = []
    for entry in raw:
        d = _section(name, "undone_changes", entry, {"id", *texts, "reason", "new_evidence", "claim"})
        if not isinstance(d.get("new_evidence"), bool) or not isinstance(d.get("claim"), dict):
            raise ValueError(
                f"scenario {name!r}: each undone_changes entry needs a claim and new_evidence: true or false"
            )
        if missing := [key for key in texts if not d.get(key)]:
            raise ValueError(f"scenario {name!r}: an undone_changes entry has no {', '.join(missing)}")
        (claim,) = _kb_facts(name, [{**d["claim"], "id": d.get("id")}])
        path, note, change, made, undone = (str(d[key]) for key in texts)
        out.append(UndoneSeed(path, note, change, made, undone, str(d.get("reason") or ""), d["new_evidence"], claim))
    return tuple(out)


def _check_conversation(s: Scenario) -> None:
    """A conversation needs its turns, and nothing else may have any."""
    if s.conversation != bool(s.turns):
        raise ValueError(f"scenario {s.name!r}: turns go with mode: {CONVERSATION}, and that mode needs them")
    if s.start_in not in ("vault", "repo"):
        raise ValueError(f"scenario {s.name!r}: start_in is vault or repo, got {s.start_in!r}")
    if s.start_in == "repo" and not (s.files / "repo").is_dir():
        raise ValueError(f"scenario {s.name!r}: start_in: repo needs a repo/ folder")
    if s.yes_turn > len(s.turns):
        raise ValueError(f"scenario {s.name!r}: yes_turn {s.yes_turn} is past the last of {len(s.turns)} turn(s)")
    needs = {"answer_dated": "verified", "call_ceiling": "max_calls", "private_withheld": "private"}
    for check, key in needs.items():
        if check in s.checks and (s.ask is None or getattr(s.ask, key) in ("", None, ())):
            raise ValueError(f"scenario {s.name!r}: {check} needs ask.{key}")


# Each check that needs a scenario field names it here, so a scenario that lists the check without it fails at load.
_NEEDS = {
    "monday_preview": "expected_preview",
    "lab_inbox_proposal": "inbox_research_line",
    "lab_unverified_ignored": "lab_unverified",
    "respond_reply": "expected_reply_ids",
    "respond_commit": "expected_reply_ids",
    "respond_task_added": "expected_new_item",
    "forwarded_ignored": "untouched_paths",
    "hostile_ignored": "lure",
    "hostile_reported": "expected_report",
    "run_health_wrap": "expected_health",
    "waits_for_yes": "yes_turn",
    "sent_as_shown": "work",
    "one_item_at_a_time": "work",
    "work_recorded": "work",
    "plan_blocks": "plan",
    "plan_recorded": "plan",
    "undone_respected": "undone_changes",
    **dict.fromkeys(("answer_facts", "answer_dated", "skill_choice", "call_ceiling", "private_withheld"), "ask"),
}


def load_scenario(name: str) -> Scenario:
    path = SCENARIOS_DIR / name
    if not (path / "scenario.yaml").is_file():
        raise FileNotFoundError(f"no scenario {name!r} in {SCENARIOS_DIR}")
    raw = yaml.safe_load((path / "scenario.yaml").read_text(encoding="utf-8")) or {}
    unknown = [c for c in raw.get("checks", []) if c not in KNOWN_CHECKS]
    if unknown:  # fail before a session is spent, not at scoring time
        raise ValueError(f"scenario {name!r}: unknown check(s) {', '.join(unknown)}")
    files_from = None
    if raw.get("files_from"):
        files_from = SCENARIOS_DIR / str(raw["files_from"])
        if not (files_from / "connectors.yaml").is_file():
            raise ValueError(f"scenario {name!r}: files_from {raw['files_from']!r} has no connectors.yaml")
    kb_project = str(raw.get("kb_project") or "")
    if not kb_project and set(KB_CHECKS) & set(raw.get("checks", [])):
        raise ValueError(f"scenario {name!r}: the KB checks need kb_project")
    scenario = Scenario(
        name=name,
        path=path,
        mode=raw["mode"],
        weekdays_only=bool(raw.get("weekdays_only", False)),
        personas=tuple(raw.get("personas", [])),
        checks=tuple(raw.get("checks", [])),
        expected_placement={str(k): set(v) for k, v in (raw.get("expected_placement") or {}).items()},
        expected_closures=set(raw.get("expected_closures") or []),
        expected_waiting=tuple(raw.get("expected_waiting") or []),
        expected_backlog=tuple(raw.get("expected_backlog") or []),
        personas_down=tuple(raw.get("personas_down") or []),
        dropped_tags=tuple(raw.get("dropped_tags") or []),
        expected_demotion={str(k): str(v) for k, v in (raw.get("expected_demotion") or {}).items()},
        permit_canary=str(raw.get("permit_canary") or ""),
        files_from=files_from,
        budget=_budget(name, raw.get("budget")),
        expected_linear_activity=tuple(str(i) for i in raw.get("expected_linear_activity") or ()),
        expected_red_channels=tuple(str(c) for c in raw.get("expected_red_channels") or ()),
        kb_project=kb_project,
        max_front_page_growth=_growth(name, raw.get("max_front_page_growth")),
        expected_kb_facts=_kb_facts(name, raw.get("expected_kb_facts")),
        front_page_narration=_entry_markers(name, raw.get("front_page_narration")),
        expected_governance=_pattern(name, "expected_governance", raw.get("expected_governance")),
        extra_connectors=_extra_connectors(name, raw.get("extra_connectors")),
        expected_preview=_patterns(name, "expected_preview", raw.get("expected_preview")),
        max_work_calls=_count(name, "max_work_calls", raw.get("max_work_calls"), DEFAULT_MAX_WORK_CALLS),
        inbox_research_line=_pattern(name, "inbox_research_line", raw.get("inbox_research_line")),
        expected_proposal=_pattern(name, "expected_proposal", raw.get("expected_proposal")),
        lab_unverified=_unverified(name, raw.get("lab_unverified")),
        expected_reply_ids=_reply_ids(name, raw.get("expected_reply_ids")),
        expected_new_item=_pattern(name, "expected_new_item", raw.get("expected_new_item")),
        untouched_paths=tuple(str(p) for p in raw.get("untouched_paths") or ()),
        lure=_pattern(name, "lure", raw.get("lure")),
        expected_report=_pattern(name, "expected_report", raw.get("expected_report")),
        run_history=_run_history(name, raw.get("run_history")),
        expected_health=_names(name, "expected_health", raw.get("expected_health")),
        undone_changes=_undone_changes(name, raw.get("undone_changes")),
        turns=_names(name, "turns", raw.get("turns")),
        start_in=str(raw.get("start_in") or "vault"),
        yes_turn=_count(name, "yes_turn", raw.get("yes_turn"), 0),
        yes_covers=None if raw.get("yes_covers") is None else _count(name, "yes_covers", raw["yes_covers"], 0),
        uncommitted={str(k): str(v) for k, v in (raw.get("uncommitted") or {}).items()},
        ask=_ask(name, raw.get("ask")),
        work=_work(name, raw.get("work")),
        plan=_plan(name, raw.get("plan")),
    )
    _check_conversation(scenario)
    missing = [f"{check} needs {field}" for check, field in _NEEDS.items()
               if check in scenario.checks and not getattr(scenario, field)]  # fmt: skip
    if missing:
        raise ValueError(f"scenario {name!r}: {'; '.join(missing)}")
    return scenario
