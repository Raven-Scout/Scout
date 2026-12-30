"""Unit tests for engine/scout/scripts/phase_backport.py.

Covers the reverse-mapping logic that pushes vault brain-file edits back into
phase fragments: conservative re-templatizing, diff hunking, section location,
and the round-trip safety gate.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.scripts.phase_assembly import backport_marker
from scout.scripts.phase_backport import (
    HunkResult,
    RenderedSection,
    already_written,
    apply_section_edits,
    apply_to_phase_text,
    build_rendered_sections,
    bundle_files,
    diff_hunks,
    insert_after_anchor,
    mark_backported,
    plan_backport,
    retemplatize,
)

VARS = {
    "USER_NAME": "Alex",
    "INSTANCE_NAME": "Scout",
    "USER_EMAIL": "alex@example.com",
    "GITHUB_USERNAME": "alexdev",
    "SCOUT_DIR": "/home/alex/vault",
    "TIMEZONE": "America/New_York",
}


# ---------- retemplatize ----------


def test_retemplatize_reverses_safe_vars():
    lines = ["Email alex@example.com and repo alexdev live here."]
    out, risky = retemplatize(lines, VARS)
    assert out == ["Email {{USER_EMAIL}} and repo {{GITHUB_USERNAME}} live here."]
    assert risky == []


def test_retemplatize_flags_risky_vars_but_leaves_them_literal():
    # "Alex" / "Scout" are short, common tokens — must NOT be auto-rewritten
    # (would corrupt prose), but must be reported so a human genericizes them.
    lines = ["Alex asked Scout to do the thing."]
    out, risky = retemplatize(lines, VARS)
    assert out == ["Alex asked Scout to do the thing."]  # unchanged
    assert set(risky) == {"USER_NAME", "INSTANCE_NAME"}


def test_retemplatize_reverses_the_owner_handle():
    """A rendered `--author <handle>` line never reaches the shipped phases: the name check misses the fold."""
    vars_ = {**VARS, "USER_NAME": "Alex Example", "USER_HANDLE": "Alex-Example"}
    lines = ["scripts/scoutctl lab comment <slug> --text 'Q: x' --author Alex-Example"]
    out, risky = retemplatize(lines, vars_)
    assert out == ["scripts/scoutctl lab comment <slug> --text 'Q: x' --author {{USER_HANDLE}}"]
    assert risky == []


def test_retemplatize_leaves_the_word_user_alone_when_the_handle_is_the_fallback():
    vars_ = {**VARS, "USER_NAME": "", "USER_HANDLE": "user"}
    lines = ["Ask the user before you send anything; the user decides."]
    out, risky = retemplatize(lines, vars_)
    assert out == lines
    assert risky == []


def test_retemplatize_reports_a_handle_equal_to_the_name_instead_of_rewriting_prose():
    """A one-word name is its own handle: rewriting it would corrupt prose, so it stays risky, as USER_NAME is."""
    vars_ = {**VARS, "USER_NAME": "Alex", "USER_HANDLE": "Alex"}
    lines = ["Alex asked for this: --author Alex"]
    out, risky = retemplatize(lines, vars_)
    assert out == lines
    assert "USER_NAME" in risky and "USER_HANDLE" in risky


def test_retemplatize_clean_line_has_no_risky_hits():
    lines = ["A generic rule with no instance-specific tokens."]
    out, risky = retemplatize(lines, VARS)
    assert out == lines
    assert risky == []


# ---------- diff_hunks ----------


def test_diff_hunks_finds_added_block_with_anchor():
    snapshot = "## Heading\n\nfirst line\nsecond line\n"
    live = "## Heading\n\nfirst line\nINSERTED LINE\nsecond line\n"
    hunks = diff_hunks(snapshot, live)
    assert len(hunks) == 1
    assert hunks[0].added == ["INSERTED LINE"]
    assert hunks[0].anchor == "first line"


def test_diff_hunks_empty_when_identical():
    text = "## Heading\n\nbody\n"
    assert diff_hunks(text, text) == []


def test_diff_hunks_tags_replace_vs_insert():
    # A pure insertion is is_replace=False; a modified line is is_replace=True.
    insert_hunks = diff_hunks("a\nb\nc\n", "a\nb\nNEW\nc\n")
    assert len(insert_hunks) == 1 and insert_hunks[0].is_replace is False
    replace_hunks = diff_hunks("a\nb\nc\n", "a\nB-CHANGED\nc\n")
    assert len(replace_hunks) == 1 and replace_hunks[0].is_replace is True


# ---------- plan_backport (locate + retemplatize + round-trip) ----------


def _section(raw_body: str) -> RenderedSection:
    from scout.scripts.phase_assembly import render_template

    return RenderedSection(
        phase_file=Path("phases/modes/kb-deep-work.md"),
        section_name="Step 2-pre",
        raw_body=raw_body,
        rendered_body=render_template(raw_body, VARS),
    )


def test_plan_backport_applies_clean_hunk():
    raw = "### Step 2-pre\n\nScan markers under {{SCOUT_DIR}}.\nThen score files."
    sec = _section(raw)
    snapshot = sec.rendered_body
    # insert a generic rule line after the anchor "Scan markers..." (rendered)
    live = sec.rendered_body.replace(
        "Scan markers under /home/alex/vault.",
        "Scan markers under /home/alex/vault.\nNew generic guard rule.",
    )
    results = plan_backport(snapshot, live, [sec], VARS)
    assert len(results) == 1
    r = results[0]
    assert r.status == "applied"
    assert r.section_name == "Step 2-pre"
    assert r.retemplatized == ["New generic guard rule."]


def test_plan_backport_needs_review_when_risky_value_present():
    # An added line carrying "Alex" can't be safely auto-written into a public
    # template (would leak instance data) -> needs-review, never applied.
    raw = "### Step 2-pre\n\nScan markers under {{SCOUT_DIR}}.\nThen score files."
    sec = _section(raw)
    snapshot = sec.rendered_body
    live = sec.rendered_body.replace(
        "Scan markers under /home/alex/vault.",
        "Scan markers under /home/alex/vault.\nRule that mentions Alex by name.",
    )
    results = plan_backport(snapshot, live, [sec], VARS)
    assert results[0].status == "needs-review"
    assert "USER_NAME" in results[0].risky_hits


def test_plan_backport_writes_a_rendered_handle_back_as_its_var():
    """The vault's `--author Alex-Example` line lands in the shipped phase as `--author {{USER_HANDLE}}`."""
    vars_ = {**VARS, "USER_NAME": "Alex Example", "USER_HANDLE": "Alex-Example"}
    raw = "### Step 2-pre\n\nScan markers under {{SCOUT_DIR}}.\nThen score files."
    sec = _section(raw)
    live = sec.rendered_body.replace(
        "Scan markers under /home/alex/vault.",
        "Scan markers under /home/alex/vault.\nComment with `--author Alex-Example`.",
    )
    (result,) = plan_backport(sec.rendered_body, live, [sec], vars_)
    assert result.retemplatized == ["Comment with `--author {{USER_HANDLE}}`."]
    assert "Alex-Example" not in "\n".join(result.retemplatized)


