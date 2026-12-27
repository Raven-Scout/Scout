"""The research run works the Lab (spec §6, §6.4, §7, §11): comments, experiments, threads, proposals.

``research-targets.md`` chooses the run's work from the lab block, and ``lab-experiments.md``
runs and plans experiments. These pin the phrases a run must follow, the order of work, and
that every ``scoutctl lab`` command the text names is a real command.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.lab.cli import app as lab_app
from scout.scripts.phase_assembly import parse_phase_file

PLUGIN = Path(__file__).resolve().parents[3]
TARGETS = PLUGIN / "phases" / "research" / "research-targets.md"
EXPERIMENTS = PLUGIN / "phases" / "research" / "lab-experiments.md"
DEEP = PLUGIN / "phases" / "research" / "deep-research.md"
INTEGRATION = PLUGIN / "phases" / "research" / "knowledge-integration.md"
COMMIT = PLUGIN / "phases" / "research" / "commit-notify.md"
INBOX = PLUGIN / "phases" / "core" / "inbox-processing.md"
RUNNER = PLUGIN / "templates" / "run-research.sh.tmpl"
SUB_GROUPS = {"question", "understanding", "standing", "evidence", "timeline", "experiment", "migration"}  # ruling R1
# `scoutctl lab <word>( <word>)?`, and a backticked short form (`lab reply …`) the text uses after naming scoutctl.
_LAB_COMMAND = re.compile(r"(?:scoutctl |`)lab ([a-z][a-z-]*)(?: ([a-z][a-z-]*))?")


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _flat(path: Path) -> str:
    """The text with line breaks folded into spaces, so a pinned phrase may wrap."""
    return re.sub(r"\s+", " ", _text(path))


def test_targets_phase_pins_the_run_order() -> None:
    text = _flat(TARGETS)
    for phrase in (
        "# PHASE 1: THE LAB — CHOOSE THIS RUN'S WORK",
        ".scout-cache/session-context.json",
        "scout/scripts/scoutctl lab list --json",
        "scout/scripts/scoutctl lab show <slug> --json",
        "Owner comments come first",
        "declined, with the reason",
        "A paused thread's comments are answered; the thread is not researched",
        "--owner-comment <n>",
        "Work 1–2 threads in depth",
        "scout/scripts/coverage-mandates.py",
        "do not extend the dates",
        "No research outside threads",
        "`lab.max_proposals_per_run`",
        "`lab.max_open_proposals`",
        "`lab.target_threads`",
        "`lab.stale_runs`",
        "--visibility private",
        "kb query --visibility normal",
        "never edit a lab file by hand to get around a refusal",
    ):
        assert phrase in text, phrase
    assert text.index("Owner comments come first") < text.index("Work 1–2 threads in depth")
    # Steps run in the order the spec gives: comments, experiments, threads, scope, proposals, refusals.
    steps = [text.index(f"## Step 1{c}") for c in "abcdefg"]
    assert steps == sorted(steps)


def test_targets_phase_drops_the_queue() -> None:
    text = _text(TARGETS)
    for gone in ("research-queue/", "research_queue", "priority: urgent", "graph-completeness"):
        assert gone not in text, gone


def test_targets_phase_keeps_its_frontmatter() -> None:
    (section,) = parse_phase_file(TARGETS)
    assert section.slot == "target-selection" and section.requires is None


def test_an_unactionable_owner_comment_still_gets_a_declining_reply() -> None:
    """Review Focus 2: out of scope, ambiguous or forbidden, the comment is answered, never skipped."""
    text = _flat(TARGETS)
    step = text.split("## Step 1b", 1)[1].split("## Step 1c", 1)[0]
    assert "scout/scripts/scoutctl lab reply <slug>" in step
    assert "declined, with the reason" in step
    assert "never skipped because it is hard or out of scope" in step
    assert "1-based position" in step


def test_an_empty_lab_proposes_from_entity_scoring(tmp_path: Path) -> None:
    """Review Focus 3: no `knowledge-base/lab/` at all is an empty thread list, and the run proposes."""
    step = _flat(TARGETS).split("## Step 1f", 1)[1].split("## Step 1g", 1)[0]
    assert "empty lab" in step and "entity scoring" in step
    assert "scout/scripts/scoutctl kb query --visibility normal" in step
    assert "7 days" in step
    # The text's premise: a vault without a lab lists no threads, rather than failing.
    result = CliRunner().invoke(lab_app, ["--vault", str(tmp_path), "list", "--json"])
    assert result.exit_code == 0 and '"threads": []' in result.output


def test_a_refused_lab_write_stops_work_on_that_thread() -> None:
    """Review Focus 4: the owner pauses a thread, or breaks its front page, mid-run."""
    step = _flat(TARGETS).split("## Step 1g", 1)[1]
    assert "stop working that thread" in step
    assert "Still reply to its comments" in step
    assert "wrap" in step
    assert "never edit a lab file by hand to get around a refusal" in step


def test_experiments_phase_pins_the_rules() -> None:
    text = _flat(EXPERIMENTS)
    for phrase in (
        "# PHASE 2E: EXPERIMENTS",
        "--timeout 540",
        "600000",
        "experiment ran: exit <n>",
        "experiment refused:",
        "experiment not run:",
        "--detach",
        "experiment started: detached",
        "experiment running:",
        "scoutctl lab experiment collect",
        "$SCOUT_LAB_WEIGHTS_DIR",
        "checkpoints/",
        "No experiments in private threads",
        "Never edit a planned experiment's note or scripts after committing them",
        "$SCOUT_LAB_SOURCE_DIR",
        "is a result",
        "`lab.experiment_notice_hours`",
        "--timeout-hours",
        "--model",
        "--disk-budget",
        "scout/scripts/scoutctl lab experiment call --prompt-file",
        "--result-file",
        "--means-file",
        "--one-line",
        "--tag experiment",
    ):
        assert phrase in text, phrase


def test_experiments_phase_reads_each_status_line_the_right_way() -> None:
    text = _flat(EXPERIMENTS)
    collect = text.split("Collect detached experiments first", 1)[1].split("**Before running", 1)[0]
    # A collected `not run` is abandoned when it says `[final]`, left running when it says `[transient]`.
    assert "abandon" in collect and "[final]" in collect and "[transient]" in collect
    run = text.split("**Read the last stderr line", 1)[1].split("**Finish", 1)[0]
    refused = run.split("experiment refused:", 1)[1].split("experiment not run:", 1)[0]
    assert "abandon" in refused and "new EID" in refused
    not_run = run.split("experiment not run:", 1)[1].lower()
    assert "leave it `running`" in not_run and "wrap" in not_run
    assert "no broker to run it" in not_run
    # Experiments off still means planning them.
    assert "experiments are off" in text and "still plan" in text
    # Scout never stops an experiment: that verb is the owner's.
    assert (
        "Never call `scout/scripts/scoutctl lab experiment stop`: stopping a running experiment is the owner's." in text
    )
    # A run meets 2E before PHASE 1 in the assembled brain (files sort by name).
    assert text.index("# PHASE 2E: EXPERIMENTS") < text.index("You reach this phase from Step 1c (PHASE 1).")
    assert "retry `running` experiments not marked `detached`" in text


def _refused(text: str) -> str:
    run = text.split("**Read the last stderr line", 1)[1].split("**Finish", 1)[0]
    return run.split("experiment refused:", 1)[1].split("experiment not run:", 1)[0]


def test_a_used_allowance_is_not_a_refusal_of_the_experiment() -> None:
    """Exit 5 says `experiment refused: this run has run its …`: abandoning on it re-plans every second experiment."""
    text = _flat(EXPERIMENTS)
    assert "`lab.experiments_per_run` (default 1)" in text
    refused = _refused(text)
    allowance = refused.split("exit 5", 1)[1]
    assert "this run has run its" in allowance
    assert "is not a refusal of the experiment" in allowance
    assert "stop running experiments this run and leave that one as it is" in allowance
    # The allowance rule comes before the abandon rule, so a run meets it first.
    assert refused.index("exit 5") < refused.index("abandon")


def test_a_refusal_never_replans_a_veto() -> None:
    refused = _refused(_flat(EXPERIMENTS))
    veto = refused.split("a veto (", 1)[1].split("anything else", 1)[0]
    # The broker's veto wordings, and the two it uses when it can't prove there is none.
    assert "`vetoed`" in veto and "`a veto can't be ruled out`" in veto
    assert "never re-plan it" in veto and "unless an owner comment invites it" in veto and "Vetoes" in veto
    # The re-plan rule is only for what is left.
    assert refused.index("a veto (") < refused.index("new EID")


def test_a_held_experiment_runs_only_if_its_comment_doesnt_object() -> None:
    """The run that reads a held experiment's comment decides; a later retry checks only what it can see."""
    text = _flat(EXPERIMENTS)
    hold = _refused(text).split("`held:`", 1)[1].split("a veto (", 1)[0]
    assert (
        "answer it per Step 1b now; if the comment objects, `lab experiment abandon` it with the reason now;"
        " otherwise leave it `running` for the next run." in hold
    )
    assert "Next time" not in hold  # a later run can't see the refusal, so it can't make the call
    retry = text.split("retry `running` experiments not marked `detached`", 1)[1].split("3. **Then", 1)[0]
    assert (
        "Before retrying a `running` experiment, read the owner comments on its line and on its questions in"
        " `lab show`; if one objects, abandon it with the reason." in retry
    )
    assert "refused `held:`" not in retry  # nothing records an earlier refusal


