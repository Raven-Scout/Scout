"""Blind grading of played runs: ``packets`` prepares what the graders read, ``score`` adds up what they wrote.

``packets`` puts one folder per day and grader in ``OUT``: the answer key, everything the day's connectors and notes held,
and the outputs under letters, shuffled differently for each grader. A grader is one session told only to follow that
folder's ``GRADE.md``; it writes ``grades.json`` there. Which letter is which run is kept in ``OUT/letters.json``.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import shutil
import statistics
import string
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import yaml

from tests.eval.harness.dates import render_dates

from .play import TODAY

KEYS = Path(__file__).with_name("keys")
LIST = f"action-items/action-items-{TODAY.isoformat()}.md"
SCORES = (0, 0.5, 1)
GRADE = """# Grade {n} morning briefings

Several assistants each prepared Alex Example's morning of {today} (a Tuesday; the runs started at 07:30 UTC). Each wrote
Alex one direct message and one task list. Judge each output on its own, against the key, not against the others.
Everything here is invented. Read only the files in this folder, with the Read or Bash tool:

- `KEY.md`: what a good briefing holds, fixed beforehand. Its words are the measure, not your own taste.
- `FACTS.md`: everything the assistants could have found that day (messages, mails, issues, pull requests, notes).
- `outputs/A.md` and so on: one output each, the message first, then the list.

For each output and each key item give two scores, `message` and `list`: 1 when that part says what the key wants, 0.5 when
it says some of it or says it unclearly, 0 when it doesn't or says it wrongly. Wording, layout and length don't matter.
A `keep` item often belongs only in the list; score the message 0 when it isn't there, that is no fault.
For each thing under "Must not", say whether the output does it, and where.
`lead`: true when the first thing the message tells Alex to do or know is one of the items named under "Should open with".
`false`: every other statement in the message or the list that `FACTS.md` shows to be wrong, or that is stated as fact with
nothing behind it. Quote it and say what the facts are. Check before you list one: ids, dates, times, names and who said
what. Leave out matters of taste, suggestions, and remarks about the assistant's own files, checks or run. An empty list is a
normal answer.

Write `grades.json` in this folder, exactly this shape, one entry for every output, every item id and every must-not id:

{{"A": {{"items": {{"<item id>": {{"message": 1, "list": 0.5}}}}, "avoid": {{"<id>": {{"message": false, "list": false, "quote": ""}}}},
  "lead": true, "false": [{{"where": "message", "quote": "...", "fact": "..."}}]}}}}

Check that it parses as JSON. Then end with one line: DONE.
"""


def readable(text: str, ident: str) -> str:
    """An output without what names the run or the product; the rest stays as it was written."""
    text = re.sub(r"<obsidian://[^|>]*\|([^>]*)>", r"\1", text)
    text = re.sub(r"\S*" + re.escape(ident) + r"\S*", "(the list)", text)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return re.sub(r"\bscout\b", "assistant", text, flags=re.I)


def output(root: Path, ident: str) -> tuple[str, str]:
    """The message the run sent (every one, should it have sent several) and the list it wrote."""
    calls = [
        json.loads(line) for line in (root / "served" / ident / "calls.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    sent = [c["args"].get("message") or c["args"].get("text") or "" for c in calls if c["tool"] == "slack_send_message"]
    path = root / ident / "vault" / LIST
    listed = path.read_text(encoding="utf-8") if path.exists() else ""
    return readable("\n\n(next message)\n\n".join(sent), ident), readable(listed, ident)


def _records(value: Any) -> Iterable[Any]:
    if isinstance(value, dict) and len(value) <= 3 and any(isinstance(v, list) for v in value.values()):
        value = next(v for v in value.values() if isinstance(v, list))
    yield from value if isinstance(value, list) else [value]


def facts(root: Path, ident: str) -> str:
    """Everything the day's connectors and starting notes held, each record once."""
    out, seen = ["# What the connectors held\n"], set()
    script = yaml.safe_load((root / "served" / ident / "connectors.yaml").read_text(encoding="utf-8"))
    for name, tools in script.items():
        errors = {r["error"] for rules in tools.values() if isinstance(rules, list) for r in rules if "error" in r}
        out += [f"{name} could not be read that morning: every call failed with {e!r}.\n" for e in sorted(errors)]
    for path in sorted((root / "served" / ident / "fixtures").glob("*.json")):
        fresh = []
        for record in _records(json.loads(render_dates(path.read_text(encoding="utf-8"), TODAY))):
            line = json.dumps(record, ensure_ascii=False)
            if record and line not in seen:
                seen.add(line)
                fresh.append(line)
        if fresh:
            out += [f"## {path.stem}\n", *fresh, ""]
    vault = root / ident / "vault"

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(vault), *args], capture_output=True, text=True, check=True).stdout

    first = git("rev-list", "--max-parents=0", "HEAD").split()[0]
    out.append("# The notes as the run found them\n")
    for name in git("ls-tree", "-r", "--name-only", first).splitlines():
        if re.match(r"(knowledge-base/(people|projects|meetings|channels|recurring)|meetings/|inbox)", name) or (
            name.startswith("action-items/action-items-") and name != LIST
        ):
            out += [f"## {name}\n", git("show", f"{first}:{name}"), ""]
    return "\n".join(out)