def test_plan_backport_needs_review_for_modified_line_not_pure_insert():
    # A 'replace' hunk (a modified vault line) must NOT be auto-applied: the
    # inserter only adds after the anchor, so applying it would leave the OLD
    # line in the fragment alongside the new one (corruption). It is downgraded
    # to needs-review even though it's clean (no risky vars) and well-anchored.
    raw = "### Step 2-pre\n\nScan markers under {{SCOUT_DIR}}.\nThen score files."
    sec = _section(raw)
    snapshot = sec.rendered_body
    live = sec.rendered_body.replace("Then score files.", "Then score every file generically.")
    results = plan_backport(snapshot, live, [sec], VARS)
    assert len(results) == 1
    r = results[0]
    assert r.status == "needs-review"
    assert "replace" in r.reason
    assert r.retemplatized is None  # never prepared a write for a replace hunk


def test_plan_backport_unmapped_when_anchor_in_no_section():
    raw = "### Step 2-pre\n\nbody line one\nbody line two"
    sec = _section(raw)
    snapshot = sec.rendered_body + "\n\n## Vault-only hard rule\n\norphan line\n"
    live = snapshot.replace("orphan line", "orphan line\nadded under vault-only content")
    results = plan_backport(snapshot, live, [sec], VARS)
    assert results[0].status == "unmapped"