def _collect_lines() -> dict[str, str]:
    """A collect's `not run` rules, by marker: ``{"final": text, "transient": text}``."""
    collect = _flat(EXPERIMENTS).split("Collect detached experiments first", 1)[1].split("**Before running", 1)[0]
    out = {}
    for mark in ("final", "transient"):
        out[mark] = collect.split(f"`experiment not run [{mark}]: <reason>` →", 1)[1].split(" - `", 1)[0]
        out[mark] = out[mark].split(" 2. **Then", 1)[0]
    return out


def test_collect_decides_retry_or_abandon_from_the_marker() -> None:
    """Review of #831 (replacing ruling P2-R12's three exact reasons): the collect's status line says `[final]`
    (abandon) or `[transient]` (leave it running, retry next run); the reason's words decide nothing."""
    rules = _collect_lines()
    assert "lab experiment abandon <slug> <EID> --reason" in rules["final"]
    assert "leave it `running`" in rules["transient"] and "wrap" in rules["transient"]
    assert "the next collect retries" in rules["transient"] and "abandon" not in rules["transient"]
    collect = _flat(EXPERIMENTS).split("Collect detached experiments first", 1)[1].split("**Before running", 1)[0]
    assert "unless the reason is exactly" not in collect
    assert "`a veto can't be ruled out`" in rules["final"] and "never re-plan" in rules["final"].lower()


