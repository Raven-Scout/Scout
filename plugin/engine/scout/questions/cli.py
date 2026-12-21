"""``scoutctl questions``: the questions Scout could not decide without the owner (design D6).

Thin wrappers over :mod:`scout.questions`. Top-level imports stay minimal (Typer, stdlib, ``scout.errors``) so
``scoutctl`` startup is unaffected. Write commands print ``changed`` paths with ``--json`` and never commit. A
scheduled run may not call the owner's verbs (only the owner answers); ``done`` is the one write a run makes,
to remove an inbox entry it has acted on. The vault is ``paths.data_dir(--vault)``.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import typer

from scout.errors import QuestionError
from scout.questions.collect import Found

app = typer.Typer(
    help="Questions Scout could not decide without you: list them, answer, decide, snooze.", no_args_is_help=True
)

GONE = "that question is no longer there; reload the list (a run may have settled it)"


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


# Every run reads the answers inbox: a stray paste stays out of its context.
ANSWER_MAX = 10_000


def _refuse_in_a_run(what: str, vault: Path) -> None:
    """Refuse unless this process is shown to be the owner's: the Lab's owner verbs' test
    (:func:`scout.sandbox.broker.scheduled_caller`), so not the environment alone. A run that scrubbed
    ``SCOUT_MODE`` is still refused by its sandbox or its wrapper among the ancestors, and the run hook denies
    these verbs by name too (:data:`scout.kb.live_run.QUESTIONS_OWNER_FORM`)."""
    import os

    from scout.sandbox import broker

    why = broker.scheduled_caller(os.environ, vault)
    if why:
        raise QuestionError(f"{what} is the owner's, and {why}: a scheduled run only reads the questions")


def _changed(paths_: list[str], as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps({"schema_version": 1, "changed": paths_}, ensure_ascii=False, indent=2))
    else:
        typer.echo("changed " + " ".join(paths_))


def _now_stamp(vault: Path) -> str:
    from scout import config

    return config.now(vault).strftime("%Y-%m-%d %H:%M")


def _inbox_rel(vault: Path) -> str:
    from scout import layout

    return layout.for_vault(vault).paths["answers_inbox"]


STATE_REL = ".scout-state/questions.json"
_JsonOpt = typer.Option(False, "--json", help="Print the result as JSON (the app's contract).")


@app.command("list")
def cli_list(
    ctx: typer.Context, as_json: bool = typer.Option(False, "--json", help="Print the questions JSON.")
) -> None:
    """The questions: counts by reason and one line each (no passages), or the JSON document with --json."""
    import os

    from scout import config
    from scout.kb.reader import is_scheduled
    from scout.questions import report

    vault = _vault(ctx)
    for_run = is_scheduled(os.environ)
    doc = report.document(vault, today=config.today(vault), for_run=for_run)
    if as_json:
        typer.echo(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        typer.echo(report.format_text(doc, report.stoplist(vault, for_run=for_run)))


def _known(vault: Path, qid: str) -> Found:
    from scout import config
    from scout.questions import report

    found = report.find(vault, qid, config.today(vault))
    if found is None:
        raise QuestionError(GONE)
    return found


def _put(ctx: typer.Context, qid: str, verb: str, text: str, as_json: bool, *, stop: bool = False) -> None:
    from scout.questions import inbox, state, vouch

    vault = _vault(ctx)
    _refuse_in_a_run(f"`questions {verb}`", vault)
    found = _known(vault, qid)
    changed = []
    if stop:
        # Stoplist first: if the inbox write then fails, the question stays hidden rather than answered without a row.
        state.stop(vault, found)
        changed.append(STATE_REL)
    elif qid in state.load(vault).snoozed:
        # Answered or handed to Scout: its snooze goes now, in the owner's write, since a run's `done` never
        # writes the state file (runs can't: it is on their protected list).
        state.unsnooze(vault, qid)
        changed.append(STATE_REL)
    entry = inbox.Entry(qid, verb, _now_stamp(vault), found.file, found.reason, found.question, text)
    # The owner's record first (outside the vault, where no run can write): a run reads only the entries it vouches
    # for, so one it wrote into the file itself never passes for the owner's (scout.questions.vouch).
    vouch.record(vault, entry)
    inbox.put(vault, entry)
    changed.insert(0, _inbox_rel(vault))
    _changed(changed, as_json)


@app.command("answers")
def cli_answers(ctx: typer.Context) -> None:
    """The answers inbox as a run acts on it: only the entries the owner's record vouches for, each as the inbox
    holds it, then the ids of any it doesn't (not the owner's: never act on one, leave it in the file).

    Read-only, and open to runs (``scout.questions.vouch``). A run's reader sees only entries about notes it may
    read, as with ``list``.
    """
    import os

    from scout.kb.reader import is_scheduled
    from scout.questions import inbox, report, vouch

    vault = _vault(ctx)
    entries = inbox.read(vault)
    if is_scheduled(os.environ):
        gate = report._Gate(vault, None)
        entries = [e for e in entries if gate.allows(e.file)]
    good, bad, error = vouch.verified(entries)
    lines = [f"answers {len(good)}, not the owner's {len(bad)}"]
    if error:
        lines.append(f"the owner's record can't be read, so no entry is verified: {error}")
    for e in good:
        lines += ["", inbox.render_entry(e).rstrip("\n")]
    if bad:
        lines += ["", "not the owner's (no record of it; never act on it, leave it in the file):"]
        lines += [f"{e.id}\t{e.verb}\t{e.file}" for e in bad]
    typer.echo("\n".join(lines))


@app.command("answer")
def cli_answer(
    ctx: typer.Context,
    id: str = typer.Argument(..., help="The question's id (q-...)."),
    text: str = typer.Option(..., "--text", help="Your answer."),
    as_json: bool = _JsonOpt,
) -> None:
    """Answer a question: the next run writes the fact and removes the marker."""
    if not text.strip():
        raise QuestionError("an answer needs some text")
    if len(text) > ANSWER_MAX:
        raise QuestionError(
            f"an answer is at most {ANSWER_MAX:,} characters (this one has {len(text):,}); "
            "put a long one in a note and link it"
        )
    # A pasted CRLF answer would leave a lone "\r" at the end of each quoted line.
    _put(ctx, id, "answer", text.replace("\r\n", "\n").replace("\r", "\n").strip(), as_json)


@app.command("decide")
def cli_decide(ctx: typer.Context, id: str = typer.Argument(...), as_json: bool = _JsonOpt) -> None:
    """Let Scout decide: the next run picks the most likely answer and records that it guessed."""
    _put(ctx, id, "decide", "", as_json)


@app.command("dismiss")
def cli_dismiss(ctx: typer.Context, id: str = typer.Argument(...), as_json: bool = _JsonOpt) -> None:
    """Do not ask again: the next run removes the marker, and the question goes on the stoplist."""
    _put(ctx, id, "dismiss", "", as_json, stop=True)


@app.command("snooze")
def cli_snooze(
    ctx: typer.Context,
    id: str = typer.Argument(...),
    until: str | None = typer.Option(None, "--until", help="YYYY-MM-DD (default: tomorrow)."),
    as_json: bool = _JsonOpt,
) -> None:
    """Hide a question until a date (default tomorrow); it comes back by itself."""
    from datetime import timedelta

    from scout import config
    from scout.questions import state

    vault = _vault(ctx)
    _refuse_in_a_run("`questions snooze`", vault)
    today = config.today(vault)
    if until is None:
        day = today + timedelta(days=1)
    else:
        try:
            day = date.fromisoformat(until)
        except ValueError:
            raise QuestionError(f"bad --until {until!r}; use YYYY-MM-DD") from None
        if day <= today:
            raise QuestionError(f"--until {until} is not after today ({today.isoformat()})")
    _known(vault, id)
    state.snooze(vault, id, day)
    _changed([STATE_REL], as_json)


@app.command("reopen")
def cli_reopen(ctx: typer.Context, id: str = typer.Argument(...), as_json: bool = _JsonOpt) -> None:
    """Undo: drop the snooze, the inbox entry and the stoplist row of a question, whichever exist."""
    from scout.questions import inbox, state

    vault = _vault(ctx)
    _refuse_in_a_run("`questions reopen`", vault)
    st = state.load(vault)
    has_entry = any(e.id == id for e in inbox.read(vault))
    if id not in st.snoozed and not has_entry and not st.stopped(id):
        raise QuestionError(GONE)
    changed: list[str] = []
    if has_entry and inbox.drop(vault, id):
        changed.append(_inbox_rel(vault))
    if id in st.snoozed:
        state.unsnooze(vault, id)
    if st.stopped(id):
        state.unstop(vault, id)
    if id in st.snoozed or st.stopped(id):
        changed.append(STATE_REL)
    _changed(changed, as_json)


@app.command("done")
def cli_done(
    ctx: typer.Context,
    id: str = typer.Argument(..., help="The id of the inbox entry the run has acted on (q-...)."),
    as_json: bool = _JsonOpt,
) -> None:
    """A run's own verb: remove the answers inbox entry it has acted on.

    The one write a scheduled run makes here. It takes the questions lock, so an answer the owner sends while the
    run works is never lost to a hand edit of the file. It never writes ``.scout-state/questions.json``, which is
    the owner's (on a run's protected list): a dismissed question stays on the stoplist, and the owner's answer
    already dropped any snooze.
    """
    from scout.questions import inbox

    vault = _vault(ctx)
    if not inbox.drop(vault, id):
        raise QuestionError(GONE)
    _changed([_inbox_rel(vault)], as_json)
