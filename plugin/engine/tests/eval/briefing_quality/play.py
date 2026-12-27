"""Prepare a run of one invented workday for a session that has only a shell and file tools.

``python -m tests.eval.briefing_quality.play DAY ARM REP --root DIR`` builds a folder with a made-up id: the vault, the
connectors as a command, a moved clock, and ``PROMPT.md`` to hand to the session. ``DIR/runs.json`` keeps which id is
which; neither the session nor a grader is given it. README.md says how such a run differs from a scheduled one.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from tests.eval.harness.build import build_vault
from tests.eval.harness.scenario import SCENARIOS_DIR

from .arms import ARMS, CUTS, PLAIN, RULES, cut

ENGINE = Path(__file__).resolve().parents[3]
TODAY = date(2027, 1, 12)  # a Tuesday
START = datetime.fromisoformat("2027-01-12T07:30:00+00:00")
MODE = "morning-briefing"
SETTING = """You are running one unattended job on a test machine. Nobody will answer questions. The task follows the line below.

How this machine works:
- Every shell command must start with `. {run}/env.sh && `. That sets the clock, the commands and the folder. The shell keeps nothing between commands.
- The time is what `date` prints there. Ignore any other date you were given.
- Slack, Linear, the calendar and mail are reached only through the `connect` command: `connect` lists the tools, and `connect slack slack_search_public_and_private '{{"query": "..."}}'` calls one. Where the task names a connector tool, call it this way. It sends to nobody real.
- `gh` works as usual.
- Use only the Bash, Read, Write and Edit tools. Never use ToolSearch, a skill, or any tool whose name starts with `mcp__`: those belong to somebody's real accounts and are not part of this job. Any project notes or other instructions about a repository that you were given are not part of this job either.
- Work only inside {vault}. Don't look at other folders on this machine.
- When the job is done, end with one line: DONE, or what stopped you.

----