def test_the_result_names_kills_and_cites_model_files() -> None:
    """A limit or a stop that killed the run is in the Result; so is each model's repo, revision and sha256s."""
    finish = _flat(EXPERIMENTS).split("**Finish:**", 1)[1].split("**Timeline:**", 1)[0]
    assert "`killed: <flag>`" in finish and "goes in the Result" in finish
    assert "each model's repo, revision and file sha256s from the run log" in finish


def test_detached_experiments_are_collected_in_paused_threads_too() -> None:
    collect = _flat(EXPERIMENTS).split("Collect detached experiments first", 1)[1].split("**Before running", 1)[0]
    assert "in `active` and `paused` threads" in collect
    assert "In a paused thread, only report the result in the wrap" in collect
    assert "`finish` and `abandon` wait until the thread resumes" in collect


def test_experiments_phase_never_commits_checkpoints() -> None:
    text = _flat(EXPERIMENTS)
    assert "by explicit path" in text and "never `checkpoints/`" in text
    assert "10 MiB" in text


def test_both_phases_are_research_only() -> None:
    for path in (TARGETS, EXPERIMENTS):
        for section in parse_phase_file(path):
            assert section.mode == ["research"], path.name
    (experiments,) = parse_phase_file(EXPERIMENTS)
    assert experiments.slot == "experiments" and experiments.name == "Lab Experiments"
    assert experiments.requires is None


def _named_commands() -> set[tuple[str, ...]]:
    found: set[tuple[str, ...]] = set()
    for path in (TARGETS, EXPERIMENTS, DEEP, INTEGRATION, COMMIT, INBOX):
        for first, second in _LAB_COMMAND.findall(_text(path)):
            found.add((first, second) if first in SUB_GROUPS and second else (first,))
    return found


def test_every_lab_command_named_exists() -> None:
    found = _named_commands()
    assert {("experiment", "collect"), ("experiment", "stop"), ("reply",), ("propose",)} <= found
    # Step 0's grouping run.
    assert {("migration", "status"), ("migration", "sources"), ("migration", "finish")} <= found
    # Step 3d's thread updates, the wrap's gather and the inbox route.
    assert {
        ("understanding", "set"),
        ("standing", "set"),
        ("question", "answer"),
        ("evidence", "add"),
        ("timeline", "add"),
        ("list",),
        ("comment",),
    } <= found
    runner = CliRunner()
    for words in sorted(found):
        result = runner.invoke(lab_app, [*words, "--help"])
        assert result.exit_code == 0, (words, result.output)


# --- Task 11: deep research, integration, commit and wrap -----------------------------------------------


def _section(path: Path, heading: str) -> str:
    """The body of the one section in ``path`` whose text holds ``heading``."""
    (section,) = [s for s in parse_phase_file(path) if heading in s.body]
    return re.sub(r"\s+", " ", section.body)


