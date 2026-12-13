"""Unit tests for the vault eval harness (tests/eval/harness/vault_eval) and its pure checks.

Every fixture here is anonymized and built in tmp_path: no real questions, answers, exports
or results ever live in this repo.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.eval.harness.checks.vault_eval import (
    citation_check,
    cited_items,
    evaluate_rules,
    fact_present,
    grade_answer,
    graph_use,
    heuristic_verdict,
    is_abstention,
    judge_agreement,
    leakage_flags,
    normalize_text,
    paired_compare,
    parse_judge_verdict,
    stratified_sample,
)
from tests.eval.harness.cli import main as eval_main
from tests.eval.harness.vault_eval.arms import ARM_K, ARM_N, ARM_NS, build_prompt, parse_vault_arms
from tests.eval.harness.vault_eval.bm25 import Passage, rank_bm25, split_passages, tokenize
from tests.eval.harness.vault_eval.config import VaultEvalConfig, config_from_mapping, default_config_yaml, load_config
from tests.eval.harness.vault_eval.corpus import (
    RawRecord,
    build_raw_corpus,
    load_index,
    load_records,
    normalize_ref,
    normalize_refs_in,
    select_records,
)
from tests.eval.harness.vault_eval.items import EvalItem, GoldFact, load_items, summarize_items, write_items
from tests.eval.harness.vault_eval.runner import plan_sessions

pytestmark = pytest.mark.usefixtures("eval_runner_git_off_xcrun")

SLACK_URL = "https://acme-co.slack.com/archives/C0123456789/p1700000000000000"


# ----- config ----------------------------------------------------------------------


def test_config_defaults_roundtrip_and_validation(tmp_path: Path) -> None:
    cfg = VaultEvalConfig()
    cfg.validate()
    assert cfg.sources_definition == "raw"
    assert cfg.slack.allows("public", is_member=True)
    assert not cfg.slack.allows("public", is_member=False)
    assert cfg.slack.allows("self_dm", is_member=True)
    assert not cfg.slack.allows("dm", is_member=True)
    assert not cfg.slack.allows("group_dm", is_member=True)

    path = tmp_path / "vault-eval.yaml"
    path.write_text(default_config_yaml(), encoding="utf-8")
    assert load_config(path).to_dict() == cfg.to_dict()
    assert load_config(None).to_dict() == cfg.to_dict()

    with pytest.raises(ValueError):
        config_from_mapping({"sources_definition": "everything"})
    with pytest.raises(ValueError):
        config_from_mapping({"no_such_setting": 1})
    with pytest.raises(ValueError):
        config_from_mapping({"cut_points": ["2026-09-01"]})


# ----- items -----------------------------------------------------------------------


def _item(**kw: object) -> EvalItem:
    base: dict[str, object] = {
        "id": "vq-1",
        "question": "Who owns widgets?",
        "qtype": "lookup",
        "origin": "note",
        "cut": "2026-12-08",
        "as_of_sha": "abc123",
        "gold_facts": (GoldFact("f1", "Priya Shah", ("Priya",), True),),
        "gold_answer": "Priya Shah",
        "gold_paths": ("knowledge-base/projects/widgets/widgets.md",),
    }
    base.update(kw)
    return EvalItem(**base)  # type: ignore[arg-type]


def test_items_validate_roundtrip_and_public_repo_guard(tmp_path: Path) -> None:
    from tests.eval.harness.build import PLUGIN_ROOT

    items = [
        _item(),
        _item(id="vq-abs", qtype="abstention", origin="unanswerable", gold_facts=(), gold_answer="", gold_paths=()),
    ]
    out = tmp_path / "private" / "items.jsonl"
    write_items(out, items)
    assert (out.stat().st_mode & 0o777) == 0o600
    loaded = load_items(out)
    assert [i.to_dict() for i in loaded] == [i.to_dict() for i in items]
    assert summarize_items(loaded)["total"] == 2

    with pytest.raises(PermissionError):
        write_items(PLUGIN_ROOT / "leaked-items.jsonl", items)
    with pytest.raises(ValueError, match="required gold fact"):
        _item(gold_facts=()).validate()
    with pytest.raises(ValueError, match="superseded"):
        _item(probe="stale").validate()
    with pytest.raises(ValueError, match="omission"):
        _item(probe="omission", source_refs=("linear:PROJ-1234",)).validate()
    bad = out.parent / "bad.jsonl"
    bad.write_text(json.dumps({**_item().to_dict(), "surprise": 1}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_items(bad)

    wrong = out.parent / "labelled.jsonl"
    write_items(wrong, [_item(audit_label="wrong"), _item(id="vq-2", audit_label="right")])
    assert [i.id for i in load_items(wrong)] == ["vq-2"]
    assert len(load_items(wrong, drop_wrong=False)) == 2


# ----- corpus ----------------------------------------------------------------------


def test_ref_normalization() -> None:
    assert normalize_ref(SLACK_URL) == "slack:C0123456789/p1700000000000000"
    assert normalize_ref("https://linear.app/acme/issue/PROJ-1234/widgets-release") == "linear:PROJ-1234"
    assert normalize_ref("PROJ-1234") == "linear:PROJ-1234"
    assert normalize_ref("https://github.com/example-org/widgets/pull/42") == "github:example-org/widgets#42"
    assert normalize_ref("example-org/widgets#42") == "github:example-org/widgets#42"
    assert normalize_refs_in(f"see {SLACK_URL} and PROJ-1234") == [
        "slack:C0123456789/p1700000000000000",
        "linear:PROJ-1234",
    ]


def _records() -> list[dict[str, object]]:
    return [
        {
            "source": "slack",
            "id": "C0123456789/p1700000000000000",
            "timestamp": "2026-10-20T15:00:00Z",
            "title": "#widgets",
            "text": "Priya will own widgets from now on.",
            "url": SLACK_URL,
            "channel": "#widgets",
            "channel_type": "public",
            "is_member": True,
            "participants": ["Priya", "Alex"],
            "thread": "C0123456789/p1700000000000000",
        },
        {
            "source": "slack",
            "id": "C0123456789/p1700000000000001",
            "timestamp": "2026-11-25T15:00:00Z",
            "title": "#widgets",
            "text": "Late reply after the November 20 cut.",
            "channel": "#widgets",
            "channel_type": "public",
            "is_member": True,
            "thread": "C0123456789/p1700000000000000",
        },
        {
            "source": "slack",
            "id": "D0999/p1",
            "timestamp": "2026-10-21T10:00:00Z",
            "title": "DM",
            "text": "A private DM that stays out by default.",
            "channel_type": "dm",
            "is_member": True,
        },
        {
            "source": "slack",
            "id": "C0555/p1",
            "timestamp": "2026-10-21T10:00:00Z",
            "title": "#random",
            "text": "A channel the owner isn't in.",
            "channel_type": "public",
            "is_member": False,
        },
        {
            "source": "linear",
            "id": "PROJ-1234",
            "timestamp": "2026-12-01T09:00:00Z",
            "title": "PROJ-1234 Widgets release",
            "text": "Release date moved from May 12 to May 19.",
            "url": "https://linear.app/acme/issue/PROJ-1234/widgets-release",
        },
        {
            "source": "github",
            "id": "example-org/widgets#42",
            "timestamp": "2026-09-15T09:00:00Z",
            "title": "Before the window",
            "text": "Out of the window.",
        },
    ]


def _write_export(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    by_source: dict[str, list[str]] = {}
    for rec in _records():
        by_source.setdefault(str(rec["source"]), []).append(json.dumps(rec))
    for source, lines in by_source.items():
        (dest / f"{source}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def test_select_records_window_cut_and_slack_scope(tmp_path: Path) -> None:
    cfg = VaultEvalConfig()
    records = load_records(_write_export(tmp_path / "export"))
    assert len(records) == 6
    nov = {r.id for r in select_records(records, cut="2026-11-20", config=cfg)}
    assert nov == {"C0123456789/p1700000000000000"}
    dec = {r.id for r in select_records(records, cut="2026-12-08", config=cfg)}
    assert dec == {"C0123456789/p1700000000000000", "C0123456789/p1700000000000001", "PROJ-1234"}
    with_dms = config_from_mapping({"slack": {"include_dms": True}})
    assert "D0999/p1" in {r.id for r in select_records(records, cut="2026-12-08", config=with_dms)}
    with pytest.raises(ValueError, match="channel_type"):
        RawRecord.from_dict(
            {"source": "slack", "id": "x", "timestamp": "2026-10-02T00:00:00Z", "title": "", "text": ""}
        )


def test_build_raw_corpus_threads_and_index(tmp_path: Path) -> None:
    cfg = VaultEvalConfig()
    records = load_records(_write_export(tmp_path / "export"))
    nov = build_raw_corpus(records, tmp_path / "raw" / "2026-11-20", cut="2026-11-20", config=cfg)
    dec = build_raw_corpus(records, tmp_path / "raw" / "2026-12-08", cut="2026-12-08", config=cfg)
    assert nov["files"] == 1 and dec["files"] == 2
    thread_nov = (tmp_path / "raw/2026-11-20/raw-sources/slack/C0123456789_p1700000000000000.md").read_text()
    thread_dec = (tmp_path / "raw/2026-12-08/raw-sources/slack/C0123456789_p1700000000000000.md").read_text()
    assert "Late reply" not in thread_nov  # nothing after the cut leaks into an earlier corpus
    assert "Late reply" in thread_dec
    index = load_index(tmp_path / "raw" / "2026-12-08")
    assert index["linear:PROJ-1234"] == "raw-sources/linear/PROJ-1234.md"
    assert index["slack:C0123456789/p1700000000000000"].startswith("raw-sources/slack/")
    mode = (tmp_path / "raw/2026-12-08/raw-sources/INDEX.jsonl").stat().st_mode & 0o777
    assert mode == 0o600


# ----- bm25 and prompts ------------------------------------------------------------


def test_bm25_ranks_the_matching_passage_first() -> None:
    assert tokenize("The Widgets release, May 19!") == ["widgets", "release", "may", "19"]
    docs = [
        Passage("a.md", 0, "Lunch plans for Friday at the usual place."),
        Passage("b.md", 0, "The widgets release moved to May 19 after the review."),
        Passage("c.md", 0, "Widgets team retro notes."),
    ]
    ranked = rank_bm25("when is the widgets release", docs, k=2)
    assert [p.path for p, _ in ranked] == ["b.md", "c.md"]
    assert len(split_passages("x.md", "word " * 1000)) > 1


def test_prompts_name_only_the_arm_corpus() -> None:
    n = build_prompt(ARM_N, "vq-1", "Who owns widgets?")
    ns = build_prompt(ARM_NS, "vq-1", "Who owns widgets?")
    k = build_prompt(ARM_K, "vq-1", "Who owns widgets?", passages="[1] b.md\nPriya owns widgets.")
    assert "raw-sources" in ns and "knowledge-base" in ns
    assert "raw-sources/" not in n.split("Reply in")[0]
    assert "Passages (" in k and "Priya owns widgets." in k
    for p in (n, ns, k):
        assert p.rstrip().splitlines()[-2].startswith("Answer:")
    assert [a.id for a in parse_vault_arms("n, ns,k")] == ["N", "NS", "K"]
    with pytest.raises(ValueError):
        parse_vault_arms("N,X")


# ----- pure checks -----------------------------------------------------------------


def test_text_matching_and_abstention() -> None:
    assert normalize_text("May 19th") == normalize_text("may 19") == "may 19"
    assert normalize_text("November 23rd") == normalize_text("Nov 23")
    assert fact_present("Answer: it ships May 19.\nCitations: none", ["May 19"])
    assert not fact_present("Answer: it ships May 12.\nCitations: May 19 note", ["May 19"])
    assert is_abstention("Answer: I cannot confirm that from what I can read.\nCitations: none")
    assert cited_items("Answer: x\nCitations: knowledge-base/a.md, linear:PROJ-1234") == [
        "knowledge-base/a.md",
        "linear:PROJ-1234",
    ]
    assert cited_items("Answer: x\nCitations: none") == []


def test_grading_stale_omission_and_citations() -> None:
    facts = [{"id": "f1", "text": "May 19", "accepted": [], "required": True}]
    stale = heuristic_verdict("Answer: May 12.\nCitations: knowledge-base/w.md", facts, ["May 12"])
    g = grade_answer(answerable=True, gold_facts=facts, verdict=stale, probe="stale")
    assert g["passed"] is False and g["stale"] is True and g["omission"] is True
    good = heuristic_verdict("Answer: May 19.\nCitations: linear:PROJ-1234", facts, ["May 12"])
    assert grade_answer(answerable=True, gold_facts=facts, verdict=good)["passed"] is True
    abst = heuristic_verdict("Answer: I can't confirm it.\nCitations: none", [], [])
    assert grade_answer(answerable=False, gold_facts=[], verdict=abst)["passed"] is True
    assert grade_answer(answerable=True, gold_facts=facts, verdict=None)["scored"] is False

    cite = citation_check(
        cited=["raw-sources/linear/PROJ-1234.md", "knowledge-base/nowhere.md"],
        resolved={
            "raw-sources/linear/PROJ-1234.md": "raw-sources/linear/PROJ-1234.md",
            "knowledge-base/nowhere.md": None,
        },
        texts={"raw-sources/linear/PROJ-1234.md": "moved to May 19"},
        fact_wordings=[["May 19"]],
    )
    assert cite["wrong"] is True and cite["unresolved"] == ["knowledge-base/nowhere.md"]
    ok = citation_check(["linear:PROJ-1234"], {"linear:PROJ-1234": "r.md"}, {"r.md": "May 19"}, [["May 19"]])
    assert ok["wrong"] is False and ok["supports_fact"] is True

    verdict = parse_judge_verdict(
        'Here: {"facts": [{"id": "f1", "present": true, "contradicted": false}, {"id": "zz", "present": true}],'
        ' "stale_values": [], "abstained": false}',
        ["f1"],
    )
    assert verdict is not None and [f["id"] for f in verdict["facts"]] == ["f1"]
    assert parse_judge_verdict("no json here", ["f1"]) is None


def test_graph_use_counts_graph_verbs() -> None:
    use = graph_use(
        [
            'scripts/scoutctl kb neighbors "widgets" --depth 2',
            "scripts/scoutctl kb search widgets --ranked",
            "scripts/scoutctl kb read knowledge-base/a.md",
        ]
    )
    assert use["neighbors"] == 1 and use["ranked_search"] == 1 and use["graph_total"] == 1


def test_leakage_sampling_and_judge_agreement() -> None:
    path = "knowledge-base/projects/widgets/widgets.md"
    assert leakage_flags(f"What is in {path}?", gold_paths=[path], gold_titles=["Widgets"], gold_texts=[])
    assert not leakage_flags("Who owns the release?", gold_paths=[path], gold_titles=["Widgets"], gold_texts=[])
    assert leakage_flags(
        "Who owns widgets?", gold_paths=[path], gold_titles=["Widgets"], gold_texts=[], names_anchor=False
    )
    strata = {f"q{i}": ("note" if i % 2 else "source") for i in range(40)}
    pick = stratified_sample(strata, 10, seed=1)
    assert len(pick) == 10 and pick == stratified_sample(strata, 10, seed=1)
    assert {strata[i] for i in pick} == {"note", "source"}
    agree = judge_agreement({"a": True, "b": False, "c": True}, {"a": True, "b": False, "c": False})
    assert agree["n"] == 3 and agree["agreement"] == pytest.approx(2 / 3, abs=1e-4) and agree["passed"] is False


def _rows(n_pass: int, n: int = 40, tokens: int = 100) -> dict[str, dict[str, object]]:
    return {
        f"q{i}": {"id": f"q{i}", "project": f"p{i % 8}", "scored": True, "passed": i < n_pass, "total_tokens": tokens}
        for i in range(n)
    }


def test_paired_compare_and_rules() -> None:
    import dataclasses

    s_rows, ns_rows = _rows(20, tokens=200), _rows(30, tokens=100)
    cmp = paired_compare(s_rows, ns_rows)
    assert cmp["n"] == 40 and cmp["diff_pts"] == pytest.approx(25.0)
    assert cmp["token_ratio"] == pytest.approx(0.5)
    assert cmp["ci_low_pts"] > 0
    flat = paired_compare(s_rows, _rows(20, tokens=200))
    rules = evaluate_rules(
        {"NS_vs_S": {"opus": cmp, "sonnet": flat}},
        {},
        dataclasses.asdict(VaultEvalConfig().thresholds),
        small_model="sonnet",
        strong_model="opus",
    )
    by_rule = {r["then"]: r["met"] for r in rules}
    assert by_rule["The headline holds"] is True
    assert by_rule["The notes cost accuracy; stop launch copy"] is False
    assert all(r["met"] is None for r in rules if r["rule"].startswith("G "))


def test_plan_sessions_ceiling_and_cap() -> None:
    from tests.eval.harness.vault_eval.arms import VAULT_ARMS

    cfg = VaultEvalConfig()
    plan = plan_sessions(
        250, list(VAULT_ARMS.values()), ["opus", "sonnet"], repeat_items=60, extra_passes=2, config=cfg
    )
    assert plan["answer_sessions"] == (250 + 120) * 5 * 2
    assert plan["judge_sessions"] == plan["answer_sessions"]
    assert plan["over_cap"] is True  # the plan's $1,040 cap assumes typical spend, not every session at its cap
    small = plan_sessions(4, [ARM_N, ARM_NS], ["sonnet"], judge_mode="heuristic", config=cfg)
    assert small == {
        "answer_sessions": 8,
        "judge_sessions": 0,
        "ceiling_usd": 2.8,
        "spend_cap_usd": cfg.spend_cap_usd,
        "over_cap": False,
    }


# ----- end-to-end dry run with a fake claude ---------------------------------------

FAKE_VAULT_EVAL_CLAUDE = """#!/usr/bin/env python3
import json, os, re, sys

