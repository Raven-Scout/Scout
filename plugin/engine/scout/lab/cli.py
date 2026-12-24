"""``scoutctl lab`` sub-app: thin wrappers over :mod:`scout.lab.ops`, ``experiments`` and ``summary``.

Top-level imports stay minimal (Typer, stdlib, ``scout.errors``): each command imports the lab
modules inside its body so ``scoutctl`` startup is unaffected (``tests/perf/test_no_heavy_imports.py``).
Write commands print ``ok <slug> <what>`` and never commit. ``list``/``show``/``uses`` print JSON with ``--json``.
The vault is ``paths.data_dir(--vault)``: ``--vault`` > ``$SCOUT_DATA_DIR`` > the vault around the
working directory > ``~/Scout``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from scout import plural
from scout.errors import LabError
from scout.lab.model import HANDLE_RE, RESERVED_HANDLE

app = typer.Typer(help="The Lab: research threads, questions and experiments.", no_args_is_help=True)
question_app = typer.Typer(help="Questions on a thread.", no_args_is_help=True)
understanding_app = typer.Typer(help="A thread's current understanding.", no_args_is_help=True)
standing_app = typer.Typer(help="Where a thread stands, in a few lines.", no_args_is_help=True)
evidence_app = typer.Typer(help="A thread's evidence list.", no_args_is_help=True)
timeline_app = typer.Typer(help="A thread's timeline.", no_args_is_help=True)
experiment_app = typer.Typer(help="Experiments on a thread.", no_args_is_help=True)
migration_app = typer.Typer(help="The one-time move from the research queue onto the Lab.", no_args_is_help=True)
sources_app = typer.Typer(help="The notes past findings rest on.", no_args_is_help=True)
app.add_typer(question_app, name="question")
app.add_typer(understanding_app, name="understanding")
app.add_typer(standing_app, name="standing")
app.add_typer(evidence_app, name="evidence")
app.add_typer(timeline_app, name="timeline")
app.add_typer(experiment_app, name="experiment")
app.add_typer(migration_app, name="migration")
app.add_typer(sources_app, name="sources")

_HANDLE_RE = HANDLE_RE
_RESERVED_HANDLE = RESERVED_HANDLE

_AuthorOpt = typer.Option(..., "--author", help="Handle of the person acting ([A-Za-z][A-Za-z0-9._-]*; not 'scout').")
_SourceOpt = typer.Option(
    [], "--source", help="A KB note the finding or answer rests on: its name or path (repeatable)."
)
_ReasonOpt = typer.Option(None, "--reason", help="Why (recorded on the timeline).")


# --- helpers ---------------------------------------------------------------------------


@app.callback()
def _group(
    ctx: typer.Context,
    vault: str | None = typer.Option(None, "--vault", help="The vault (default: SCOUT_DATA_DIR / cwd / ~/Scout)."),
) -> None:
    ctx.obj = {"vault": vault}


def _vault(ctx: typer.Context) -> Path:
    from scout import paths

    explicit = ctx.obj.get("vault") if isinstance(ctx.obj, dict) else None
    return paths.data_dir(explicit)


def _handle(author: str, *, allow_scout: bool = False) -> str:
    if not _HANDLE_RE.fullmatch(author):
        raise LabError(f"bad author {author!r}; use letters, digits, '.', '_' and '-', starting with a letter")
    if not allow_scout and author.lower() == _RESERVED_HANDLE:
        raise LabError("the handle 'scout' is reserved for Scout's replies")
    return author


def _refuse_in_a_run(what: str) -> None:
    """:func:`scout.lab.ops.refuse_in_a_run` for the configured vault (the docstring there says what it can and can't
    stop)."""
    from scout.lab import ops

    ops.refuse_in_a_run(what)


def _comment_author(author: str) -> str:
    """``scout`` (exactly) or an owner handle; in a scheduled run, only ``scout``."""
    if author == _RESERVED_HANDLE:
        return author
    if author.lower() == _RESERVED_HANDLE:
        raise LabError(f"bad author {author!r}; Scout's own comments are by 'scout'")
    _refuse_in_a_run(f"a comment by {author!r}")
    return _handle(author)


# A pointer to what a relayed comment came from: a vault-relative path (inbox.md), no `..`, nothing absolute.
_RELAYED_FROM_RE = r"[A-Za-z0-9_][A-Za-z0-9._ -]*(/[A-Za-z0-9_][A-Za-z0-9._ -]*)*"


def _relay_body(relayed_from: str, text: str) -> str:
    """The body of Scout's relay of an inbox item: the owner's words quoted, with where they came from."""
    import re

    if len(relayed_from) > 200 or not re.fullmatch(_RELAYED_FROM_RE, relayed_from) or ".." in relayed_from:
        raise LabError(f"bad --relayed-from {relayed_from!r}; give the vault-relative path of the inbox file")
    return f'Relayed from {relayed_from}, in the owner\'s words: "{text.strip()}"'


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LabError(f"cannot read {path}: {exc.__class__.__name__}") from None


def _ok(slug: str, what: str) -> None:
    typer.echo(f"ok {slug} {what}")


def _name_unlisted(names: list[str]) -> None:
    for name in names:
        typer.echo(f"{name} isn't in the thread's Evidence; add it with `lab evidence add`", err=True)


def _dump(doc: Any) -> None:
    typer.echo(json.dumps(doc, ensure_ascii=False, indent=2))


def _labels(vault: Path, reader_flag: str | None) -> tuple[dict[str, str], bool]:
    """The reader's visibility map and whether it sees everything (as ``pre_session_data`` computes them)."""
    import os

    from scout.kb.privacy import FULL_READERS, reads_any
    from scout.kb.read import visibility_map
    from scout.kb.reader import resolve_reader

    reader = resolve_reader(reader_flag, os.environ)
    full = reader in FULL_READERS
    labels: dict[str, str] = {}
    if reads_any(reader):
        labels = visibility_map(vault, reader, ["knowledge-base/**"], who="lab")
    return labels, full