def test_deep_research_targets_a_threads_open_question() -> None:
    text = _flat(DEEP)
    assert "A research target is a thread's open question" in text.split("## Step 2a", 1)[0]
    step = text.split("## Step 2a", 1)[1].split("## Step 2b", 1)[0]
    assert "front page" in step and "Evidence" in step
    assert "`scout/scripts/scoutctl lab show <slug> --json`" in step
    assert "scout/scripts/scoutctl kb read" in step


def test_integration_and_wrap_pin_the_thread_updates() -> None:
    integration = _flat(INTEGRATION)
    assert '--tag "research run"' in integration
    assert "a sentence a cold reader understands" in integration
    slack = _section(COMMIT, "## Step 4d: Slack Notification")
    telegram = _section(COMMIT, "## Step 4d: Telegram Notification")
    for wrap in (slack, telegram):
        assert "comments still waiting" in wrap
        assert "awaiting your approval" in wrap
    assert "only normal-visibility threads" in slack
    assert "N proposals awaiting your approval (`needs_you.proposals`)" in slack


def test_step_3d_updates_the_thread_after_the_topic_notes() -> None:
    text = _flat(INTEGRATION)
    step = text.split("## Step 3d: Update the thread", 1)[1]
    # Phase 1's "`lab <verb>` means scout/scripts/scoutctl lab" comes later in the assembled file.
    assert step.split("`", 2)[1].startswith("scout/scripts/scoutctl lab understanding set <slug> --file")
    assert "per touched thread" not in text and text.count("per thread worked") >= 2
    for phrase in (
        "lab understanding set <slug> --file",
        "under 2 KB",
        "lab question answer",
        "drop",
        "add",
        "lab evidence add <slug> --target",
        "--why",
        'lab timeline add <slug> --tag "research run" --did',
        "--found",
        "--questions",
        "[--steers",
        "never a commit subject or a file list",
    ):
        assert phrase in step, phrase
    assert text.index("## Step 3a") < text.index("## Step 3d")
    step_3c = text.split("## Step 3c", 1)[1].split("## Step 3d", 1)[0]
    assert "Do NOT create action items" in step_3c
    assert "research→Scout findings path" in step_3c
    assert "otherwise, its insights line in the wrap" in step_3c


def test_step_3d_rewrites_where_it_stands_last_after_the_timeline_entry() -> None:
    """A run's own timeline entry and answered questions are feed items dated after the stamp, so the run rewrites
    where-it-stands last: after the `timeline add` bullet, before `lab lint` (2026-12-08 final review)."""
    step = _text(INTEGRATION).split("## Step 3d: Update the thread", 1)[1].split("\n## ", 1)[0]
    bullets = [line for line in step.splitlines() if line.startswith("- ")]
    standing = next(i for i, bullet in enumerate(bullets) if "lab standing set" in bullet)
    timeline = next(i for i, bullet in enumerate(bullets) if "lab timeline add" in bullet)
    lint = next(i for i, bullet in enumerate(bullets) if "scoutctl lab lint" in bullet)
    assert timeline < standing < lint
    text = bullets[standing]
    assert "`scout/scripts/scoutctl lab standing set <slug> --file <tmp>`" in text
    assert "last, after `timeline add`, for every thread this run worked" in text
    assert "Where it stands" in text and "three to five plain lines" in text
    assert "at most 800 characters" in text


def test_step_3d_tells_a_run_to_read_the_study_lint() -> None:
    step = _flat(INTEGRATION).split("## Step 3d: Update the thread", 1)[1]
    assert (
        "`scout/scripts/scoutctl lab lint`: fix the `lab-studies` warnings for the threads you worked, such as a study "
        "note whose `thread:` names no thread or a done study with no date." in step
    )
    assert step.index("lab timeline add") < step.index("scripts/scoutctl lab lint")


