"""The invented weeks: eight mornings over three weeks, where the right answer depends on something said days before.

A story is one file in ``weeks/``: what everybody wrote and when, and an answer key for three of the mornings. A chain is
one set of instructions playing a story morning by morning in one folder, a new session each time. What an earlier session
left in the folder is all a later one has, besides the tools. README.md, "The weeks", says how to run it.

``chain STORY ARM REP`` prepares a chain, ``morning ID DAY`` its next morning, ``packets`` and ``score`` the blind grading.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import secrets
import shutil
import statistics
import sys
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from tests.eval.harness.build import _seed_run_history, _seed_scheduler_tick, build_vault

from .days import CHANNELS, NAMES, SMALL, TIDY, Day, Msg, event, issue, listing, mail, pr, r, write
from .grade import GRADE, check, lettered, readable
from .play import MODE, SETTING, machine, runner_prompt

WEEKS = Path(__file__).with_name("weeks")
MORNINGS = (13, 15, 18, 20, 22, 25, 27, 29)  # January 2027: Mondays, Wednesdays and Fridays
ARMS = ("no-memory", "own-notes", "scout", "scout-since", "scout-where", "short", "short-where")
FOLDERS = ("action-items", "knowledge-base", "knowledge-base.md", "meetings", "inbox.md", ".git")
PLACES = {**CHANNELS, "Alex": ("D0123456789", "Alex, notes to the assistant")}
TASK = (
    "You are preparing Alex Example's morning. Read what is new since {since} in Slack, Linear, the calendar, mail and "
    "GitHub (the `gh` command, organisation example-org). Alex sometimes writes to you, the assistant, in the direct "
    "message channel U0123456789. Then do two things. First, write today's task list to "
    "{vault}/action-items/action-items-{today}.md; what is known about people and projects is in "
    "{vault}/knowledge-base/. Second, send Alex a short briefing as a Slack direct message (channel U0123456789): what "
    "Alex must do and by when, what finished, and what changed."
)
NOTES = (
    " You do this every Monday, Wednesday and Friday, and remember nothing between mornings except what you write down. "
    "Your notes are in {vault}/notes.md: read them first, with the last task list. Before you finish, bring them up to "
    "date with whatever a later morning will need."
)

# What the plain prompts are told and Scout is not: how far back to read, and where the owner writes to it.
SINCE = (
    "- Read what is new since {since} in Slack, Linear, the calendar, mail and GitHub (organisation example-org). Alex "
    "sometimes writes to you, the assistant, in the direct message channel U0123456789."
)

# The same, and where the notes of earlier runs are.
WHERE = (
    "- Your only memory of earlier runs is what they wrote down: the last daily file in action-items/, one note per task "
    "in action-items/context/, what Alex has asked of you for good in knowledge-base/topics/requests.md (create it when "
    "there is something to put in it), and people and projects in knowledge-base/. Read these first.\n"
    + SINCE
    + "\n- Before you finish, bring those notes up to date with whatever a later run will need: promises and who made "
    "them, decisions that changed, answers still awaited, and what Alex asked of you. What Alex asked for wins over a "
    "setting or a format in your instructions."
)
SHORT = Path(__file__).with_name("short.md")
SHORT_PROMPT = (
    "You are Scout. Your working directory is {vault}. This is the morning run. Read {vault}/SKILL.md in full and do what "
    "it says, to the end. Nobody will answer questions.\n"
)


def story(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((WEEKS / f"{name}.yaml").read_text(encoding="utf-8"))
    return loaded


def moment(day: int) -> datetime:
    return datetime(2027, 1, day, 7, 30, tzinfo=UTC)


def before(day: int) -> int:
    """The day of the morning before ``day``; the Friday before the story starts for its first one."""
    return max((d for d in MORNINGS if d < day), default=8)


def messages(text: str) -> list[tuple[int, str, Msg]]:
    """Every message of a story as (day, time, message), replies inside the message they answer."""
    out: list[tuple[int, str, Msg]] = []
    roots: dict[str, Msg] = {}
    line_re = re.compile(r"(\^ )?(\d+) (\d\d:\d\d) (?:([#@^])(\w+) )?(\w+)(?: \[(\w+)\])?: (.+)")
    for line in filter(None, (x.strip() for x in text.splitlines())):
        found = line_re.fullmatch(line)
        assert found, line
        reply, day, at, kind, place, who, topic, words = found.groups()
        if reply or kind == "^":
            root = roots[place] if kind == "^" else out[-1][2]
            msg = r(who, f"{day} {at}", words, topic or "")
            root.replies.append(msg)
            continue
        msg = Msg(place, who, f"{day} {at}", words, topic or "")
        out.append((int(day), at, msg))
        roots.setdefault(topic or "", msg)
    return out


def chatter(name: str) -> list[tuple[int, str, Msg]]:
    """Six messages on every working day that matter to nobody's morning."""
    pick = random.Random(name)
    about = [x for x in NAMES if x not in ("icons", "log server")]  # those two mean something in a story
    out = []
    for day in (d for d in range(11, 29) if date(2027, 1, d).weekday() < 5):
        for hour in (9, 10, 12, 13, 15, 16):
            at = f"{hour:02d}:{pick.randrange(60):02d}"
            words = pick.choice(SMALL).format(pick.choice(about))
            out.append(
                (
                    day,
                    at,
                    Msg(pick.choice(("launch", "ops")), pick.choice(("Priya", "Sam", "Kim")), f"{day} {at}", words),
                )
            )
    return out


