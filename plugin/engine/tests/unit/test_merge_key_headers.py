"""A YAML merge key (``<<:``) in a note's header counts as unparseable, so the note is private and unshared.

YAML versions resolve merge keys differently, and a label must not depend on the version. The corpus
(``test_privacy_corpus.py``) pins the label of each shape; here are the reader itself, the readers that
must agree with the label, and ``scout-config.yaml``, whose ``privacy:`` settings may not use one either.
"""

from __future__ import annotations

import io
import random
import re
import string
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from scout import health
from scout import repo_sync as rs
from scout.agent_runtimes import consent
from scout.kb import outbound, privacy
from scout.kb.edit import OpFailed, _parse_block
from scout.kb.lint import run_hook
from scout.kb.lint_privacy import _config_data, _Unparseable
from scout.kb.ontology import KnowledgeGraph, clear_frontmatter_cache
from scout.kb.privacy import (
    classify,
    config_text_problem,
    load_frontmatter_yaml,
    load_policy,
    note_facts,
    policy_from_config_text,
    privacy_config_problem,
)
from scout.kb.share import ShareRefused, load_overlay
from scout.kb.shared_reads import source_values
from scout.kb.structure import split_page
from scout.kb.unaccepted import _declared_names
from scout.scripts import privacy_migrate
from scout.scripts.bootstrap_auto import doctor_dict
from scout.scripts.bootstrap_doctor import _check_privacy_config, run_doctor
from scout.yaml_safe import MergeKeyError, load_yaml, yaml_problem

from .privacy_vault_helpers import build_privacy_vault, git

NOTE = "knowledge-base/topics/misc/merged.md"
FORCED = ("private", "forced", ("frontmatter-unparseable",))
RUN = {"SCOUT_MODE": "morning-briefing"}

MERGES = [
    pytest.param("a: &a {x: 1}\n<<: *a", id="top"),
    pytest.param("a: &a {x: 1}\nb: {c: {<<: *a}}", id="nested"),
    pytest.param("a: &a {x: 1}\nb: [1, {<<: *a}]", id="in-a-list"),
    pytest.param("a: &a {x: 1}\n!!merge <<: *a", id="tagged"),
    pytest.param("a: &a {x: 1}\n!!merge other: *a", id="tagged-other-text"),
    pytest.param("a: &a {x: 1}\n!<tag:yaml.org,2002:merge> k: *a", id="verbatim-tag"),
    pytest.param("<<: {visibility: private}\n<<: {type: topic}", id="twice"),
    pytest.param("a: &a {x: 1}\nb: &b {y: 1}\n<<: [*a, *b]", id="list-of-maps"),
    pytest.param("a: &a {<<: {x: 1}}\nb: *a", id="behind-an-alias"),
    pytest.param("<<: {}", id="empty"),
]
PLAIN = [
    pytest.param('"<<": 1', id="double-quoted"),
    pytest.param("'<<': {x: 1}", id="single-quoted"),
    pytest.param("!!str <<: 1", id="tagged-str"),
    pytest.param("a: &a {x: 1}\nb: *a\nc: [*a, *a]", id="anchors-without-a-merge"),
    pytest.param('a: "<<"\nb: text << more', id="in-a-value"),
]


def _note(body: str) -> str:
    return f"---\n{body}\n---\n# Note\n\nBody text.\n"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("SCOUT_READER", raising=False)
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    clear_frontmatter_cache()
    outbound.clear_cache()
    return build_privacy_vault(tmp_path)


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ----- the reader ----------------------------------------------------------------------