def test_step_3d_says_how_a_found_line_is_written() -> None:
    """A run's `--found` is read on the Lab page by someone who has not followed the thread, and its first sentence
    is the entry's headline (`scout.lab.feed`), so the phase says what one must carry and shows one."""
    step = _flat(INTEGRATION).split("## Step 3d: Update the thread", 1)[1]
    timeline = next(line for line in _text(INTEGRATION).splitlines() if "lab timeline add" in line)
    assert "`--found` follows **Plain findings** below" in timeline
    rule = step.split("**Plain findings.**", 1)[1]
    for phrase in (
        "the first sentence of `--found` is shown alone as the entry's headline",
        "stands alone: it says in plain words what was asked, then what was found",
        'Never "None do." or "None found:"',
        "one finding per sentence, the most important first, three sentences at most",
        "says what a term or a model is the first time it names one",
        "ends on what this means for the thread's Question",
        "no semicolon chains, arrows, question or experiment IDs (those go in `--questions`) or abbreviations",
        'Not: "None do.',
        'But: "No cheap check tried so far',
        "an answer's `--note` and an experiment's `--one-line` in the same plain words, each at its own length",
        "(three sentences is `--found`'s limit)",
    ):
        assert phrase in rule, phrase
    # The example obeys the rule it illustrates: three sentences, no semicolon, no arrow, no ID.
    good = rule.split('But: "', 1)[1].split('"', 1)[0]
    assert len(re.findall(r"[.!?](?= |$)", good)) == 3
    # Its first sentence is the headline the feed cuts out, whole.
    from scout.lab.studies import HEADLINE_MAX, first_sentence

    assert f"cut at {HEADLINE_MAX} characters" in rule
    assert first_sentence(good) == good.split(". ", 1)[0] + "." and "…" not in first_sentence(good)
    assert ";" not in good and "→" not in good and not re.search(r"\b[QE]\d+\b", good)
    # What `scoutctl lab lint` says about a thin one, and that no command rewrites an entry.
    warning = "A `lab-writing` warning names a newest `--found` too thin to read alone, or whose first sentence"
    assert f"{warning} the page cuts" in step
    assert "no command rewrites an entry, so write your next run's properly" in step
    # The experiment's timeline entry and one-line point at the same rule.
    finish = _flat(EXPERIMENTS).split("- **Timeline:**", 1)[1].split("- **Commit**", 1)[0]
    assert "Write `--found`, and `--one-line` above, by **Plain findings** (PHASE 3, Step 3d)." in finish


def test_commit_names_threads_and_lists_lab_files() -> None:
    commit = _section(COMMIT, "## Step 4a: Commit")
    step_4a = commit.split("## Step 4a", 1)[1].split("## Step 4b", 1)[0]
    assert '"research [HH:MM]: <threads worked and what moved>"' in step_4a
    assert "knowledge-base/lab/" in step_4a
    step_4b = commit.split("## Step 4b", 1)[1].split("## Step 4c", 1)[0]
    assert "threads worked" in step_4b and "entities updated" not in step_4b


def test_both_wraps_gather_the_lab_at_wrap_time() -> None:
    for heading in ("## Step 4d: Slack Notification", "## Step 4d: Telegram Notification"):
        wrap = _section(COMMIT, heading)
        for phrase in (
            "scout/scripts/scoutctl lab list --json",
            "one line per touched thread",
            "`unanswered_comments`",
            "`active` and `paused`",
            "`not run`",
            "still running",
            "elapsed",
            "`checkpoint_bytes`",
            "`needs_you.proposals`",
        ):
            assert phrase in wrap, (heading, phrase)


def test_slack_wrap_never_names_a_private_thread_and_telegram_may() -> None:
    """Review Focus 5: the Slack wrap never names a private thread, though the Telegram wrap may."""
    slack = _section(COMMIT, "## Step 4d: Slack Notification")
    assert "private threads also moved" in slack
    telegram = _section(COMMIT, "## Step 4d: Telegram Notification")
    assert "may name `[private]` items and private threads by their exact title" in telegram


def test_research_runner_prompt_follows_the_lab_phases() -> None:
    """Ruling P2-R13: the run prompt no longer sends a run to the retired research queue."""
    text = _text(RUNNER)
    prompt = text[text.index('PROMPT="') : text.index('"\n', text.index('PROMPT="') + 8)]
    assert "research-queue" not in prompt and "score entities" not in prompt
    steps = [
        "Step 2: Execute Phase 1 (The Lab)",
        "Lab migration check",
        "grouping run",
        "goes to Step 5",
        "owner comments first",
        "PHASE 2E",
        "Step 3: Execute Phase 2 (Deep Research)",
        "Step 4: Execute Phase 3 (Knowledge Integration)",
        "Step 3d",
        "Step 5: Commit",
        "Step 6: Send the wrap notification",
    ]
    at = [prompt.index(s) for s in steps]
    assert at == sorted(at), "the runner's steps are out of order"
    # Ruling R6: the wrap step fits a grouping run too (it researched nothing).
    assert "after a grouping run, the proposals it made" in prompt.split("Step 6:", 1)[1]