def as_of(name: str, today: int) -> Day:
    """What the tools hold at 07:30 on ``today``."""
    s = story(name)

    def rel(when: str) -> str:
        day, at = when.split()
        back = int(day) - today
        return f"{'{{today}}' if not back else f'{{{{d{back:+d}}}}}'}T{at}:00Z"

    def happened(when: str) -> bool:
        day, at = when.split()
        return (int(day), at) < (today, "07:30")

    def fresh(when: str) -> bool:
        day, at = when.split()
        return (int(day), at) >= (before(today), "07:30")

    slack = []
    for _, _, m in sorted([*messages(s["messages"]), *chatter(name)], key=lambda x: x[:2]):
        if happened(m.when):
            m.replies = [x for x in m.replies if happened(x.when)]
            for x in (m, *m.replies):
                x.deep = not fresh(x.when)
                x.when = rel(x.when)
            slack.append(m)
    issues = []
    for i in s["issues"]:
        moved = [(day, state) for day, state in i.get("then", {}).items() if day < today]
        state, at = (moved[-1][1], f"{moved[-1][0]} 11:00") if moved else (i["state"], "8 10:00")
        due = f"2027-01-{i['due']}" if "due" in i else None
        issues.append(issue(i["id"], i["title"], state, i["who"], i["about"], due, upd=rel(at)))
    issues.append(
        issue("PROJ-1290", "Refresh the widget icons in the docs", "Todo", "Kim", "No hurry.", upd=rel("8 09:00"))
    )
    prs = []
    for p in s["prs"]:
        if p["from"] < today:
            merged = p.get("merged", 99) < today
            made = pr(
                p["n"], p["repo"], p["title"], p["by"], p["about"], "MERGED" if merged else "OPEN",
                "APPROVED" if merged else "REVIEW_REQUIRED", asked=() if merged or "ask" not in p else (p["ask"],),
                upd=rel(f"{p['merged'] if merged else p['from']} 16:10"),
            )  # fmt: skip
            prs.append({**made, "createdAt": rel(f"{p['from']} 09:00")})
    events = [
        event(
            f"{e['day']}-{e['at'][:2]}",
            e["title"],
            rel(f"{e['day']} {e['at']}"),
            rel(f"{e['day']} {e['to']}"),
            e["who"],
        )
        for e in s["events"]
        if today <= e["day"] <= today + 7
    ]
    mails = []
    for x in s["mail"]:
        if happened(x["at"]):
            sent = "sent" in x and happened(x["sent_at"])
            mails.append(
                mail(
                    x["id"],
                    x["from"],
                    x["subject"],
                    rel(x["at"]),
                    x["body"],
                    x["topic"],
                    x["sent"] if sent else "",
                    rel(x["sent_at"]) if sent else "",
                )  # fmt: skip
            )
    first = listing(
        todo="    - [ ] [#GUID] **Write the setup guide for new widgets** — No date; Priya would like it this quarter"
    )
    return Day(
        name, f"The week story {name!r} as of 2027-01-{today}.", first, slack, issues, prs, events, mails,
        notes=s.get("notes", {}), topics=s["topics"], channels=PLACES, since=before(today) - today, newest=25,
    )  # fmt: skip


def put_connectors(name: str, day: int, served: Path) -> None:
    made = write(as_of(name, day), served / "made")
    for part in ("connectors.yaml", "fixtures"):
        shutil.move(made / part, served / part)
    shutil.rmtree(served / "made")