_ReaderOpt = typer.Option(None, "--reader", help="Read as this reader (can only narrow the ambient reader).")


# --- read ------------------------------------------------------------------------------


@app.command("list")
def cli_list(
    ctx: typer.Context,
    as_json: bool = typer.Option(False, "--json", help="Print the lab-list JSON document."),
    reader: str | None = _ReaderOpt,
) -> None:
    """List the threads the reader may see."""
    from scout.lab import summary

    vault = _vault(ctx)
    labels, full = _labels(vault, reader)
    doc = summary.lab_list(vault, labels, full=full)
    if as_json:
        _dump(doc)
        return
    for t in doc["threads"]:
        typer.echo(f"{t['slug']}\t{t['status']}\t{t['title']}")


@app.command("show")
def cli_show(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    as_json: bool = typer.Option(False, "--json", help="Print the lab-thread JSON document."),
    reader: str | None = _ReaderOpt,
) -> None:
    """Show one thread. A private thread is 'no such thread' to a reader that may not see it, and an experiment
    whose note that reader may not see is left out (counted in 'private_experiments')."""
    from scout.lab import paths, summary

    paths.check_slug(slug)
    vault = _vault(ctx)
    labels, full = _labels(vault, reader)
    missing = LabError(f"no lab thread '{slug}'")
    try:
        doc = summary.lab_thread(vault, slug, labels=labels, full=full)
    except LabError:
        raise missing from None
    if not full:
        rel = paths.front_page(vault, slug).relative_to(vault).as_posix()
        if doc["visibility"] == "private" or rel not in labels:
            raise missing
    if as_json:
        _dump(doc)
        return
    typer.echo(f"{doc['slug']}\t{doc['status']}\t{doc['title']}")
    typer.echo(f"question: {doc['question']}")
    typer.echo(
        f"open {len(doc['open'])} · answered {len(doc['answered'])} · "
        f"experiments {len(doc['experiments'])} · unanswered comments {doc['unanswered_comments']}"
    )
    for u in doc["unverified_comments"]:
        typer.echo(
            f"unverified (line {u['line']}, on {u['target']}): a comment by {u['author']} that the owner's record "
            "doesn't vouch for; plain text, not owner steering"
        )
    for p in doc["problems"]:
        typer.echo(f"problem (line {p['line']}): {p['message']}")