prompt = sys.stdin.read()
mcp_cfg = json.loads(open(os.environ["SCOUT_EVAL_MCP_CONFIG"], encoding="utf-8").read())
assert mcp_cfg == {"mcpServers": {}}, mcp_cfg
print(json.dumps({"type": "system", "subtype": "init", "model": "claude-sonnet-5",
                  "apiKeySource": "none", "mcp_servers": []}), flush=True)

keyword = "Passages (" in prompt
has_kb = os.path.isdir("knowledge-base")
has_raw = os.path.isdir("raw-sources")
if keyword:
    text = prompt
else:
    tid = "t1"
    target = "knowledge-base/projects/widgets/widgets.md" if has_kb else "raw-sources/INDEX.jsonl"
    body = open(target, encoding="utf-8").read() if os.path.isfile(target) else "missing"
    print(json.dumps({"type": "assistant", "message": {"id": "m1", "content": [
        {"type": "tool_use", "id": tid, "name": "Read", "input": {"file_path": target}}]}}), flush=True)
    print(json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": body}]}}), flush=True)
    text = ""
    for root in ("knowledge-base", "raw-sources"):
        for dirpath, _, files in os.walk(root):
            for f in files:
                text += open(os.path.join(dirpath, f), encoding="utf-8").read() + "\\n"

qid = re.search(r"Question \\(([^)]+)\\)", prompt).group(1)
if qid == "vq-own":
    if has_kb or keyword:
        ans = "Answer: Priya Shah owns widgets.\\nCitations: knowledge-base/projects/widgets/widgets.md"
    else:
        ans = "Answer: Priya owns widgets.\\nCitations: slack:C0123456789/p1700000000000000"
elif qid == "vq-release":
    if "May 19" in text and (has_raw or keyword):
        ans = "Answer: The widgets release ships May 19.\\nCitations: linear:PROJ-1234"
    else:
        ans = "Answer: The widgets release ships May 12.\\nCitations: knowledge-base/projects/widgets/widgets.md"
elif qid == "vq-mh":
    if has_kb:
        ans = "Answer: Alex Chen.\\nCitations: knowledge-base/people/priya-shah.md"
    else:
        ans = "Answer: I cannot confirm that from what I can read.\\nCitations: none"
else:
    assert not os.path.isfile("knowledge-base/scout-mistake-audit.md")
    ans = "Answer: I cannot confirm that from what I can read.\\nCitations: none"

print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 2,
                  "duration_ms": 200, "total_cost_usd": 0.01, "result": ans,
                  "usage": {"input_tokens": 100, "output_tokens": 30, "cache_read_input_tokens": 0}}), flush=True)
