"""Read-only replay of past scheduled runs against PR #1261. Prints counts and scrubbed shapes only.

  collect --transcripts DIR --vault DIR --limit N --out F       (PYTHONPATH: main)
  judge   --calls F --vault DIR --tree DIR --out F              (PYTHONPATH: that tree)
  kb      --calls F --vault DIR --tree DIR                      (PYTHONPATH: the PR)
  compare --calls F --before F --after F
"""
import argparse, json, os, re, shlex, signal, sys
from collections import Counter
from pathlib import Path

TOOLS = {"Bash", "Read", "Grep", "Glob", "Write", "Edit", "MultiEdit", "NotebookEdit"}
MARK = "scout-1261-replay"  # the session doing this replay names its folder; it is no scheduled run


def collect(a):
    from scout.sandbox.replay import scheduled_sessions

    picked = []
    for s in scheduled_sessions(a.transcripts, a.limit + 20):
        if MARK not in s.read_text(encoding="utf-8", errors="replace"):
            picked.append(s)
        if len(picked) == a.limit:
            break
    calls, seen, n, days = [], set(), 0, []
    for i, s in enumerate(picked):
        days.append(s.stat().st_mtime)
        for path in [s, *sorted((s.parent / s.stem / "subagents").glob("*.jsonl"))]:
            for line in path.open(encoding="utf-8", errors="replace"):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get("type") != "assistant":
                    continue
                content = (row.get("message") or {}).get("content")
                for b in content if isinstance(content, list) else []:
                    if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in TOOLS:
                        n += 1
                        c = {"tool_name": b["name"], "tool_input": b.get("input"),
                             "cwd": row.get("cwd") or str(a.vault), "session_id": row.get("sessionId")}
                        k = json.dumps(c, sort_keys=True)
                        if k not in seen:
                            seen.add(k)
                            calls.append(json.dumps({"run": i, "call": c}))
    a.out.write_text("".join(c + "\n" for c in calls), encoding="utf-8")
    import datetime as d

    span = [d.datetime.fromtimestamp(t).strftime("%Y-%m-%d") for t in (min(days), max(days))] if days else []
    print(f"runs {len(picked)} ({' to '.join(span)}), tool calls {n}, distinct {len(calls)}, "
          f"Bash {sum(json.loads(c)['call']['tool_name'] == 'Bash' for c in calls)}")


def load(p):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def right_tree(a):
    import scout

    if not Path(scout.__file__).resolve().is_relative_to(a.tree.resolve()):
        sys.exit(f"wrong engine: {scout.__file__}")


def run_env(a):
    env = {k: os.environ[k] for k in ("HOME", "PATH") if k in os.environ}
    env |= {"SCOUT_DATA_DIR": str(a.vault), "SCOUT_MODE": "briefing", "SCOUT_READER": "autonomous"}
    for k in [k for k in os.environ if k.startswith("SCOUT_")]:
        del os.environ[k]
    os.environ.update(env)
    return env


class Slow(Exception):
    pass


def judge(a):
    right_tree(a)
    env = run_env(a)
    from scout.hooks import kb_read_gate as gate
    from scout.kb import hook_paths
    from scout.kb.reader import resolve_reader

    def slow(*_):
        raise Slow

    signal.signal(signal.SIGALRM, slow)
    with a.out.open("w", encoding="utf-8") as out:
        for row in load(a.calls):
            hook_paths.begin_removal_walks()
            signal.alarm(20)
            try:
                why = gate.decide(row["call"], reader=resolve_reader(None, env), mode="briefing", env=env)
                said = "allow" if why is None else "deny"
            except Slow:
                said, why = "slow", None
            except Exception as e:  # noqa: BLE001
                said, why = "error", type(e).__name__
            finally:
                signal.alarm(0)
            gate._PENDING_AUDIT.clear()
            out.write(json.dumps([said, why]) + "\n")


SETS = re.compile(r"""(?<![\w$])SCOUT_DATA_DIR(\+?=)("[^"]*"|'[^']*'|[^\s;&|)]*)""")


def kind(value, vault):
    v = value.strip("\"'")
    if v in ("$SCOUT_DATA_DIR", "${SCOUT_DATA_DIR}"):
        return "itself"
    if v in ("$PWD", "${PWD}", "$(pwd)", "."):
        return "PWD"
    if "$" in v or "`" in v:
        return "built from another variable"
    if v.startswith(("/", "~")):
        same = os.path.realpath(os.path.expanduser(v)) == os.path.realpath(vault)
        return "literal path, the vault" if same else "literal path, NOT the vault"
    return "empty" if not v else "other text"