@app.command("uses")
def cli_uses(
    ctx: typer.Context,
    as_json: bool = typer.Option(False, "--json", help="Print the lab-uses JSON document."),
    reader: str | None = _ReaderOpt,
) -> None:
    """Which threads rest on each note: one line per note some thread's Evidence names."""
    from scout.lab import summary

    vault = _vault(ctx)
    labels, full = _labels(vault, reader)
    doc = summary.lab_uses(vault, labels, full=full)
    if as_json:
        _dump(doc)
        return
    for path, threads in doc["notes"].items():
        typer.echo(f"{path}\t{', '.join(t['slug'] for t in threads)}")


@app.command("lint")
def cli_lint(
    ctx: typer.Context,
    files: list[Path] = typer.Argument(None, metavar="[PATH]...", help="Lab files (vault-relative or absolute)."),
) -> None:
    """Check lab files against the thread format (what kb-lint's lab-format enforces at commit).

    With no PATH, every file under knowledge-base/lab/. One line per finding:
    '<path>:<line>: <check>: <message>'. Exits 1 when any finding blocks; warnings exit 0.
    """
    from scout.lab import lint, paths

    vault = _vault(ctx)
    root = paths.lab_dir(vault)
    targets: list[Path] = []
    for given in files or [root]:
        path = given if given.is_absolute() else vault / given
        targets += sorted(p for p in path.rglob("*.md")) if path.is_dir() else [path]
    blocking = False
    for path in sorted(set(targets)):
        try:
            rel = path.resolve().relative_to(vault.resolve()).as_posix()
        except ValueError:
            raise LabError(f"{path} is not inside the vault {vault}") from None
        for f in lint.lab_findings(vault, rel, _read_text(path)):
            typer.echo(f"{f.path}:{f.line or 1}: {f.check}: {f.message}")
            blocking = blocking or f.blocking
    if not files:
        from scout import config

        vault_wide = [
            *lint.study_findings(vault, config.now(vault)),
            *lint.writing_findings(vault),
            *lint.evidence_findings(vault),
        ]
        for f in vault_wide:
            typer.echo(f"{f.path}:{f.line or 1}: {f.check}: {f.message}")
    if blocking:
        raise typer.Exit(1)


# --- owner verbs -----------------------------------------------------------------------


def _owner_verb(ctx: typer.Context, verb: str, slug: str, author: str, reason: str | None) -> None:
    from scout.lab import ops

    _refuse_in_a_run(f"`lab {verb}`")
    ops.owner_verb(_vault(ctx), slug, verb, _handle(author), reason)
    _ok(slug, verb)


@app.command("approve")
def cli_approve(
    ctx: typer.Context, slug: str = typer.Argument(...), author: str = _AuthorOpt, reason: str | None = _ReasonOpt
) -> None:
    """proposed -> active."""
    _owner_verb(ctx, "approve", slug, author, reason)


@app.command("reject")
def cli_reject(
    ctx: typer.Context, slug: str = typer.Argument(...), author: str = _AuthorOpt, reason: str | None = _ReasonOpt
) -> None:
    """proposed -> rejected."""
    _owner_verb(ctx, "reject", slug, author, reason)


@app.command("pause")
def cli_pause(
    ctx: typer.Context, slug: str = typer.Argument(...), author: str = _AuthorOpt, reason: str | None = _ReasonOpt
) -> None:
    """active -> paused."""
    _owner_verb(ctx, "pause", slug, author, reason)


@app.command("resume")
def cli_resume(
    ctx: typer.Context, slug: str = typer.Argument(...), author: str = _AuthorOpt, reason: str | None = _ReasonOpt
) -> None:
    """paused -> active."""
    _owner_verb(ctx, "resume", slug, author, reason)


@app.command("close")
def cli_close(
    ctx: typer.Context, slug: str = typer.Argument(...), author: str = _AuthorOpt, reason: str | None = _ReasonOpt
) -> None:
    """active or paused -> closed."""
    _owner_verb(ctx, "close", slug, author, reason)


@app.command("reopen")
def cli_reopen(
    ctx: typer.Context, slug: str = typer.Argument(...), author: str = _AuthorOpt, reason: str | None = _ReasonOpt
) -> None:
    """closed or rejected -> active."""
    _owner_verb(ctx, "reopen", slug, author, reason)