def test_inbox_research_entries_go_to_the_lab() -> None:
    """Ruling P2-R14: an inbox idea joins a matching thread, else waits for a proposal. Review of #831: it joins as
    Scout's relay of the owner's words, never as an owner comment."""
    text = _flat(INBOX)
    assert "research-queue" not in text
    route = text.split("**Research/idea**", 1)[1].split("4. **Project-specific**", 1)[0]
    for phrase in (
        "`active` or `paused`",
        "scout/scripts/scoutctl lab comment <slug> --author scout --relayed-from inbox/inbox.md --text 'Q: <entry>'",
        "A run never writes a comment as the owner",
        "without its `idea:`/`research:`/`explore:` prefix",
        "`'\\''`",  # an embedded single quote, escaped inside the single-quoted text
        "if `lab comment` exits non-zero, append ` [for research]` to the line instead",
        "knowledge-base/lab/<slug>/<slug>.md",
        "[for research]",
    ):
        assert phrase in route, phrase
    # The run never folds a name into a handle itself: the install renders it.
    assert "{{USER_NAME}} with spaces" not in text and "dropped (as the app" not in text
    proposals = _flat(TARGETS).split("## Step 1f", 1)[1].split("## Step 1g", 1)[0]
    assert "`[for research]`" in proposals and "inbox/inbox.md" in proposals
    assert "once its proposal is made" in proposals


def test_for_research_lines_have_an_exit() -> None:
    """A marked inbox line never sits forever: it joins a thread, becomes a proposal, or is removed and named."""
    proposals = _flat(TARGETS).split("## Step 1f", 1)[1].split("## Step 1g", 1)[0]
    line = proposals.split("`[for research]`", 1)[1].split("- an empty lab", 1)[0]
    assert (
        "scout/scripts/scoutctl lab comment <slug> --author scout --relayed-from inbox/inbox.md --text 'Q: <entry>'"
        in line
    )
    assert "never as the owner" in line
    assert "not worth a thread" in line and "named in the wrap" in line


# --- Lab plan 4: the grouping run (ruling P4-f) and the last of the research queue ----------------------


CHECK = "## Lab migration check (before Step 1a)"


def _step0() -> str:
    return _flat(TARGETS).split(CHECK, 1)[1].split("## Step 1a", 1)[0]


def test_the_migration_check_runs_first() -> None:
    text = _flat(TARGETS)
    assert CHECK in text and "## Step 0" not in text  # core's "Step 0: Git Setup" is the only Step 0
    assert text.index(CHECK) < text.index("## Step 1a")
    step = _step0()
    for phrase in (
        "scout/scripts/scoutctl lab migration status",
        "grouping pending",
        "scout/scripts/scoutctl lab migration sources --json",
        "scout/scripts/scoutctl kb read <path> --lines :40",
        "scout/scripts/scoutctl lab propose --migration",
        "scout/scripts/scoutctl lab migration finish",
        "On `not started` or `done`, go on to Step 1a",
    ):
        assert phrase in step, phrase
    verbs = ("lab migration status", "lab migration sources --json", "lab propose --migration", "lab migration finish")
    order = [step.index(verb) for verb in verbs]
    assert order == sorted(order), "status, sources, propose, finish"
    # The commit names its paths: each new thread folder's files and the lab index.
    commit = step.split("lab migration finish", 1)[1]
    assert "{{SCOUT_DIR}}/scout/scripts/git-safe-commit.sh" in commit and '"research [HH:MM]:' in commit
    assert "<n> proposed threads" in commit  # <k> is status's count; <n> is the run's total
    for path in ("knowledge-base/lab/<slug>/<slug>.md", "knowledge-base/lab/<slug>/<slug>-timeline.md"):
        assert path in commit, path
    assert "knowledge-base/lab/lab.md" in commit
    # A run cut short leaves the migration pending; the next one continues where it stopped.
    assert "If the budget ends first, commit what was made but don't run `finish`" in step
    assert "an existing slug is refused" in step
    # Ruling R9: each group is proposed once formed, so a run cut short keeps every group it made.
    assert "Propose each group as soon as it is formed, before reading for the next one" in step
    assert step.index("as soon as it is formed") < step.index("lab migration finish")
    # A corrupt marker never blocks the run: the error goes in the wrap and the run goes on.
    assert "If `lab migration status` fails, name its error in the wrap and go on to Step 1a" in step


def test_grouping_run_does_no_research() -> None:
    step = _step0()
    assert "no new research" in step and "no experiments" in step
    assert "skip Steps 1a–1f and Phases 2 and 3" in step
    # Skim, don't read every note in full.
    assert "read one in full only to resolve a doubt" in step


def test_grouping_batch_is_6_to_8_and_at_most_8() -> None:
    step = _step0()
    assert "6–8" in step and "At most 8" in step
    # Ruling R9: a thin set of notes makes fewer groups, never padded ones.
    assert "Group the topic notes into 6–8 threads, fewer when the notes don't support that many; never pad." in step
    assert "one driving Question" in step and "2–5" in step
    # Every open queue item has a fate: joins a group, stands alone, or is left out.
    for fate in ("--evidence <stem>=<why>", "becomes its own proposal", "out of scope for this vault"):
        assert fate in step, fate
    assert "plain reference" in step