@pytest.mark.parametrize("body", MERGES)
def test_a_merge_key_is_refused_before_anything_is_built(body: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def built(*_: Any, **__: Any) -> None:
        raise AssertionError("constructed")

    monkeypatch.setattr(yaml.constructor.BaseConstructor, "construct_document", built)
    with pytest.raises(MergeKeyError):
        load_frontmatter_yaml(body)


@pytest.mark.parametrize("body", PLAIN)
def test_a_header_without_one_reads_as_before(body: str) -> None:
    assert repr(load_frontmatter_yaml(body)) == repr(yaml.safe_load(body))


def test_config_files_may_still_use_one() -> None:
    assert load_yaml("a: &a {x: 1}\nb: {<<: *a, y: 2}\n")["b"] == {"x": 1, "y": 2}


def _value(rng: random.Random, depth: int, anchors: list[str]) -> str:
    kind = rng.randrange(9 if depth else 6)
    if kind == 0 and anchors:
        return "*" + rng.choice(anchors)
    if kind <= 5:
        return rng.choice(
            ["1", "0x1f", "true", "no", "null", "~", "2026-01-31", "2026-13-45", "1.5", '"<<"', "'a: b'", "word", "[x"]
        )
    parts = [_value(rng, depth - 1, anchors) for _ in range(rng.randrange(4))]
    if kind == 6:
        return "[" + ", ".join(parts) + "]"
    body = "{" + ", ".join(f"{rng.choice(string.ascii_lowercase)}: {p}" for p in parts) + "}"
    if kind == 7:
        return body
    anchors.append(name := f"n{len(anchors)}")
    return f"&{name} {body}"


def test_generated_headers_without_a_merge_key_read_as_safe_load_reads_them() -> None:
    """A seeded comparison with ``yaml.safe_load``: the same value, or both refuse."""

    def outcome(load: Any, text: str) -> str:
        try:
            return repr(load(text))
        except Exception:  # noqa: BLE001 - safe_load lets plain exceptions out; load_yaml wraps them
            return "refused"

    rng = random.Random(20261222)
    read = 0
    for i in range(2000):
        anchors: list[str] = []
        text = "".join(f"{rng.choice(string.ascii_lowercase)}{n}: {_value(rng, 3, anchors)}\n" for n in range(4))
        expected = outcome(yaml.safe_load, text)
        assert outcome(load_frontmatter_yaml, text) == expected, f"case {i}: {text!r}"
        read += expected != "refused"
    assert read > 400  # the comparison isn't all refusals


def _nested(levels: int) -> str:
    return "a0: &a0 {k: 1}\n" + "".join(f"a{i}: &a{i}\n  <<: [*a{i - 1}, *a{i - 1}]\n" for i in range(1, levels + 1))


_REQUIRED = tuple(int(n) for n in yaml.__version__.split(".")[:3] if n.isdigit()) >= (6, 0, 5)


@pytest.mark.parametrize(
    "load",
    [
        load_frontmatter_yaml,
        pytest.param(load_yaml, marks=pytest.mark.skipif(not _REQUIRED, reason="needs the PyYAML the engine requires")),
    ],
)
def test_nested_merge_lists_cost_what_their_length_does(load: Any) -> None:
    """CPU time, not wall-clock: 300 levels against 100."""

    def cost(levels: int) -> float:
        text = _nested(levels)
        best = float("inf")
        for _ in range(3):
            start = time.thread_time()
            try:
                load(text)
            except yaml.YAMLError:
                assert load is load_frontmatter_yaml
            best = min(best, time.thread_time() - start)
        return best

    assert cost(300) < 12 * max(cost(100), 0.005)


# ----- every reader of a header agrees with the label ------------------------------------


@pytest.mark.parametrize("body", MERGES)
def test_the_note_is_private_and_unshared_whatever_else_it_says(body: str) -> None:
    text = _note(f"name: Widget\nvisibility: normal\nfederation_scope: org\n{body}")
    label = classify("knowledge-base/topics/misc/plain.md", text, load_policy(None))
    assert (label.visibility, label.visibility_source, label.warnings) == FORCED
    assert label.federation_scope == "none" and label.ceiling == "none"


def test_the_other_header_readers_treat_it_as_unparseable() -> None:
    text = _note("name: Widget\ntitle: Widget\nsource: shared:priya@example.com:x.md\n<<: {type: topic}")
    assert note_facts(text).state == "unparseable"
    assert privacy_migrate._frontmatter(text) is None
    assert split_page(text)[0] == {}
    with pytest.raises(OpFailed, match="YAML merge key"):
        _parse_block(0, ["name: Widget", "<<: {type: topic}"])


def test_its_names_and_source_are_still_kept_from_other_notes() -> None:
    source = "shared:priya@example.com:x.md"
    text = _note(f"name: Widget Plan\ntitle: Widget\nsource: {source}\n<<: {{type: topic}}")
    assert _declared_names(text) == ["Widget Plan", "Widget"]
    assert outbound._frontmatter(text) == {"name": ["Widget Plan"], "title": ["Widget"]}
    assert source_values(text) == [source]


def test_the_graph_gives_the_reason_and_the_line(vault: Path) -> None:
    _write(vault, NOTE, _note("name: Widget\ntype: topic\n<<: {status: CANARY-7Q2X}"))
    kb_root = vault / "knowledge-base"
    schema = str(kb_root / "ontology" / "schema.yaml")
    graph = KnowledgeGraph(schema_path=schema, kb_root=str(kb_root), vault=vault).load()
    (error,) = [e for e in graph.parse_errors if e["path"] == NOTE]
    assert (error["_label"]["visibility"], error["_label"]["visibility_source"]) == ("private", "forced")
    assert "YAML merge key (<<)" in error["error"] and "line 4" in error["error"] and "CANARY" not in error["error"]


@pytest.mark.parametrize(("body", "why"), [("<<: {type: topic}", True), ("name: [unclosed", False)])
def test_lint_tells_the_owner_why_the_note_is_private(vault: Path, body: str, why: bool) -> None:
    _write(vault, NOTE, _note(body))
    git(vault, "add", "--", NOTE)
    out = io.StringIO()
    assert run_hook(vault, env={}, out=out) == 0
    assert "[frontmatter-unparseable]" in out.getvalue()
    assert ("uses a YAML merge key" in out.getvalue()) is why


# ----- scout-config.yaml → privacy: ------------------------------------------------------

TWICE = "privacy:\n  <<: {local_only_add: [notes/a/**]}\n  <<: {shared_files_add: [notes/b/**]}\n"
CONFIGS = [  # text, and where the message says the merge key is
    pytest.param(TWICE, "line 2: the YAML merge key (<<) in the privacy: block", id="twice-in-the-block"),
    pytest.param(
        "x: &x {never: [a/**]}\nprivacy: {delegates: {duet: {<<: *x}}}\n",
        "line 2: the YAML merge key (<<) under privacy.delegates",
        id="in-a-delegate",
    ),
    pytest.param(
        "x: &x {<<: {local_only_add: [a/**]}}\nprivacy: *x\n",
        "line 1: the YAML merge key (<<) in the privacy: block",
        id="behind-an-alias",
    ),
    pytest.param(
        "<<: {privacy: {local_only_add: [a/**]}}\nuser: {name: Alex}\n",
        "line 1: the YAML merge key (<<) at the top level",
        id="supplying-the-block",
    ),
]


@pytest.mark.parametrize(("text", "where"), CONFIGS)
def test_a_merge_key_in_the_privacy_settings_is_refused(tmp_path: Path, text: str, where: str) -> None:
    """Everything that refuses says which line to rewrite, and how."""
    assert "privacy-overlay-unreadable" in policy_from_config_text(text).warnings
    assert isinstance(_config_data(text), _Unparseable)
    (tmp_path / "scout-config.yaml").write_text(text, encoding="utf-8")
    said = re.escape(where) + ".*written out in full"
    with pytest.raises(rs.RepoSyncError) as gate:
        rs.overlay_gate(load_policy(tmp_path), tmp_path)
    assert re.search(said, gate.value.message)
    with pytest.raises(ShareRefused, match=said):
        load_overlay(tmp_path)
    with pytest.raises(ValueError, match=said):
        privacy_migrate.add_local_only(tmp_path, ["notes/c/**"])
    with pytest.raises(ValueError, match=said):
        consent.overlay_providers(tmp_path)
    (finding,) = health.config_findings(tmp_path)
    assert finding.id == "config.unreadable" and finding.severity == "red" and re.search(said, finding.summary)
    (warning,) = _check_privacy_config(vault=tmp_path)
    assert re.search(said, warning) and "scheduled runs' commits" in warning


def test_the_message_names_a_setting_but_never_the_files_own_words(tmp_path: Path) -> None:
    text = "privacy:\n  ? Canary Deal\n  : {<<: {a: CANARY}}\n"
    problem = config_text_problem(text)
    assert problem is not None and "in the privacy: block" in problem and "canary" not in problem.casefold()


@pytest.mark.parametrize("text", [None, "", "user: {name: Alex}\n", "privacy: {local_only_add: [a/**]}\n"])
def test_a_config_without_one_is_reported_nowhere(tmp_path: Path, text: str | None) -> None:
    if text is not None:
        (tmp_path / "scout-config.yaml").write_text(text, encoding="utf-8")
    assert privacy_config_problem(tmp_path) is None
    assert health.config_findings(tmp_path) == [] and _check_privacy_config(vault=tmp_path) == []
    rs.overlay_gate(load_policy(tmp_path), tmp_path)


def test_the_doctor_shows_it_as_a_warning_nobody_can_hide(vault: Path, tmp_path: Path) -> None:
    _write(vault, "scout-config.yaml", TWICE)
    report = run_doctor(vault=vault, check_jobs=False, home=tmp_path / "home")
    (line,) = [w for w in report.warnings if "YAML merge key" in w]
    (row,) = [t for t in doctor_dict(report)["warning_triage"] if t["summary"] == line]
    assert row["risk"] == "high" and row["reviewable"] is False


def test_a_config_that_does_not_load_is_reported_once(tmp_path: Path) -> None:
    (tmp_path / "scout-config.yaml").write_text("a: [x\n", encoding="utf-8")
    assert len(health.config_findings(tmp_path)) == 1 and _check_privacy_config(vault=tmp_path) == []


def test_what_narrows_in_such_a_block_still_applies() -> None:
    text = "<<: {privacy: {local_only_add: [notes/a/**]}}\n"
    assert classify("notes/a/x.md", None, policy_from_config_text(text)).local_only


def test_a_merge_key_elsewhere_in_the_config_is_fine() -> None:
    text = "base: &b {x: 1}\nschedule: {<<: *b}\nprivacy: {local_only_add: [notes/a/**], '<<': 1}\n"
    assert "privacy-overlay-unreadable" not in policy_from_config_text(text).warnings


def test_a_run_commit_with_such_a_config_is_refused_and_says_why(vault: Path) -> None:
    _write(vault, "scout-config.yaml", TWICE)
    git(vault, "add", "--", "scout-config.yaml")
    out = io.StringIO()
    assert run_hook(vault, env=RUN, out=out) == 1
    assert "[privacy-check-failed]" in out.getvalue()
    assert "line 2: the YAML merge key (<<) in the privacy: block" in out.getvalue()
    owner = io.StringIO()
    assert run_hook(vault, env={}, out=owner) == 0
    assert "[privacy-overlay-unreadable]" in owner.getvalue() and "YAML merge key" in owner.getvalue()


def test_the_config_at_a_commit_is_judged_the_same(vault: Path) -> None:
    _write(vault, "scout-config.yaml", TWICE)
    git(vault, "add", "--", "scout-config.yaml")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "config")
    blobs = rs.BlobReader(vault)
    try:
        assert rs.policy_at(vault, "HEAD", blobs).warnings == ("privacy-overlay-unreadable",)
    finally:
        blobs.close()


def test_the_message_names_the_line_not_the_text() -> None:
    with pytest.raises(MergeKeyError) as e:
        privacy.load_config_yaml("user: 1\n<<: {CANARY: 1}\n")
    problem = yaml_problem(e.value, "user: 1\n<<: {CANARY: 1}\n")
    assert "line 2" in problem and "CANARY" not in problem