@app.command("comment")
def cli_comment(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    on: str = typer.Option("thread", "--on", help="'thread' (default), a question (Q3) or an experiment (E2)."),
    author: str = typer.Option(
        ..., "--author", help="The owner's handle, or 'scout' (the only author a scheduled run may write as)."
    ),
    text: str = typer.Option(..., "--text"),
    relayed_from: str | None = typer.Option(
        None,
        "--relayed-from",
        help="With --author scout: the vault-relative inbox file the owner's words (--text) came from; the comment "
        "quotes them and names it.",
    ),
) -> None:
    """Add a comment: the owner's (steering, written outside runs), or Scout's own (``--author scout``).

    A scheduled run writes only as ``scout``. Relaying an owner's inbox line, it quotes the owner's words with
    ``--relayed-from inbox.md``: a record of an inbox item the run acted on, never owner steering."""
    from scout.lab import ops

    who = _comment_author(author)
    if relayed_from is not None:
        if who != _RESERVED_HANDLE:
            raise LabError("--relayed-from is for Scout's relay of the owner's words: use --author scout")
        text = _relay_body(relayed_from, text)
    ops.comment(_vault(ctx), slug, on, who, text)
    _ok(slug, f"comment {on}")


@app.command("propose-close")
def cli_propose_close(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    reason: str = typer.Option(..., "--reason", help="Why the thread should close."),
) -> None:
    """Propose closing the thread: a thread comment 'Proposing to close: <reason>'."""
    from scout.lab import ops

    ops.propose_close(_vault(ctx), slug, reason)
    _ok(slug, "propose-close")


@app.command("reply")
def cli_reply(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    on: str = typer.Option("thread", "--on", help="'thread' (default), a question (Q3) or an experiment (E2)."),
    to: int = typer.Option(..., "--to", help="Which top-level comment (1-based) Scout replies to."),
    text: str = typer.Option(..., "--text"),
) -> None:
    """Scout's reply to an owner comment."""
    from scout.lab import ops

    ops.reply(_vault(ctx), slug, on, to, text)
    _ok(slug, f"reply {on}")


@app.command("veto")
def cli_veto(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    eid: str = typer.Argument(..., metavar="EID"),
    author: str = _AuthorOpt,
) -> None:
    """Veto a planned experiment."""
    from scout.lab import experiments

    _refuse_in_a_run("`lab veto`")
    experiments.veto(_vault(ctx), slug, eid, _handle(author))
    _ok(slug, f"veto {eid}")


# --- propose ---------------------------------------------------------------------------