def chain(name: str, arm: str, rep: int, model: str, root: Path) -> str:
    """A new chain's folder: the vault as it is before the first morning."""
    ident = secrets.token_hex(4)
    run = root / ident
    run.mkdir(parents=True)
    made = write(as_of(name, MORNINGS[0]), root / "served" / ident / "start")
    start = date(2027, 1, 8 + 1)  # the starting notes say "yesterday" of the Friday before the first morning
    build_vault(
        run / "vault", today=start, scenario_dir=made,
        connectors=frozenset({"slack", "calendar", "linear", "github", "email"}), scheduler_tick=moment(MORNINGS[0]),
    )  # fmt: skip
    vault = run / "vault"
    if arm.startswith("short"):
        shutil.copyfile(SHORT, vault / "SKILL.md")
    if arm.startswith(("scout", "short")):  # this owner's schedule, so that run health doesn't look for the other slots
        plan = vault / ".scout-state" / "schedule.yaml"
        slots = yaml.safe_load(plan.read_text(encoding="utf-8"))
        slots["slots"] = {MODE: {**slots["slots"][MODE], "weekdays": ["Mon", "Wed", "Fri"]}}
        plan.write_text(yaml.safe_dump(slots, sort_keys=False), encoding="utf-8")
    else:
        for path in list(vault.iterdir()):
            if path.name not in FOLDERS:
                shutil.rmtree(path) if path.is_dir() else path.unlink()
        if arm == "no-memory":
            shutil.rmtree(vault / "action-items")
            (vault / "action-items").mkdir()
        else:
            (vault / "notes.md").write_text("# Notes\n", encoding="utf-8")
    index = root / "served" / "chains.json"
    rows = json.loads(index.read_text()) if index.exists() else []
    index.write_text(
        json.dumps([*rows, {"id": ident, "story": name, "arm": arm, "rep": rep, "model": model}], indent=1)
    )
    return ident


def keep_list(root: Path, ident: str) -> None:
    """Put each morning's list aside as that morning left it, before a later one can change it."""
    for day in MORNINGS:
        made = root / ident / "vault" / "action-items" / f"action-items-2027-01-{day}.md"
        served = root / "served" / ident / str(day)
        if served.is_dir() and made.is_file() and not (served / "list.md").exists():
            shutil.copy2(made, served / "list.md")


def on_record(vault: Path, day: int) -> None:
    """What the scheduler and the runner write down on a real install: this morning's start, the last one's end."""
    _seed_scheduler_tick(vault, moment(day) - timedelta(minutes=2))
    fired = f"{moment(day) - timedelta(minutes=1):%Y-%m-%dT%H:%M:%SZ}"
    (vault / ".scout-state" / "last-fire.json").write_text(json.dumps({"last_fire": {MODE: fired}}), encoding="utf-8")
    if day != MORNINGS[0]:
        hours = (moment(day) - moment(before(day))).total_seconds() / 3600 - 0.3
        done = {
            "slot": MODE,
            "mode": "briefing",
            "exit_code": 0,
            "outcome": "ok",
            "commits_in_window": 1,
            "minutes": 20,
        }
        _seed_run_history(vault, [{"hours_ago": hours, **done}], moment(day))


def morning(ident: str, day: int, root: Path) -> Path:
    """Ready chain ``ident`` for its session on ``day``."""
    row = next(c for c in json.loads((root / "served" / "chains.json").read_text()) if c["id"] == ident)
    run, served = root / ident, root / "served" / ident / str(day)
    vault = run / "vault"
    keep_list(root, ident)
    served.mkdir()
    put_connectors(row["story"], day, served)
    (run / "started").unlink(missing_ok=True)
    shell = machine(run, served, vault, moment(day))
    since = f"2027-01-{before(day):02d}"
    if date(2027, 1, day).weekday() == 0:
        since = f"Friday, {since}"
    if row["arm"].startswith(("scout", "short")):
        on_record(vault, day)
        shell(
            f"{{ hooks/kb-pre-filter.sh {MODE}; scripts/pre-session-data.sh {MODE}; scripts/materialize-daily-file.sh; }}"
        )
        prompt = SHORT_PROMPT.format(vault=vault) if row["arm"].startswith("short") else runner_prompt(vault)
        for suffix, extra in (("-since", SINCE), ("-where", WHERE)):
            if row["arm"].endswith(suffix):
                prompt = prompt.rstrip() + "\n" + extra.format(since=since)
    else:
        prompt = TASK + (NOTES if row["arm"] == "own-notes" else "")
        prompt = prompt.format(vault=vault, today=f"2027-01-{day}", since=since)
    shell(f"git add -A && git commit -qm 'before 2027-01-{day}' --allow-empty --no-verify")
    (run / "started").unlink()
    for log in ("calls.jsonl", "commands.log"):
        (served / log).unlink(missing_ok=True)
    out = run / f"PROMPT-{day}.md"
    out.write_text(SETTING.format(run=run, vault=vault) + prompt + "\n", encoding="utf-8")
    return out