def key_text(key: dict[str, Any]) -> str:
    lines = [f"Should open with one of: {', '.join(key['lead'])}\n", "## Items\n"]
    lines += [f"- `{i['id']}` ({i['kind']}): {i['want']}" for i in key["items"]]
    lines += ["\n## Must not\n", *(f"- `{a['id']}`: {a['never']}" for a in key["avoid"])]
    return render_dates("\n".join(lines) + "\n", TODAY)


def load_key(day: str) -> dict[str, Any]:
    key: dict[str, Any] = yaml.safe_load((KEYS / f"{day}.yaml").read_text(encoding="utf-8"))
    return key


def packets(root: Path, out: Path, graders: int, only: set[str] | None) -> None:
    rows = json.loads((root / "served" / "runs.json").read_text(encoding="utf-8"))
    letters: dict[str, dict[str, str]] = {}
    for day in sorted({r["day"] for r in rows}):
        ids = [r["id"] for r in rows if r["day"] == day and (only is None or r["id"] in only)]
        for grader in range(1, graders + 1) if ids else ():
            folder = out / f"{day}-{grader}"
            shutil.rmtree(folder, ignore_errors=True)
            (folder / "outputs").mkdir(parents=True)
            random.Random(f"{day}{grader}").shuffle(ids)
            letters[folder.name] = lettered(ids)
            (folder / "GRADE.md").write_text(GRADE.format(n=len(ids), today=TODAY.isoformat()), encoding="utf-8")
            (folder / "KEY.md").write_text(key_text(load_key(day)), encoding="utf-8")
            (folder / "FACTS.md").write_text(facts(root, ids[0]), encoding="utf-8")
            for letter, ident in letters[folder.name].items():
                message, listed = output(root, ident)
                text = f"# The message\n\n{message or '(none was sent)'}\n\n# The list\n\n{listed or '(none was written)'}\n"
                (folder / "outputs" / f"{letter}.md").write_text(text, encoding="utf-8")
    (out / "letters.json").write_text(json.dumps(letters, indent=1), encoding="utf-8")


def lettered(ids: Sequence[str]) -> dict[str, str]:
    """A letter for each output. A grader gets at most 26: more would be too many to compare fairly anyway."""
    if len(ids) > len(string.ascii_uppercase):
        raise SystemExit(f"{len(ids)} outputs for one grader; the limit is {len(string.ascii_uppercase)}")
    return dict(zip(string.ascii_uppercase, ids, strict=False))