def _evidence_pairs(items: list[str]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for item in items:
        target, sep, why = item.partition("=")
        if not sep:
            raise LabError(f"--evidence {item!r} must look like TARGET=WHY")
        pairs.append((target, why))
    return pairs


@app.command("propose")
def cli_propose(
    ctx: typer.Context,
    slug: str = typer.Option(..., "--slug"),
    title: str = typer.Option(..., "--title"),
    question: str = typer.Option(..., "--question"),
    open_questions: list[str] = typer.Option(..., "--open", help="An opening question (repeatable)."),
    evidence: list[str] = typer.Option([], "--evidence", help="TARGET=WHY (repeatable)."),
    visibility: str = typer.Option("normal", "--visibility", help="normal or private."),
    migration: bool = typer.Option(
        False, "--migration", help="One of the migration's grouping batch (outside the open-proposal cap, at most 8)."
    ),
) -> None:
    """Propose a new thread (status proposed)."""
    from scout.lab import ops

    ops.propose(
        _vault(ctx), slug, title, question, list(open_questions), _evidence_pairs(list(evidence)), visibility,
        migration=migration,
    )  # fmt: skip
    _ok(slug, "propose")


# --- migration -------------------------------------------------------------------------


@migration_app.command("status")
def cli_migration_status(ctx: typer.Context) -> None:
    """One line: 'not started', 'grouping pending: <k> of 8 proposals made' or 'done'."""
    from scout.lab import migration

    state = migration.read_state(_vault(ctx))
    if state is None:
        typer.echo("not started")
    elif state.state == "grouping-pending":
        typer.echo(f"grouping pending: {len(state.proposals)} of {migration.MAX_MIGRATION_PROPOSALS} proposals made")
    else:
        typer.echo("done")


@migration_app.command("sources")
def cli_migration_sources(
    ctx: typer.Context,
    as_json: bool = typer.Option(False, "--json", help="Print the migration-sources JSON document."),
    reader: str | None = _ReaderOpt,
) -> None:
    """What the grouping run reads: open queue items and research topic notes the reader may see."""
    from scout.lab import migration

    vault = _vault(ctx)
    labels, full = _labels(vault, reader)
    doc = migration.sources(vault, labels, full)
    if as_json:
        _dump(doc)
        return
    for item in doc["queue_items"]:
        typer.echo(f"queue\t{item['path']}\t{item['visibility']}\t{item['title']}")
    for note in doc["topic_notes"]:
        typer.echo(f"topic\t{note['path']}\t{note['visibility']}")
    for rel in doc["already_in_threads"]:
        typer.echo(f"in-thread\t{rel}")


@migration_app.command("finish")
def cli_migration_finish(ctx: typer.Context) -> None:
    """End the grouping: the marker says done."""
    from scout.lab import migration

    state = migration.finish(_vault(ctx))
    typer.echo(f"ok lab migration finished ({plural.count(len(state.proposals), 'proposal')})")


# --- sources ---------------------------------------------------------------------------


@sources_app.command("backfill")
def cli_sources_backfill(
    ctx: typer.Context,
    apply: bool = typer.Option(False, "--apply", help="Write the bullets (the owner's; without it, only the plan)."),
) -> None:
    """Link past findings to their notes, from git: an Evidence bullet for each research-run entry without one.

    The notes are those the entry's commit changed that the thread's Evidence names. One to three are written;
    with none, or four or more, the entry is left alone. Makes no commit.
    """
    from scout.lab import backfill

    vault = _vault(ctx)
    if not _labels(vault, None)[1]:
        raise LabError("`lab sources backfill` names private threads' notes; this reader may not see them")
    matches = backfill.plan(vault)
    for match in matches:
        why = {"write": "", "none": "nothing to write", "many": "too many: "}[match.state]
        line = f"{match.slug}  {match.stamp}  {why}{', '.join(match.notes)}"
        if match.private:
            line += f" ({plural.count(match.private, 'private note')} skipped)"
        typer.echo(line)
    states = [match.state for match in matches]
    none, many = states.count("none"), states.count("many")
    typer.echo(f"{states.count('write')} to write, {none} with nothing to write, {many} with too many")
    if not apply:
        typer.echo("Nothing changed. Add --apply to write.")
        return
    written = backfill.apply(vault, matches)
    typer.echo(f"Wrote {plural.count(written, 'entry', 'entries')}.")


# --- questions, understanding, evidence, timeline --------------------------------------


@question_app.command("add")
def cli_question_add(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    text: str = typer.Option(..., "--text"),
    by: str | None = typer.Option(None, "--by", help="Who raised it."),
) -> None:
    """Raise a question. Prints 'ok <slug> question <QID>', then the new QID alone on the last line."""
    from scout.lab import ops

    who = _handle(by, allow_scout=True) if by is not None else None
    qid = ops.question_add(_vault(ctx), slug, text, who)
    _ok(slug, f"question {qid}")
    typer.echo(qid)


@question_app.command("answer")
def cli_question_answer(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    qid: str = typer.Argument(..., metavar="QID"),
    note: str = typer.Option(..., "--note"),
    source: list[str] = _SourceOpt,
) -> None:
    """Answer a question."""
    from scout.lab import ops

    unlisted = ops.question_answer(_vault(ctx), slug, qid, note, sources=source)
    _ok(slug, f"answer {qid}")
    _name_unlisted(unlisted)


@question_app.command("drop")
def cli_question_drop(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    qid: str = typer.Argument(..., metavar="QID"),
    reason: str = typer.Option(..., "--reason"),
    owner_comment: int | None = typer.Option(
        None, "--owner-comment", help="The owner comment (1-based) behind the drop."
    ),
) -> None:
    """Drop a question."""
    from scout.lab import ops

    ops.question_drop(_vault(ctx), slug, qid, reason, owner_comment)
    _ok(slug, f"drop {qid}")


@understanding_app.command("set")
def cli_understanding_set(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    file: Path = typer.Option(..., "--file", help="UTF-8 text file with the new prose."),
) -> None:
    """Replace '## Current understanding'."""
    from scout.lab import ops

    ops.understanding_set(_vault(ctx), slug, _read_text(file))
    _ok(slug, "understanding")


@standing_app.command("set")
def cli_standing_set(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    file: Path = typer.Option(..., "--file", help="UTF-8 text file with the new prose."),
) -> None:
    """Replace '## Where it stands' (at most 5 lines, 800 characters)."""
    from scout.lab import ops

    ops.standing_set(_vault(ctx), slug, _read_text(file))
    _ok(slug, "standing")


@evidence_app.command("add")
def cli_evidence_add(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    target: str = typer.Option(..., "--target"),
    why: str = typer.Option(..., "--why"),
) -> None:
    """List a KB note as evidence."""
    from scout.lab import ops

    ops.evidence_add(_vault(ctx), slug, target, why)
    _ok(slug, "evidence")


@timeline_app.command("add")
def cli_timeline_add(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    tag: str = typer.Option(..., "--tag", help="research run, experiment, owner or proposal."),
    did: str = typer.Option(..., "--did"),
    found: str = typer.Option(..., "--found"),
    questions: str = typer.Option(..., "--questions"),
    steers: str | None = typer.Option(None, "--steers"),
    evidence: str | None = typer.Option(None, "--evidence"),
    source: list[str] = _SourceOpt,
) -> None:
    """Prepend a timeline entry."""
    from scout.lab import ops

    unlisted = ops.timeline_add(_vault(ctx), slug, tag, did, found, questions, steers, evidence, sources=source)
    _ok(slug, "timeline")
    _name_unlisted(unlisted)


# --- experiments -----------------------------------------------------------------------


@experiment_app.command("plan")
def cli_experiment_plan(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    short: str = typer.Option(..., "--short"),
    title: str = typer.Option(..., "--title"),
    question: list[str] = typer.Option(..., "--question", help="A question ID this answers (repeatable)."),
    file: Path = typer.Option(..., "--file", help="UTF-8 markdown body (## Hypothesis, ## Method, ## Data)."),
    cap: float | None = typer.Option(None, "--cap", help="Cost cap in USD."),
    timeout_hours: float | None = typer.Option(None, "--timeout-hours", help="Longest the run may take, in hours."),
    model: list[str] = typer.Option([], "--model", help="A model to fetch, as REPO@REVISION (repeatable)."),
    disk_budget: int | None = typer.Option(None, "--disk-budget", help="Disk the run may use, in bytes."),
) -> None:
    """Plan an experiment; prints 'ok <slug> plan <EID>'."""
    from scout.lab import experiments

    exp = experiments.plan(
        _vault(ctx), slug, short, title, list(question), _read_text(file), cap,
        timeout_hours=timeout_hours,
        models=[experiments.parse_model_flag(m) for m in model],
        disk_budget_bytes=disk_budget,
    )  # fmt: skip
    _ok(slug, f"plan {exp.eid}")


@experiment_app.command("start")
def cli_experiment_start(
    ctx: typer.Context, slug: str = typer.Argument(...), eid: str = typer.Argument(..., metavar="EID")
) -> None:
    """planned -> running."""
    from scout.lab import experiments

    experiments.start(_vault(ctx), slug, eid)
    _ok(slug, f"start {eid}")


@experiment_app.command("abandon")
def cli_experiment_abandon(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    eid: str = typer.Argument(..., metavar="EID"),
    reason: str | None = _ReasonOpt,
) -> None:
    """planned or running -> abandoned."""
    from scout.lab import experiments

    experiments.abandon(_vault(ctx), slug, eid, reason or "abandoned")
    _ok(slug, f"abandon {eid}")


@experiment_app.command("run")
def cli_experiment_run(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    eid: str = typer.Argument(..., metavar="EID"),
    command: list[str] = typer.Argument(..., metavar="-- CMD...", help="The script to run, after '--'."),
    timeout: int | None = typer.Option(
        None, "--timeout", min=1, help="Seconds; only lowers the owner's timeout, never raises it."
    ),
    detach: bool = typer.Option(
        False, "--detach", help="Start it under a supervisor and return; `lab experiment collect` reads the result."
    ),
) -> None:
    """Run a running experiment's script in the experiment sandbox.

    In a scheduled run the run's broker runs it (at most the owner's number a run, never queued); in the
    owner's own session this process does. Both hold it to the owner's notice, vetoes, unanswered owner
    comments and cost cap, and refuse a second run of an experiment already running. The broker runs nothing
    until the owner sets `"experiments_enabled": true` in its config.json. Exits with the script's exit;
    2 refused; 4 not run (no broker answered, or experiments are off); 5 this run's experiments are used.
    The last stderr line is `experiment ran: exit <n>`, `experiment refused: <reason>` or
    `experiment not run: <reason>`. With --detach (off until the owner sets `detached_max_hours` and
    `max_detached`) it is `experiment started: detached` once the supervisor is running; the deadline is the
    plan's `timeout_hours`, at most the owner's `detached_max_hours`.
    """
    import os

    from scout.sandbox import broker

    env = {**os.environ, "SCOUT_DATA_DIR": str(_vault(ctx))}
    if detach:
        code = broker.client_experiment(slug, eid, list(command), env=env, timeout_s=timeout, detach=True)
    else:
        code = broker.client_experiment(slug, eid, list(command), env=env, timeout_s=timeout)
    if code:
        raise typer.Exit(code)


@experiment_app.command("collect")
def cli_experiment_collect(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    eid: str = typer.Argument(..., metavar="EID"),
) -> None:
    """Where a detached experiment stands.

    In a scheduled run the run's broker answers; in the owner's own session this process reads the owner's
    record. The last stderr line is `experiment ran: exit <n>` (the script's exit and output tails follow the
    attached run's), `experiment running: <elapsed> of <deadline>` (exit 0), or (exit 4) `experiment not run
    [final]: <reason>` (the outcome is recorded) or `experiment not run [transient]: <reason>` (nothing was
    recorded; a later collect may answer differently). A supervisor that is gone without a result (a restart, a
    kill) has its script's processes swept first and is then `not run`.
    """
    import os

    from scout.sandbox import broker

    env = {**os.environ, "SCOUT_DATA_DIR": str(_vault(ctx))}
    code = broker.client_collect(slug, eid, env=env)
    if code:
        raise typer.Exit(code)


@experiment_app.command("stop")
def cli_experiment_stop(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    eid: str = typer.Argument(..., metavar="EID"),
    author: str = _AuthorOpt,
) -> None:
    """Owner verb: stop a detached experiment without vetoing it; its outcome is `stopped by the owner`."""
    import os

    from scout.lab import runs

    _refuse_in_a_run("`lab experiment stop`")
    signalled = runs.request_stop(_vault(ctx), slug, eid, os.environ, _handle(author))
    _ok(slug, f"stop {eid}")
    if not signalled:
        typer.echo(runs.STOP_PENDING, err=True)


@experiment_app.command("call")
def cli_experiment_call(
    model: str | None = typer.Option(None, "--model", help="Model name passed to claude."),
    prompt_file: Path = typer.Option(..., "--prompt-file", help="UTF-8 text file with the prompt."),
) -> None:
    """Make one metered model call from inside an experiment (via $SCOUT_LAB_METER).

    Prints the reply text. Exit 0 ok; 3 refused (this experiment's cost cap is reached, or the run's model
    is on this machine, where a metered call would go to Anthropic); 4 the meter is unreachable or the call
    failed (reason on stderr).
    """
    from scout.lab import meter

    try:
        reply = meter.meter_call(_read_text(prompt_file), model)
    except meter.MeterUnavailable as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(4) from None
    if reply.get("ok") is True and isinstance(reply.get("text"), str):
        typer.echo(reply["text"])
        return
    if reply.get("refused") == "cap":
        typer.echo(f"refused: cost cap reached (spent ${reply.get('spent_usd')} of ${reply.get('cap_usd')})", err=True)
        raise typer.Exit(3)
    if reply.get("refused") == meter.REFUSED_LOCAL_RUN:
        typer.echo(f"refused: {meter.LOCAL_RUN_REASON}", err=True)
        raise typer.Exit(3)
    typer.echo(str(reply.get("error") or "model call failed"), err=True)
    raise typer.Exit(4)


@experiment_app.command("finish")
def cli_experiment_finish(
    ctx: typer.Context,
    slug: str = typer.Argument(...),
    eid: str = typer.Argument(..., metavar="EID"),
    result_file: Path = typer.Option(..., "--result-file"),
    means_file: Path = typer.Option(..., "--means-file"),
    one_line: str = typer.Option(..., "--one-line"),
) -> None:
    """running -> done."""
    from scout.lab import experiments

    experiments.finish(_vault(ctx), slug, eid, _read_text(result_file), _read_text(means_file), one_line)
    _ok(slug, f"finish {eid}")