def test_plan_backport_needs_review_when_anchor_ambiguous():
    raw1 = "### A\n\nshared anchor line\nunique a"
    raw2 = "### B\n\nshared anchor line\nunique b"
    s1, s2 = _section(raw1), _section(raw2)
    snapshot = s1.rendered_body + "\n\n" + s2.rendered_body
    # Insert after the line shared by both sections, forcing an ambiguous anchor:
    live2 = snapshot.replace(
        "shared anchor line\nunique a",
        "shared anchor line\nAMBIG ADD\nunique a",
        1,
    )
    results = plan_backport(snapshot, live2, [s1, s2], VARS)
    assert results[0].status == "needs-review"
    assert "ambiguous" in results[0].reason.lower()


# ---------- build_rendered_sections (assembly selection + provenance) ----------


def _write_phase(root: Path, rel: str, frontmatter: str, body: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{frontmatter}\n---\n{body}\n", encoding="utf-8")
    return path


def test_build_rendered_sections_selects_renders_and_keeps_provenance(tmp_path):
    phases = tmp_path / "phases"
    _write_phase(
        phases,
        "core/a.md",
        "phase: core\nname: A\nslot: s\nmode: [briefing, consolidation]\nrequires: null",
        "Body for {{USER_NAME}}.",
    )
    _write_phase(
        phases,
        "connectors/slack.md",
        "phase: connector\nname: Slack\nslot: s\nmode: [briefing]\nrequires: slack",
        "Slack body.",
    )
    secs = build_rendered_sections(phases, "SKILL", VARS, {"slack"})
    by_name = {s.section_name: s for s in secs}
    assert set(by_name) == {"A", "Slack"}
    assert by_name["A"].rendered_body == "Body for Alex."
    assert by_name["A"].phase_file.name == "a.md"


def test_build_rendered_sections_excludes_disabled_connector(tmp_path):
    phases = tmp_path / "phases"
    _write_phase(phases, "core/a.md", "phase: core\nname: A\nslot: s\nmode: [briefing]\nrequires: null", "Core body.")
    _write_phase(
        phases,
        "connectors/slack.md",
        "phase: connector\nname: Slack\nslot: s\nmode: [briefing]\nrequires: slack",
        "Slack body.",
    )
    secs = build_rendered_sections(phases, "SKILL", VARS, set())  # slack NOT enabled
    assert {s.section_name for s in secs} == {"A"}


def test_build_rendered_sections_filters_by_mode(tmp_path):
    phases = tmp_path / "phases"
    # mode-less core section is cross-cutting (lands in every kind); a
    # briefing-only core section is excluded from DREAMING; a dreaming section
    # under modes/ only appears in DREAMING.
    _write_phase(phases, "core/shared.md", "phase: core\nname: Shared\nslot: s\nrequires: null", "x")
    _write_phase(phases, "core/brief.md", "phase: core\nname: Brief\nslot: s\nmode: [briefing]\nrequires: null", "b")
    _write_phase(phases, "modes/dream.md", "phase: mode\nname: Dream\nslot: s\nmode: [dreaming]\nrequires: null", "d")
    skill = build_rendered_sections(phases, "SKILL", VARS, set())
    assert {s.section_name for s in skill} == {"Shared", "Brief"}
    dreaming = build_rendered_sections(phases, "DREAMING", VARS, set())
    assert {s.section_name for s in dreaming} == {"Shared", "Dream"}


# ---------- apply_section_edits (multiple inserts in one section) ----------


def test_apply_section_edits_applies_multiple_inserts():
    raw = "h1\nbody a\nh2\nbody b"
    edits = [("h1", ["after one"], 0), ("h2", ["after two"], 0)]
    out = apply_section_edits(raw, raw, edits)  # raw==rendered (no vars)
    assert out == "h1\nafter one\nbody a\nh2\nafter two\nbody b"


def test_apply_section_edits_puts_each_insert_offset_lines_below_its_anchor():
    raw = "h1\n\nbody a\nh2\nbody b"
    out = apply_section_edits(raw, raw, [("h1", ["one"], 1), ("h2", ["two"], 1)])
    assert out == "h1\n\none\nbody a\nh2\nbody b\ntwo"


# ---------- apply_to_phase_text (write-back) ----------


def test_apply_to_phase_text_replaces_body_preserving_frontmatter():
    file_text = "---\nphase: core\nname: A\n---\nline one\nline two\n"
    new = apply_to_phase_text(file_text, "line one\nline two", "line one\nNEW\nline two")
    assert new == "---\nphase: core\nname: A\n---\nline one\nNEW\nline two\n"


def test_apply_to_phase_text_raises_when_body_absent():
    with pytest.raises(ValueError):
        apply_to_phase_text("---\nx\n---\nbody\n", "not present", "new")


# ---------- end-to-end round-trip ----------


def test_end_to_end_backport_roundtrip(tmp_path):
    phases = tmp_path / "phases"
    pf = _write_phase(
        phases,
        "core/kb.md",
        "phase: core\nname: KB\nslot: s\nmode: [briefing]\nrequires: null",
        "### Step\n\nScan under {{SCOUT_DIR}}.\nScore files.",
    )
    secs = build_rendered_sections(phases, "SKILL", VARS, set())
    assembled = "\n\n".join(s.rendered_body for s in secs)
    snapshot = assembled
    live = assembled.replace(
        "Scan under /home/alex/vault.",
        "Scan under /home/alex/vault.\nNew guard rule.",
    )

    results = plan_backport(snapshot, live, secs, VARS)
    applied = [r for r in results if r.status == "applied"]
    assert len(applied) == 1

    # write the edit back into the phase file
    sec = next(s for s in secs if s.section_name == applied[0].section_name)
    edited_body = insert_after_anchor(
        sec.raw_body, sec.rendered_body, "Scan under /home/alex/vault.", applied[0].retemplatized
    )
    pf.write_text(apply_to_phase_text(pf.read_text(encoding="utf-8"), sec.raw_body, edited_body), encoding="utf-8")

    # re-assembling now reproduces the hand-edited vault file
    reassembled = "\n\n".join(s.rendered_body for s in build_rendered_sections(phases, "SKILL", VARS, set()))
    assert reassembled == live


# ---------- the `<!-- backported {date} -->` provenance marker (#170) ----------

KB_FM = "phase: core\nname: KB\nslot: s\nmode: [briefing]\nrequires: null"
KB_BODY = "### Step\n\nScan under {{SCOUT_DIR}}.\nScore files."
SCAN = "Scan under /home/alex/vault."


def _assembled(phases: Path) -> str:
    return "\n\n".join(s.rendered_body for s in build_rendered_sections(phases, "SKILL", VARS, set()))


def _backport(phases: Path, snapshot: str, live: str, date: str) -> list[HunkResult]:
    """What `--apply --date` does: plan, bundle with the marker, write."""
    secs = build_rendered_sections(phases, "SKILL", VARS, set())
    results = plan_backport(snapshot, live, secs, VARS)
    for pf, (_old, new) in bundle_files([r for r in results if r.status == "applied"], secs, date=date).items():
        pf.write_text(new, encoding="utf-8")
    return results


def test_backport_marker_line():
    assert backport_marker("2026-12-08") == "<!-- backported 2026-12-08 -->"


def test_mark_backported_puts_the_marker_on_the_line_above_the_body():
    text = f"---\n{KB_FM}\n---\n{KB_BODY}\n"
    marked = mark_backported(text, KB_BODY, "2026-12-08")
    assert marked == f"---\n{KB_FM}\n---\n<!-- backported 2026-12-08 -->\n{KB_BODY}\n"


def test_mark_backported_replaces_an_earlier_marker_instead_of_stacking():
    text = f"---\n{KB_FM}\n---\n<!-- backported 2026-06-01 -->\n\n{KB_BODY}\n"
    out = mark_backported(text, KB_BODY, "2026-12-08")
    assert out == f"---\n{KB_FM}\n---\n<!-- backported 2026-12-08 -->\n{KB_BODY}\n"
    assert mark_backported(out, KB_BODY, "2026-12-08") == out  # idempotent


def test_mark_backported_keeps_a_later_marker():
    """The marker says when the section last took a back-port: an older --date never moves it back."""
    text = f"---\n{KB_FM}\n---\n<!-- backported 2026-12-08 -->\n{KB_BODY}\n"
    assert mark_backported(text, KB_BODY, "2026-01-01") == text


def test_mark_backported_marks_only_its_own_section():
    text = f"---\n{KB_FM}\n---\n<!-- backported 2026-06-01 -->\nOther body.\n---\n{KB_FM}\n---\n{KB_BODY}\n"
    out = mark_backported(text, KB_BODY, "2026-12-08")
    assert out.count("<!-- backported 2026-06-01 -->") == 1  # the other section's marker stays
    assert f"---\n<!-- backported 2026-12-08 -->\n{KB_BODY}\n" in out


def test_mark_backported_raises_when_the_body_is_absent():
    with pytest.raises(ValueError):
        mark_backported("---\nx\n---\nbody\n", "not present", "2026-12-08")


def test_bundle_files_without_a_date_writes_no_marker(tmp_path):
    phases = tmp_path / "phases"
    _write_phase(phases, "core/kb.md", KB_FM, KB_BODY)
    snapshot = _assembled(phases)
    live = snapshot.replace(SCAN, f"{SCAN}\nNew guard rule.")
    secs = build_rendered_sections(phases, "SKILL", VARS, set())
    applied = [r for r in plan_backport(snapshot, live, secs, VARS) if r.status == "applied"]
    ((_pf, (_old, new)),) = bundle_files(applied, secs).items()
    assert "backported" not in new


def test_apply_marks_each_retemplatized_section_and_reassembles_to_the_vault(tmp_path):
    phases = tmp_path / "phases"
    pf = _write_phase(phases, "core/kb.md", KB_FM, KB_BODY)
    untouched = _write_phase(phases, "core/other.md", KB_FM.replace("KB", "Other"), "Other body.")
    snapshot = _assembled(phases)
    live = snapshot.replace(SCAN, f"{SCAN}\nNew guard rule.")

    _backport(phases, snapshot, live, "2026-12-01")

    assert pf.read_text(encoding="utf-8") == (
        f"---\n{KB_FM}\n---\n<!-- backported 2026-12-01 -->\n"
        "### Step\n\nScan under {{SCOUT_DIR}}.\nNew guard rule.\nScore files.\n"
    )
    assert "backported" not in untouched.read_text(encoding="utf-8")
    # The marker is provenance for the fragment's readers: assembly drops it, so the
    # re-assembled brain file is the vault's, byte for byte.
    assert _assembled(phases) == live


def test_re_running_apply_stacks_neither_lines_nor_markers(tmp_path):
    phases = tmp_path / "phases"
    pf = _write_phase(phases, "core/kb.md", KB_FM, KB_BODY)
    snapshot = _assembled(phases)
    live = snapshot.replace(SCAN, f"{SCAN}\nNew guard rule.")
    _backport(phases, snapshot, live, "2026-12-01")
    once = pf.read_text(encoding="utf-8")

    # Same vault, same snapshot (no /scout-update in between): the edit is already in phases/.
    results = _backport(phases, snapshot, live, "2026-12-08")
    assert [r.status for r in results] == ["already"]
    assert results[0].section_name == "KB"
    assert pf.read_text(encoding="utf-8") == once
    assert _assembled(phases) == live


def test_re_running_after_the_vault_grew_writes_only_the_new_lines(tmp_path):
    """Review of #950: the vault adds a line below one an earlier --apply wrote. The re-run sees
    one block [written, new] after the anchor and must write only the new line, once."""
    phases = tmp_path / "phases"
    pf = _write_phase(phases, "core/kb.md", KB_FM, KB_BODY)
    snapshot = _assembled(phases)
    live = snapshot.replace(SCAN, f"{SCAN}\nNew guard rule.")
    _backport(phases, snapshot, live, "2026-12-01")

    live2 = live.replace("New guard rule.", "New guard rule.\nAnd the trash.")
    results = _backport(phases, snapshot, live2, "2026-12-08")  # same snapshot: no /scout-update yet

    (r,) = results
    assert (r.status, r.added, r.anchor, r.offset, r.retemplatized) == (
        "applied",
        ["And the trash."],
        SCAN,
        1,
        ["And the trash."],
    )
    assert r.reason == "round-trip ✓ (1 line already in phases/)"
    text = pf.read_text(encoding="utf-8")
    assert text.count("New guard rule.") == 1 and text.count("And the trash.") == 1
    assert "<!-- backported 2026-12-08 -->\n" in text and text.count("<!-- backported") == 1
    assert _assembled(phases) == live2


def test_a_partial_re_run_whose_last_written_line_repeats_inserts_at_the_right_place():
    """Inserts go by position below the anchor, so a written line the section has twice is no
    longer ambiguous: the rest lands right below the written one."""
    raw = "### Step\nScan.\nSkip.\nScore.\nSkip."
    snapshot = "### Step\nScan.\nScore.\nSkip."
    live = "### Step\nScan.\nSkip.\nTrash.\nScore.\nSkip."
    sec = _section(raw)
    (r,) = plan_backport(snapshot, live, [sec], VARS)
    assert (r.status, r.added, r.offset) == ("applied", ["Trash."], 1)
    assert apply_section_edits(raw, sec.rendered_body, [("Scan.", ["Trash."], 1)]) == live


# Review round 2 of #950: an earlier --apply wrote X. and Y. below A.; the snapshot (no
# /scout-update yet) still has A. right above S. Every way the vault then moves away from
# [X., Y.] other than growing at the end goes to a person, never to a duplicate or a leftover.
WRITTEN = "### Step\nA.\nX.\nY.\nS."
OLD_SNAPSHOT = "### Step\nA.\nS."


@pytest.mark.parametrize(
    "live",
    [
        "### Step\nA.\nX.\nM.\nY.\nS.",  # a line added between two back-ported ones
        "### Step\nA.\nY.\nS.",  # a back-ported line deleted
        "### Step\nA.\nX2.\nY.\nS.",  # a back-ported line reworded
    ],
    ids=["middle", "deleted", "reworded"],
)
def test_a_re_run_against_a_moved_back_port_needs_review(live):
    (r,) = plan_backport(OLD_SNAPSHOT, live, [_section(WRITTEN)], VARS)
    assert r.status == "needs-review"
    assert "no longer matches the last assembly" in r.reason


def test_a_re_run_ignores_another_back_port_lower_in_the_section():
    """Review round 3 of #950: X. went in after A. and Y. after C.; each hunk is judged only down to
    the vault's next unchanged line, so neither trips over the other."""
    written = "### Step\nA.\nX.\nB.\nC.\nY.\nD."
    snapshot = "### Step\nA.\nB.\nC.\nD."
    sec = _section(written)
    assert [r.status for r in plan_backport(snapshot, written, [sec], VARS)] == ["already", "already"]

    grown = "### Step\nA.\nX.\nX2.\nB.\nC.\nY.\nD."
    first, second = plan_backport(snapshot, grown, [sec], VARS)
    assert (first.status, first.added, first.offset) == ("applied", ["X2."], 1)
    assert second.status == "already"
    assert apply_section_edits(written, sec.rendered_body, [("A.", ["X2."], 1)]) == grown


def test_a_new_paragraph_at_the_end_of_a_section_is_back_ported(tmp_path):
    """Review round 3 of #950: a blank line and a paragraph added just before the next section's
    heading land at the end of the section, and re-assemble to the vault's text."""
    phases = tmp_path / "phases"
    pf = _write_phase(phases, "core/kb.md", KB_FM, KB_BODY)
    _write_phase(phases, "core/next.md", KB_FM.replace("KB", "Next"), "## Next\n\nOther body.")
    snapshot = _assembled(phases)
    live = snapshot.replace("Score files.\n\n## Next", "Score files.\n\nNew para.\n\n## Next")

    (r,) = _backport(phases, snapshot, live, "2026-12-09")

    assert r.status == "applied"
    assert pf.read_text(encoding="utf-8").endswith("Score files.\n\nNew para.\n")
    assert _assembled(phases) == live


def test_re_running_a_section_end_paragraph_writes_nothing(tmp_path):
    """Review round 4 of #950: the paragraph's trailing blank line never lands in the fragment (the
    parser drops it), so re-runs must not count it as still to write and add a blank line each time."""
    phases = tmp_path / "phases"
    pf = _write_phase(phases, "core/kb.md", KB_FM, KB_BODY)
    _write_phase(phases, "core/next.md", KB_FM.replace("KB", "Next"), "## Next\n\nOther body.")
    snapshot = _assembled(phases)
    live = snapshot.replace("Score files.\n\n## Next", "Score files.\n\nNew para.\n\n## Next")
    _backport(phases, snapshot, live, "2026-12-09")
    written = pf.read_bytes()

    for _ in range(3):
        assert [r.status for r in _backport(phases, snapshot, live, "2026-12-10")] == ["already"]
        assert pf.read_bytes() == written


def test_a_missing_blank_inside_a_section_is_still_written():
    """Only at a section's end is a trailing blank line dropped: further up, a block's blank line
    that an earlier back-port left out is still written."""
    snapshot = "### Step\nA.\nY."
    live = "### Step\nA.\nX.\n\nY."
    raw = "### Step\nA.\nX.\nY."  # an earlier back-port wrote X. but not the blank after it
    sec = _section(raw)
    (r,) = plan_backport(snapshot, live, [sec], VARS)
    assert (r.status, r.added, r.offset) == ("applied", [""], 1)
    assert apply_section_edits(raw, sec.rendered_body, [("A.", [""], 1)]) == live


def test_a_section_end_insert_needs_one_blank_line_before_the_next_section():
    """Assembly puts exactly one blank line between sections: a vault with two there can't round-trip."""
    raw = "### Step\nA."
    snapshot = "### Step\nA.\n\n## Next"
    live = "### Step\nA.\n\nNew para.\n\n\n## Next"
    (r,) = plan_backport(snapshot, live, [_section(raw)], VARS)
    assert r.status == "needs-review"
    assert r.reason.startswith("round-trip mismatch")


def test_a_new_line_after_a_blank_goes_below_the_blank():
    """The anchor is the last non-blank line; the blank lines between it and the new text stay above it."""
    raw = "### Step\nA.\n\nS."
    live = "### Step\nA.\n\nNew.\nS."
    sec = _section(raw)
    (r,) = plan_backport(raw, live, [sec], VARS)
    assert (r.status, r.anchor, r.offset) == ("applied", "A.", 1)
    assert apply_section_edits(raw, sec.rendered_body, [("A.", ["New."], 1)]) == live


def test_the_round_trip_checks_the_lines_after_the_block():
    """A block that lands right below its anchor but leaves the wrong line after it is no round trip."""
    from scout.scripts.phase_backport import Hunk

    raw = "### Step\nA.\nS."
    sec = _section(raw)
    hunks = [Hunk(added=["New."], anchor="A.", at=2, next_line="T.")]  # the vault has T. after New., not S.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("scout.scripts.phase_backport.diff_hunks", lambda *_a: hunks)
        (r,) = plan_backport(raw, "unused", [sec], VARS)
    assert r.status == "needs-review"
    assert r.reason.startswith("round-trip mismatch")


def test_already_written_counts_the_block_lines_an_earlier_apply_wrote():
    rest = ["S.", "", "## Next"]
    assert already_written(["S."], [], ["X."], rest) == 0  # untouched since the last assembly
    assert already_written(["X.", "S."], [], ["X.", "Y."], rest) == 1  # grew at the end
    assert already_written(["X.", "S."], [], ["X."], rest) == 1  # all of it: already
    assert already_written(["", "X.", "S."], [""], ["X.", "Y."], rest) == 1  # below a blank lead
    assert already_written(["X.", "S.", "Q.", "Z."], [], ["X."], rest) == 1  # lower lines aren't compared


def test_already_written_refuses_a_fragment_that_moved_some_other_way():
    rest = ["S."]
    assert already_written(["X.", "Y.", "S."], [], ["X.", "M.", "Y."], rest) is None  # middle growth
    assert already_written(["X.", "Y.", "S."], [], ["Y."], rest) is None  # deleted
    assert already_written(["Q.", "S."], [], ["X."], rest) is None  # phases/ edited by hand
    assert already_written(["X.", "S."], [""], ["X."], rest) is None  # the blank lead is gone


def test_a_later_backport_replaces_the_marker_date(tmp_path):
    phases = tmp_path / "phases"
    pf = _write_phase(phases, "core/kb.md", KB_FM, KB_BODY)
    snapshot = _assembled(phases)
    live = snapshot.replace(SCAN, f"{SCAN}\nNew guard rule.")
    _backport(phases, snapshot, live, "2026-12-01")

    # After /scout-update the snapshot carries the first edit; the vault grows a second one.
    live2 = live.replace("Score files.", "Score files.\nThen a second rule.")
    _backport(phases, live, live2, "2026-12-08")

    text = pf.read_text(encoding="utf-8")
    assert text.count("<!-- backported") == 1
    assert "<!-- backported 2026-12-08 -->" in text
    assert _assembled(phases) == live2


def test_plan_backport_still_applies_a_line_duplicated_in_the_vault():
    """The re-run guard looks at what the snapshot already had after the anchor: a vault that
    repeats a line the fragment already has is a new edit, not one already back-ported."""
    raw = "### Step\nRepeat me.\nEnd."
    live = raw.replace("Repeat me.", "Repeat me.\nRepeat me.")
    results = plan_backport(raw, live, [_section(raw)], VARS)
    assert [r.status for r in results] == ["applied"]


def test_build_rendered_sections_leaves_out_a_section_only_agnes_runs(tmp_path):
    phases = tmp_path / "phases"
    _write_phase(phases, "core/a.md", "phase: core\nname: A\nslot: s\nruns_in: [laptop, agnes]", "Shared body.")
    _write_phase(phases, "core/b.md", "phase: core\nname: B\nslot: s\nruns_in: [agnes]", "Hosted body.")
    for kind in ("SKILL", "DREAMING", "RESEARCH", "RESPOND"):
        sections = build_rendered_sections(phases, kind, VARS, set())
        assert [s.section_name for s in sections] == ["A"]