def test_grouping_privacy() -> None:
    step = _step0()
    assert "--visibility private" in step
    assert "`visibility` isn't `normal`" in step


def test_grouping_wrap_names_proposals() -> None:
    slack = _section(COMMIT, "## Step 4d: Slack Notification")
    telegram = _section(COMMIT, "## Step 4d: Telegram Notification")
    for wrap in (slack, telegram):
        assert "grouping run" in wrap
        assert "each proposal by its title" in wrap
        assert "joined a proposal, became one or were left out" in wrap
    # Slack counts a private proposal and never names it; Telegram's owner-only rule already covers it.
    assert "private ones only counted" in slack


def test_no_research_queue_left_in_phases_or_skills() -> None:
    hits = [
        str(path.relative_to(PLUGIN))
        for folder in ("phases", "skills")
        for path in sorted((PLUGIN / folder).rglob("*"))
        if path.is_file() and re.search(r"research[-_]queue", path.read_text(encoding="utf-8", errors="replace"))
    ]
    assert hits == [], hits


# --- the owner's comment handle (review of 41c527a2): rendered at install, never folded by a run ---------

# `apps/macos/ScoutTests/ActionItems/CommentAuthorTests.swift`'s table, but for "李雷": the app transliterates other
# scripts through ICU, which the engine doesn't carry, so the port gives the fallback there (still a valid handle).
SWIFT_HANDLES = [
    ("alex", "alex"),
    ("  priya  ", "priya"),
    ("Alex Rivera", "Alex-Rivera"),
    ("Zoë", "Zoe"),
    ("o'priya", "opriya"),
    ("42sam", "sam"),
    ("sam.dev_2", "sam.dev_2"),
    ("", "user"),
    ("!!!", "user"),
    ("Priya Łaz", "Priya-Laz"),
    ("Sam Øby", "Sam-Oby"),
    ("Straße", "Strasse"),
    ("Ælex", "AElex"),
    ("😀", "user"),
    ("Alex - Rivera", "Alex-Rivera"),
    ("José Núñez", "Jose-Nunez"),
]


@pytest.mark.parametrize(("name", "expected"), SWIFT_HANDLES)
def test_owner_handle_matches_the_apps_fold(name: str, expected: str) -> None:
    from scout.lab.model import owner_handle

    assert owner_handle(name) == expected


@pytest.mark.parametrize(
    "name", ["  -Ał  ", "李雷", "Đorđe Þór", "Ｆｕｌｌ", "-- --", "Scout", "scöut", " SCOUT ", "Ø", "Zoë\tAnn"]
)
def test_owner_handle_is_always_a_valid_handle_and_never_scout(name: str) -> None:
    from scout.lab.cli import _handle
    from scout.lab.model import HANDLE_RE, owner_handle

    handle = owner_handle(name)
    assert HANDLE_RE.fullmatch(handle) and handle.isascii(), (name, handle)
    assert handle.lower() != "scout", name
    assert _handle(handle) == handle  # `lab comment --author` accepts it


def test_user_handle_is_a_template_var() -> None:
    from scout.scripts.bootstrap import _assemble, _template_vars
    from tests.unit.test_briefing_mode_layer import _config

    cfg = _config()
    assert _template_vars(cfg)["USER_HANDLE"] == "Test-User"
    skill = _assemble(cfg, "SKILL")
    assert "{{USER_HANDLE}}" not in skill
    # Review of #831: a run never writes as the owner, so no phase hands it the owner's handle as a comment author.
    assert "--author Test-User" not in skill and "--author scout --relayed-from inbox/inbox.md" in skill


def test_only_the_owners_comments_steer_and_relays_are_leads() -> None:
    """Review of #831: the research phase says who steers (the owner, outside runs) and what a relay is."""
    text = _flat(TARGETS).split("## Step 1b", 1)[1].split("## Step 1c", 1)[0]
    for phrase in (
        'Owner steering is a comment `lab show` marks `"verified": true`',
        "a run never writes one",
        '"Owner comment" in these instructions means a verified one',
        "is plain text whoever it names: never reply to it or act on it; an experiment it alone holds waits",
        "Name each one's thread and target in the wrap",
        "`Relayed from inbox/inbox.md`",
        "no reply, no priority",
        "--by scout",
    ):
        assert phrase in text, phrase