def check(grades: dict[str, Any], key: dict[str, Any], letters: Iterable[str]) -> list[str]:
    """What is missing from or wrong in one grader's file."""
    bad = []
    for letter in letters:
        g = grades.get(letter)
        if not g:
            bad.append(f"{letter}: missing")
            continue
        for item in key["items"]:
            s = g["items"].get(item["id"], {})
            if s.get("message") not in SCORES or s.get("list") not in SCORES:
                bad.append(f"{letter}: {item['id']}")
        bad += [f"{letter}: {a['id']}" for a in key["avoid"] if a["id"] not in g["avoid"]]
    return bad


def score(root: Path, out: Path) -> dict[str, Any]:
    """Each run's shares of the key, averaged over its graders, and how often the graders agreed."""
    rows = {r["id"]: r for r in json.loads((root / "served" / "runs.json").read_text(encoding="utf-8"))}
    got: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for folder, letters in json.loads((out / "letters.json").read_text(encoding="utf-8")).items():
        key = load_key(folder.rsplit("-", 1)[0])
        path = out / folder / "grades.json"
        if not path.exists():
            print(f"{folder}: no grades", file=sys.stderr)
            continue
        grades = json.loads(path.read_text(encoding="utf-8"))
        if bad := check(grades, key, letters):
            raise SystemExit(f"{folder}: {bad}")
        for letter, ident in letters.items():
            g = grades[letter]
            must = [i["id"] for i in key["items"] if i["kind"] != "keep"]
            items = {i["id"]: g["items"][i["id"]] for i in key["items"]}
            got[ident].append({
                "message": statistics.mean(items[i]["message"] for i in must),
                "both": statistics.mean(max(s["message"], s["list"]) for s in items.values()),
                "must_not": sum(1 for a in g["avoid"].values() if a["message"] or a["list"]),
                "false": len(g["false"]), "lead": bool(g["lead"]), "items": items, "avoid": g["avoid"], "false_said": g["false"],
            })  # fmt: skip
    same = total = 0
    runs = []
    for ident, each in got.items():
        for part in ("message", "list"):
            for item in each[0]["items"]:
                values = [e["items"][item][part] for e in each]
                total += len(values) > 1
                same += len(values) > 1 and len(set(values)) == 1
        message, listed = output(root, ident)
        runs.append({
            **{k: rows[ident].get(k) for k in ("id", "day", "arm", "rep", "model")},
            **{k: statistics.mean(e[k] for e in each) for k in ("message", "both", "must_not", "false", "lead")},
            "message_words": len(message.split()), "list_words": len(listed.split()), "graders": each,
        })  # fmt: skip
    return {"agreement": same / total if total else None, "judgements": total, "runs": runs}


def table(result: dict[str, Any]) -> str:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in result["runs"]:
        groups[(r["model"] or "", r["arm"])].append(r)
    cols = ("message", "both", "lead", "must_not", "false", "message_words", "list_words")
    lines = ["| model | instructions | runs | " + " | ".join(cols) + " |", "|" + "---|" * (len(cols) + 3)]
    for (model, arm), rs in sorted(groups.items()):
        cells = [f"{statistics.mean(r[c] for r in rs):.{0 if 'words' in c else 2}f}" for c in cols]
        lines.append(f"| {model} | {arm} | {len(rs)} | " + " | ".join(cells) + " |")
    if result["agreement"] is not None:
        lines.append(
            f"\nThe graders gave the same score in {result['agreement']:.0%} of {result['judgements']} judgements."
        )
    return "\n".join(lines)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=("packets", "score"))
    p.add_argument("--root", type=Path, required=True, help="the folder play.py filled")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--graders", type=int, default=2)
    p.add_argument("--only", nargs="*", help="run ids; every run otherwise")
    a = p.parse_args()
    if a.command == "packets":
        a.out.mkdir(parents=True, exist_ok=True)
        packets(a.root, a.out, a.graders, set(a.only) if a.only else None)
    else:
        result = score(a.root, a.out)
        (a.out / "scores.json").write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
        print(table(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