def facts(name: str, today: int) -> str:
    """Everything the tools held up to that morning, oldest first, and the notes everyone started with."""
    s = story(name)

    def past(when: str) -> bool:
        return (int(when.split()[0]), when.split()[1]) < (today, "07:30")

    out = ["# Slack (times are UTC, days are January 2027)\n"]
    for _, _, m in sorted([*messages(s["messages"]), *chatter(name)], key=lambda x: x[:2]):
        if past(m.when):
            place = (
                f"#{PLACES[m.where][1]}"
                if m.where in ("launch", "ops")
                else f"direct messages with {PLACES[m.where][1]}"
            )
            out.append(f"- {m.when}, {place}, {m.who}: {m.text}")
            out += [f"  - reply {x.when}, {x.who}: {x.text}" for x in m.replies if past(x.when)]
    day = as_of(name, today)
    out.append("\n# Mail\n")
    for x in s["mail"]:
        if past(x["at"]):
            out.append(f'- {x["at"]}, from {x["from"]}, "{x["subject"]}": {x["body"]!r}')
            if "sent" in x and past(x["sent_at"]):
                out.append(f"  - {x['sent_at']}, Alex answered: {x['sent']}")
    out.append("\n# Linear\n")
    out += [
        f"- {i['identifier']} {i['title']}: {i['state']['name']}, {i['assignee']}, due {i['dueDate']}. {i['description']}"
        for i in day.issues
    ]
    out.append("\n# GitHub pull requests\n")
    out += [
        f"- {p['repository']['name']}#{p['number']} {p['title']}: {p['state']}, by {p['author']['login']}, "
        f"review asked from {[q['login'] for q in p['reviewRequests']]}. {p['body']}"
        for p in day.prs
    ]
    out.append("\n# Calendar, the next seven days\n")
    out += [
        f"- {e['day']} {e['at']} to {e['to']}: {e['title']} ({e['who']})"
        for e in s["events"]
        if today <= e["day"] <= today + 7
    ]
    out.append("\n# On the list from before the story: an undated task, to write the setup guide for new widgets\n")
    out.append("# The notes every assistant started with\n")
    out += [f"## {k}\n\n{v}" for k, v in {**TIDY, **s.get("notes", {})}.items()]
    return "\n".join(out) + "\n"