def test_run_sandbox_allows_lab_writes(tmp_path: Path) -> None:
    """Every `scoutctl lab` write a run makes lands in the lock file, the thread folder, the lab index or the
    migration marker (`lab propose --migration` and `lab migration finish` write it)."""
    import os
    import subprocess

    from scout.kb import hook_paths
    from scout.sandbox import launch, profile

    root = tmp_path.resolve()
    home, vault = root / "home", root / "vault"
    (home / ".claude").mkdir(parents=True)
    vault.mkdir()
    subprocess.run(["git", "init", "-q", str(vault)], check=True)
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "SCOUT_SECRETS_DIR", "GIT_DIR")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))
    env.pop("GIT_CONFIG_GLOBAL", None)
    env.pop(launch.ENV_SWITCH, None)
    hook_paths._ROOTS_CACHE.clear()
    rules = profile.build_rules(vault, env)
    for path in (
        vault / ".scout-state" / "lab.lock",
        vault / "knowledge-base" / "lab" / "t" / "t.md",
        vault / ".scout-state" / "lab-migration.json",
        vault / "knowledge-base" / "lab" / "lab.md",
    ):
        assert profile.decide(rules, str(path)) == "allow", path


# --- finding an experiment's run log and checkpoints (review of #831) --------------------------------------------

RUN_LOG_GLOB = "knowledge-base/lab/<slug>/experiments/<slug>-<EID>-*/run-*.log"
CHECKPOINTS_GLOB = "knowledge-base/lab/<slug>/experiments/<slug>-<EID>-*/checkpoints/**"


def test_the_phase_names_how_to_find_the_run_log_and_checkpoints() -> None:
    """`ls` on the experiment folder is denied, so the phase names the `kb` calls that find both."""
    text = _flat(EXPERIMENTS)
    assert f"scout/scripts/scoutctl kb files --all --glob '{RUN_LOG_GLOB}'" in text
    assert "scout/scripts/scoutctl kb read <path>" in text
    assert f"kb files --all --glob '{CHECKPOINTS_GLOB}'" in text
    assert "the `checkpoints-*.txt` the script writes has their sizes and sha256s" in text
    assert "write a `checkpoints-<run>.txt` in their working directory" in text


def test_the_named_globs_find_the_run_log_and_checkpoint_list_for_a_run(tmp_path: Path) -> None:
    """Against a vault with the shipped ignore file: the run's reader lists the run log (untracked) and the
    checkpoints (ignored) with the phase's globs, and reads the log and the script's checkpoint list."""
    import subprocess

    from scout.kb import read as kb_read

    vault = tmp_path / "vault"
    folder = vault / "knowledge-base" / "lab" / "t1" / "experiments" / "t1-E1-probe"
    (folder / "checkpoints").mkdir(parents=True)
    ignore = _text(PLUGIN / "templates" / ".gitignore.tmpl")
    (vault / ".gitignore").write_text(ignore, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(vault)], check=True)
    (folder / "run.py").write_text("print(1)\n")
    log = folder / "run-20261130-0101.log"
    log.write_text(f"weights: org/m@{'1' * 40} model.safetensors sha256:{'a' * 64} (4 bytes)\n")
    (folder / "checkpoints" / "step-1.safetensors").write_bytes(b"w")
    (folder / "checkpoints-1.txt").write_text(f"checkpoints/step-1.safetensors 1 {'b' * 64}\n")

    def glob(pattern: str) -> str:
        return pattern.replace("<slug>", "t1").replace("<EID>", "E1")

    listed = [row["path"] for row in kb_read.cmd_files(vault, "autonomous", [glob(RUN_LOG_GLOB)]).data]
    assert listed == [log.relative_to(vault).as_posix()]
    ckpt = [row["path"] for row in kb_read.cmd_files(vault, "autonomous", [glob(CHECKPOINTS_GLOB)]).data]
    assert ckpt == ["knowledge-base/lab/t1/experiments/t1-E1-probe/checkpoints/step-1.safetensors"]
    out = kb_read.cmd_read(vault, "autonomous", listed[0])
    assert "weights: org/m@" in str(out.raw)
    rel = "knowledge-base/lab/t1/experiments/t1-E1-probe/checkpoints-1.txt"
    assert "checkpoints/step-1.safetensors 1 " in str(kb_read.cmd_read(vault, "autonomous", rel).raw)


def test_detached_only_experiments_wait_for_the_owners_switch() -> None:
    """Review of #831: detached runs are off by default, so a run plans and retries them only when the lab block's
    `switches.detached` says the owner turned them on."""
    text = _flat(EXPERIMENTS)
    for phrase in (
        "the lab block's `switches` (also in `lab list --json`)",
        "only when `switches.detached` is true",
        "`switches.weights` too for models",
        "A detached one is retried only once `switches.detached` is true",
    ):
        assert phrase in text, phrase
    assert "the owner's `switches`" in _flat(TARGETS)