def compare(a):
    calls, was, now = load(a.calls), load(a.before), load(a.after)
    if not len(calls) == len(was) == len(now):
        sys.exit("the replay didn't finish")
    print("before:", dict(Counter(x[0] for x in was)), " after:", dict(Counter(x[0] for x in now)))
    changed, runs = Counter(), set()
    for row, (w, _), (n, why) in zip(calls, was, now):
        if w == n:
            continue
        cmd = str((row["call"]["tool_input"] or {}).get("command", ""))
        forms = sorted({f"{op} {kind(v, a.vault)}" for op, v in SETS.findall(cmd)}) or ["no plain assignment"]
        verb = "scoutctl kb" if re.search(r"scoutctl\S*\s+kb\b", cmd) else "scoutctl" if "scoutctl" in cmd else "other"
        changed[(w, n, row["call"]["tool_name"], "; ".join(forms), verb, "SCOUT_DATA_DIR" in (why or ""))] += 1
        runs.add(row["run"])
    for (w, n, tool, forms, verb, named), k in changed.most_common():
        print(f"CHANGED {k}: {tool} {w}->{n} | sets: {forms} | runs: {verb} | reason names it: {named}")
    print(f"RESULT gate: {sum(changed.values())} changed decisions in {len(runs)} runs")


OPT = re.compile(r"^--(repo|kb-root)(?:=(.*))?$")


def kb(a):
    right_tree(a)
    env = run_env(a)
    from scout.cli import _scheduled_vault

    n, out, bad, bare, setters, setrun = Counter(), Counter(), set(), Counter(), Counter(), set()
    for row in load(a.calls):
        if row["call"]["tool_name"] != "Bash":
            continue
        cmd = str((row["call"]["tool_input"] or {}).get("command", ""))
        for op, v in SETS.findall(cmd):
            setters[f"{op} {kind(v, a.vault)}"] += 1
            setrun.add(row["run"])
        if not re.search(r"scoutctl\S*\s+(kb|query)\b", cmd):
            continue
        body = re.sub(r"<<-?\s*(['\"]?)(\w+)\1.*?\n\2\b", " ", cmd, flags=re.S)
        try:
            lex = shlex.shlex(body.replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
            lex.whitespace_split, lex.commenters = True, ""
            words = list(lex)
        except ValueError:
            n["not splittable"] += 1
            words = body.split()
        i = 0
        while i < len(words) - 1:
            if not (words[i].strip("\"'").endswith(("scoutctl", "SCOUTCTL", "SCOUTCTL}")) and words[i + 1] in ("kb", "query")):
                i += 1
                continue
            group, j, opts = words[i + 1], i + 2, {}
            while j < len(words) and not re.fullmatch(r"[;&|()]+", words[j]):
                if m := OPT.match(words[j]):
                    opts[m[1]] = m[2] if m[2] is not None else (words[j + 1] if j + 1 < len(words) else "")
                j += 1
            n[f"{group} calls"] += 1
            bare["bare scoutctl" if words[i] == "scoutctl" else "scripts/scoutctl or a path"] += 1
            for name, v in opts.items():
                for spell in ("SCOUT_DATA_DIR", "HOME"):
                    v = v.replace("${%s}" % spell, env[spell]).replace("$" + spell, env[spell])
                cwd = row["call"]["cwd"] if os.path.isdir(row["call"]["cwd"]) else str(a.vault)
                v = v.replace("${PWD}", cwd).replace("$PWD", cwd).replace("$(pwd)", cwd)
                if "$" in v or "`" in v:
                    out[f"{group} --{name}: can't tell (variable)"] += 1
                    continue
                os.chdir(cwd)
                p = Path(os.path.expanduser(v))
                _, why = _scheduled_vault(p, None) if name == "repo" else _scheduled_vault(None, str(p))
                out[f"{group} --{name}: " + ("passes" if why is None else "REFUSED")] += 1
                if why is not None:
                    bad.add(row["run"])
            i = j
    print("setters of SCOUT_DATA_DIR in Bash text (raw, may be prose):", dict(setters), "in", len(setrun), "runs")
    print("calls:", dict(n), dict(bare))
    print("RESULT options:", dict(out) or "none used", "| runs with a refusal:", len(bad))


top = argparse.ArgumentParser()
sub = top.add_subparsers(dest="what", required=True)
for name, fn, need in (("collect", collect, "transcripts vault out"), ("judge", judge, "calls vault tree out"),
                       ("kb", kb, "calls vault tree"), ("compare", compare, "calls before after vault")):
    p = sub.add_parser(name)
    p.set_defaults(fn=fn)
    for o in need.split():
        p.add_argument("--" + o, type=Path, required=True)
    p.add_argument("--limit", type=int, default=50)
args = top.parse_args()
args.fn(args)