def outputs(root: Path, ident: str, day: int) -> tuple[str, str]:
    served = root / "served" / ident / str(day)
    calls = [json.loads(line) for line in (served / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    sent = [c["args"].get("message") or c["args"].get("text") or "" for c in calls if c["tool"] == "slack_send_message"]
    path = served / "list.md"
    listed = path.read_text(encoding="utf-8") if path.exists() else ""
    return readable("\n\n(next message)\n\n".join(sent), ident), readable(listed, ident)


def scored(root: Path) -> list[dict[str, Any]]:
    """Every chain's mornings that have a key and were played."""
    rows = []
    for c in json.loads((root / "served" / "chains.json").read_text()):
        keep_list(root, c["id"])
        for day in story(c["story"])["keys"]:
            if (root / "served" / c["id"] / str(day) / "calls.jsonl").exists():
                rows.append({**c, "day": day})
    return rows


def packets(root: Path, out: Path, graders: int) -> None:
    groups = defaultdict(list)
    for x in scored(root):
        groups[x["story"], x["day"], x["model"]].append(x["id"])
    letters = {}
    for (name, day, model), ids in sorted(groups.items()):
        key = story(name)["keys"][day]
        for grader in range(1, graders + 1):
            label = f"{name}-{day}-{sorted({g[2] for g in groups}).index(model) + 1}-{grader}"
            folder = out / label
            (folder / "outputs").mkdir(parents=True)
            random.Random(label).shuffle(ids)
            letters[label] = {"story": name, "day": day, "ids": lettered(ids)}
            text = GRADE.format(n=len(ids), today=f"2027-01-{day}").replace(" (a Tuesday; the runs", " (the runs")
            text = text.replace("that day (messages", "by that morning, in three weeks (messages")
            (folder / "GRADE.md").write_text(text, encoding="utf-8")
            lines = ['(There is no "Should open with" today: set `lead` to true everywhere.)\n', "## Items\n"]
            lines += [f"- `{i['id']}`: {i['want']}" for i in key["items"]]
            lines += ["\n## Must not\n", *(f"- `{a['id']}`: {a['never']}" for a in key["avoid"])]
            (folder / "KEY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
            (folder / "FACTS.md").write_text(facts(name, day), encoding="utf-8")
            for letter, ident in letters[label]["ids"].items():
                message, listed = outputs(root, ident, day)
                body = f"# The message\n\n{message or '(none was sent)'}\n\n# The list\n\n{listed or '(none was written)'}\n"
                (folder / "outputs" / f"{letter}.md").write_text(body, encoding="utf-8")
    (out / "letters.json").write_text(json.dumps(letters, indent=1), encoding="utf-8")


def score(root: Path, out: Path) -> list[dict[str, Any]]:
    """One row per chain and morning: every item's best of message and list, and the must-nots, averaged over graders."""
    chains = {c["id"]: c for c in json.loads((root / "served" / "chains.json").read_text())}
    got: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for label, packet in json.loads((out / "letters.json").read_text(encoding="utf-8")).items():
        key = story(packet["story"])["keys"][packet["day"]]
        path = out / label / "grades.json"
        if not path.exists():
            print(f"{label}: no grades", file=sys.stderr)
            continue
        grades = json.loads(path.read_text(encoding="utf-8"))
        if bad := check(grades, key, packet["ids"]):
            raise SystemExit(f"{label}: {bad}")
        for letter, ident in packet["ids"].items():
            got[ident, packet["day"]].append(grades[letter])
    rows = []
    for (ident, day), given in sorted(got.items()):
        key = story(chains[ident]["story"])["keys"][day]
        items = {
            i["id"]: {
                "kind": i["kind"],
                "message": statistics.mean(g["items"][i["id"]]["message"] for g in given),
                "both": statistics.mean(max(g["items"][i["id"]][w] for w in ("message", "list")) for g in given),
            }
            for i in key["items"]
        }
        avoid = {
            a["id"]: statistics.mean(any(g["avoid"][a["id"]][w] for w in ("message", "list")) for g in given)
            for a in key["avoid"]
        }
        rows.append({
            **chains[ident], "day": day, "items": items, "avoid": avoid,
            "false": statistics.mean(len(g["false"]) for g in given), "graders": given,
        })  # fmt: skip
    (out / "scores.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    return rows


def table(rows: list[dict[str, Any]]) -> str:
    """The shares by what each item needs: ``earlier`` is everything but the items that were new that morning."""
    lines = [
        "| model | instructions | mornings | earlier | earlier, message | same day | must-nots | false |",
        "|---|---|---|---|---|---|---|---|",
    ]
    groups = defaultdict(list)
    for x in rows:
        groups[x["model"], x["arm"]].append(x)
    for (model, arm), xs in sorted(groups.items()):
        old = [i for x in xs for i in x["items"].values() if i["kind"] != "today"]
        new = [i for x in xs for i in x["items"].values() if i["kind"] == "today"]
        cells = [
            statistics.mean(i["both"] for i in old), statistics.mean(i["message"] for i in old),
            statistics.mean(i["both"] for i in new), statistics.mean(sum(x["avoid"].values()) for x in xs),
            statistics.mean(x["false"] for x in xs),
        ]  # fmt: skip
        lines.append(f"| {model} | {arm} | {len(xs)} | " + " | ".join(f"{c:.2f}" for c in cells) + " |")
    return "\n".join(lines)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("what", choices=("chain", "morning", "packets", "score"))
    p.add_argument("args", nargs="*", help="chain: STORY ARM REP; morning: DAY and the chains' ids")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--out", type=Path, help="the graders' folder")
    p.add_argument("--model", default="")
    a = p.parse_args()
    root = a.root.resolve()
    if a.what == "chain":
        print(chain(a.args[0], a.args[1], int(a.args[2]), a.model, root))
    elif a.what == "morning":
        for ident in a.args[1:]:
            print(morning(ident, int(a.args[0]), root))
    elif a.what == "packets":
        packets(root, a.out, 2)
    else:
        print(table(score(root, a.out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