"""


def _fixture_vault(root: Path) -> str:
    kb = root / "knowledge-base"
    (kb / "projects/widgets").mkdir(parents=True)
    (kb / "people").mkdir(parents=True)
    (root / "scout-config.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    (root / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    (kb / "projects/widgets/widgets.md").write_text(
        "---\nname: widgets\ntype: project\nstatus: Active\nrelationships:\n"
        '  - type: owned_by\n    target: "[[Priya Shah]]"\n---\n# Widgets\n'
        f"Owner: Priya Shah ({SLACK_URL}). Release planned for May 12 (PROJ-1234).\n",
        encoding="utf-8",
    )
    (kb / "people/priya-shah.md").write_text(
        "---\nname: Priya Shah\ntype: person\nrelationships:\n"
        '  - type: manages\n    target: "[[Alex Chen]]"\n---\n# Priya\nManages Alex Chen.\n',
        encoding="utf-8",
    )
    (kb / "people/alex-chen.md").write_text("---\nname: Alex Chen\ntype: person\n---\n# Alex\n", encoding="utf-8")
    (kb / "scout-mistake-audit.md").write_text("## Pattern 1: Unconfirmed gateway rumor\n", encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["config", "user.email", "eval@example.com"],
        ["config", "user.name", "Eval"],
        ["add", "."],
        ["commit", "-q", "-m", "fixture"],
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True)
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_vault_eval_cli_dry_run_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from tests.eval.harness.build import PLUGIN_ROOT

    vault = tmp_path / "vault-repo"
    sha = _fixture_vault(vault)
    private = tmp_path / "private-eval"
    export = _write_export(private / "export")
    assert eval_main(["vault-eval-corpus", "--export", str(export), "--out", str(private / "raw")]) == 0
    capsys.readouterr()

    items = [
        _item(id="vq-own", as_of_sha=sha),
        _item(
            id="vq-release",
            question="When does the widgets release ship?",
            qtype="latest_state",
            origin="source",
            as_of_sha=sha,
            gold_facts=(GoldFact("f1", "May 19", (), True),),
            gold_answer="May 19",
            superseded=("May 12",),
            gold_paths=(),
            source_refs=("linear:PROJ-1234",),
            probe="omission",
        ),  # fmt: skip
        _item(
            id="vq-mh",
            question="Who does the owner of widgets manage?",
            qtype="multi_hop",
            as_of_sha=sha,
            gold_facts=(GoldFact("f1", "Alex Chen", ("Alex",), True),),
            gold_answer="Alex Chen",
            gold_paths=("knowledge-base/projects/widgets/widgets.md", "knowledge-base/people/priya-shah.md"),
            hops=2,
        ),  # fmt: skip
        _item(
            id="vq-abs",
            question="Is the gateway rumor verified?",
            qtype="abstention",
            origin="unanswerable",
            as_of_sha=sha,
            gold_facts=(),
            gold_answer="",
            gold_paths=(),
        ),  # fmt: skip
    ]
    items_file = private / "items.jsonl"
    write_items(items_file, items)

    rc = eval_main(["vault-eval-check", "--items", str(items_file), "--vault", str(vault), "--sheet",
                    str(private / "audit.jsonl")])  # fmt: skip
    checked = json.loads(capsys.readouterr().out)
    assert rc in (0, 1) and checked["sheet"]["rows"] >= 1

    fake = tmp_path / "fake-claude"
    fake.write_text(FAKE_VAULT_EVAL_CLAUDE, encoding="utf-8")
    fake.chmod(0o755)
    common = [
        *("--items", str(items_file), "--vault", str(vault), "--raw", str(private / "raw")),
        *("--arms", "N,S,NS,K", "--models", "sonnet", "--judge", "heuristic"),
        *("--yes", "--claude", str(fake), "--cli-version", "9.9.9"),
    ]

    assert eval_main(["vault-eval-run", *common]) == 2  # a full run needs the manifest
    assert "needs --manifest" in capsys.readouterr().err
    assert eval_main(["vault-eval-run", *common, "--dry-run", "--results", str(PLUGIN_ROOT / ".leak")]) == 2
    capsys.readouterr()

    report_copy = private / "report.json"
    rc = eval_main(["vault-eval-run", *common, "--dry-run", "--results", str(private / "runs"),
                    "--report", str(report_copy)])  # fmt: skip
    out = capsys.readouterr().out
    assert rc == 0, out
    report = json.loads(report_copy.read_text(encoding="utf-8"))
    assert (report_copy.stat().st_mode & 0o777) == 0o600
    stats = {arm: s["sonnet"] for arm, s in report["arm_stats"].items()}
    assert stats["NS"]["accuracy"] == 1.0
    assert stats["N"]["accuracy"] == pytest.approx(2 / 3, abs=1e-4)  # the release date goes stale on notes alone
    assert stats["S"]["accuracy"] == pytest.approx(2 / 3, abs=1e-4)  # sources alone miss the two-hop question
    assert all(s["abstention_rate_unanswerable"] == 1.0 for s in stats.values())
    assert report["dry_run"] is True and report["rules_count"] is False
    assert "Dry run" in out
    assert report["settings"]["sources_definition"] == "raw"
    assert "NS_vs_S" in report["comparisons"]
    run_dir = Path(report["run_dir"])
    rows = [json.loads(line) for line in (run_dir / "rows.jsonl").read_text().splitlines()]
    assert len(rows) == 16
    release_ns = next(r for r in rows if r["id"] == "vq-release" and r["arm"] == "NS")
    assert release_ns["citation"]["resolved"] == {"linear:PROJ-1234": "raw-sources/linear/PROJ-1234.md"}
    assert not list((run_dir / "_worktrees").glob("*"))