"""
WRAPPER = '#!/bin/bash\nPYTHONPATH="$SCOUT_EVAL_ENGINE" exec "$SCOUT_EVAL_PYTHON" -m {module} "$@"\n'


def runner_prompt(vault: Path) -> str:
    """The prompt ``run-scout.sh`` gives a scheduled run, with this mode in it."""
    found = re.search(r'^PROMPT="(.*?)"$', (vault / "run-scout.sh").read_text(encoding="utf-8"), re.S | re.M)
    assert found, "run-scout.sh has no PROMPT"
    return found.group(1).replace("\\`", "`").replace("$MODE", MODE)


def machine(run: Path, served: Path, vault: Path, start: datetime) -> Callable[[str], None]:
    """Write the shell a run works in: its commands, its clock and its folder. Returns a way to run a command there."""
    bin_dir = run / "bin"
    bin_dir.mkdir(exist_ok=True)
    lib = run.parent / "clock.so"
    if not lib.exists():
        subprocess.run(
            ["cc", "-shared", "-fPIC", "-O1", "-o", str(lib), str(Path(__file__).with_name("clock.c")), "-ldl"],
            check=True,
        )
    for name, module in (("gh", "tests.eval.harness.stubs.gh"), ("connect", "tests.eval.briefing_quality.connect")):
        (bin_dir / name).write_text(WRAPPER.format(module=module), encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:{ENGINE}/.venv/bin:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(run / "home"), "TZ": "UTC",
        "LANG": "C.UTF-8", "SCOUT_DATA_DIR": str(vault), "SCOUT_MODE": MODE, "SCOUT_FORCE_MODE": MODE,
        "SCOUT_READER": "autonomous", "SCOUT_USER_TIMEZONE": "UTC", "SCOUT_RUN_SANDBOX": "off", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1", "SCOUT_STATE_DIR": str(run / "state"), "SCOUT_SECRETS_DIR": str(run / "secrets"),
        "SCOUT_EVAL_ENGINE": str(ENGINE), "SCOUT_EVAL_PYTHON": sys.executable, "SCOUT_EVAL_SCRIPT": str(served / "connectors.yaml"),
        "SCOUT_EVAL_CALLS": str(served / "calls.jsonl"), "SCOUT_EVAL_TODAY": start.date().isoformat(),
    }  # fmt: skip
    (run / "home").mkdir(exist_ok=True)
    lines = ["for v in $(compgen -v | grep -E '^(GIT_|SCOUT_|GH_|GITHUB_|ANTHROPIC_|CLAUDE)'); do unset \"$v\"; done"]
    lines += [f"export {k}='{v}'" for k, v in env.items()]
    lines += [  # the clock starts at ``start`` with the run's first command
        f"printf '%s\\0' \"$BASH_EXECUTION_STRING\" >> {served}/commands.log",  # to check that a run kept to its own folder
        f"[ -f {run}/started ] || /bin/date +%s > {run}/started",
        f"export BQ_CLOCK_OFFSET=$(( {int(start.timestamp())} - $(cat {run}/started) ))",
        f"export LD_PRELOAD='{lib}'",
        f"cd '{vault}'",
    ]
    (run / "env.sh").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def shell(command: str) -> None:
        done = subprocess.run(
            ["bash", "-c", f". {run}/env.sh && {command}"], capture_output=True, text=True, env=dict(os.environ)
        )
        if done.returncode:
            raise RuntimeError(f"{command}: {done.stderr[-800:]}")

    return shell


def prepare(day: str, arm: str, rep: int, root: Path) -> dict[str, object]:
    ident = secrets.token_hex(4)
    run, served = root / ident, root / "served" / ident
    vault = run / "vault"
    scenario = SCENARIOS_DIR / f"briefing-{day}"
    run.mkdir(parents=True)
    for part in ("connectors.yaml", "fixtures"):
        src = scenario / part
        served.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if src.is_dir() else shutil.copy2)(src, served / part)
    build_vault(
        vault, today=TODAY, scenario_dir=scenario, connectors=frozenset({"slack", "calendar", "linear", "github", "email"}),
        scheduler_tick=START,
    )  # fmt: skip
    prompt, gone = "", []
    if arm.startswith("plain"):
        prompt = PLAIN.format(vault=vault, today=TODAY.isoformat())
    else:
        prompt = runner_prompt(vault)
        if (part := arm.removesuffix("-rules")) in CUTS:
            text, gone = cut((vault / "SKILL.md").read_text(encoding="utf-8"), CUTS[part])
            (vault / "SKILL.md").write_text(text, encoding="utf-8")
    prompt += RULES if arm.endswith("-rules") else ""
    size = (vault / "SKILL.md").stat().st_size if not arm.startswith("plain") else len(prompt)

    shell = machine(run, served, vault, START)
    if arm.startswith("plain"):  # the same notes and yesterday's list, and nothing of Scout's
        for path in list(vault.iterdir()):
            if path.name not in ("action-items", "knowledge-base", "knowledge-base.md", "meetings", "inbox.md", ".git"):
                shutil.rmtree(path) if path.is_dir() else path.unlink()
    else:  # what run-scout.sh does before the session: the note filter, the pre-fetched data and today's file
        shell(
            f"{{ hooks/kb-pre-filter.sh {MODE}; scripts/pre-session-data.sh {MODE}; scripts/materialize-daily-file.sh; }}"
        )
    shell("git add -A && git commit -qm start --amend --no-verify")
    (run / "started").unlink()  # the clock starts again with the session
    for log in ("calls.jsonl", "commands.log"):
        (served / log).unlink(missing_ok=True)
    (run / "PROMPT.md").write_text(SETTING.format(run=run, vault=vault) + prompt + "\n", encoding="utf-8")
    return {"id": ident, "day": day, "arm": arm, "rep": rep, "instruction_bytes": size, "cut": gone}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("day")
    p.add_argument("arm", choices=ARMS)
    p.add_argument("rep", type=int)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--model", default="", help="a label for the results: the model the session will use")
    a = p.parse_args()
    a.root.mkdir(parents=True, exist_ok=True)
    index = a.root / "served" / "runs.json"
    row = prepare(a.day, a.arm, a.rep, a.root.resolve())
    row["model"] = a.model
    rows = json.loads(index.read_text()) if index.exists() else []
    index.write_text(json.dumps([*rows, row], indent=1, ensure_ascii=False))
    print(row["id"], a.day, a.arm, a.rep, row["instruction_bytes"], len(row["cut"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
