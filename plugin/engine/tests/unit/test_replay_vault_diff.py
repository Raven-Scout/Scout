from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scout.replay.vault_diff import (
    Claim,
    GitError,
    ItemChange,
    QueueEntry,
    claims_added,
    commits_between,
    count_sources,
    item_changes,
    queue_added,
    uncommitted,
)

ENV = {
    "GIT_AUTHOR_NAME": "Alex Example",
    "GIT_AUTHOR_EMAIL": "alex@example.com",
    "GIT_COMMITTER_NAME": "Alex Example",
    "GIT_COMMITTER_EMAIL": "alex@example.com",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
}


def _git(vault: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(vault), *args], env=ENV, check=True, capture_output=True, text=True).stdout


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(vault: Path, msg: str) -> str:
    _git(vault, "add", "-A")
    _git(vault, "commit", "-q", "-m", msg)
    return _git(vault, "rev-parse", "HEAD").strip()


def _vault(tmp_path: Path) -> tuple[Path, str]:
    vault = tmp_path / "vault"
    vault.mkdir()
    _git(vault, "init", "-q", "-b", "main")
    _write(vault, "knowledge-base/projects/widgets/knowledge/limits.md", "# Limits\n")
    return vault, _commit(vault, "fixture")


def test_claim_markers_and_cited_sources(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(
        vault,
        "knowledge-base/projects/widgets/knowledge/limits.md",
        "# Limits\n"
        "- The export streaming PR merged ([example-org/api#57](https://github.com/example-org/api/pull/57)).\n"
        "- 500 widgets per workspace, per the tracker (PROJ-1207). [contradicted]\n"
        "- [[people/priya|Priya]] owns the rollout notes. [single-source]\n",
    )
    _commit(vault, "run")
    note = "knowledge-base/projects/widgets/knowledge/limits"
    assert claims_added(vault, [(base, "HEAD")], trackers=frozenset({"PROJ"})) == [
        Claim("cited", "The export streaming PR merged.", note, 1),
        Claim("contradicted", "500 widgets per workspace, per the tracker.", note, 1),
        Claim("single-source", "Priya owns the rollout notes.", note, 0),
    ]
    # Without knowing PROJ is a tracker the run read, a bare PROJ-1207 is not a source.
    assert claims_added(vault, [(base, "HEAD")])[1].sources == 0


def test_personal_notes_and_moved_lines_are_not_claims(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    _write(vault, "knowledge-base/projects/widgets/old.md", "- Exports stream (example-org/api#57).\n")
    base = _commit(vault, "before")
    (vault / "knowledge-base/projects/widgets/old.md").unlink()
    _write(vault, "knowledge-base/projects/widgets/new.md", "- Exports stream (example-org/api#57).\n")
    _write(vault, "knowledge-base/personal/vet.md", "- The vet bill was paid (PROJ-9, example-org/api#3).\n")
    _commit(vault, "move and a personal note")
    assert claims_added(vault, [(base, "HEAD")]) == []


def test_note_with_non_ascii_name_is_read(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "knowledge-base/people/jiří novák.md", "- Jiří owns exports (example-org/api#57).\n")
    _commit(vault, "run")
    (claim,) = claims_added(vault, [(base, "HEAD")])
    assert claim.note == "knowledge-base/people/jiří novák" and claim.sources == 1


def test_a_note_in_a_space_is_read_and_its_sources_count(tmp_path: Path) -> None:
    """Layout v2: a space's notes sit one folder deeper, and each space has its own sources/."""
    vault, base = _vault(tmp_path)
    _write(vault, "knowledge-base/work/sources/2026-12/sync.md", "# Sync\n")
    _write(vault, "knowledge-base/work/projects/widgets/widgets.md", "- Exports stream ([[sources/2026-12/sync]]).\n")
    _write(vault, "knowledge-base/work/sources/2026-12/notes.md", "- Notes said 200,000 rows (PROJ-2).\n")
    _write(vault, "knowledge-base/work/vet.md", "- The vet bill was paid (PROJ-9).\n")
    _commit(vault, "run")
    (claim,) = claims_added(vault, [(base, "HEAD")])
    assert claim.note == "knowledge-base/work/projects/widgets/widgets" and claim.sources == 1


def test_non_claim_bullets_ignored(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "knowledge-base/session-log/2026-12.md", "- Ran a consolidation (PROJ-1).\n")
    _write(vault, "knowledge-base/sources/2026-12/notes.md", "- Notes said 200,000 rows (PROJ-2).\n")
    _write(vault, "knowledge-base/review-queue.md", "- Two sources disagree (PROJ-3).\n")
    _write(
        vault,
        "knowledge-base/projects/widgets/widgets.md",
        "- [[limits]] · [[people/sam]]\n- Launch soon, no citation.\n",
    )
    _commit(vault, "run")
    assert claims_added(vault, [(base, "HEAD")]) == []


def test_queue_entries(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(
        vault,
        "knowledge-base/review-queue.md",
        "# Review queue\n\n### 2026-12-18 — Export row cap: 100,000 or 200,000?\n"
        "**Claim:** the notes say 200,000; PROJ-1241 says 100,000 [contradicted]\n\n"
        "### 2026-12-18 — Who owns the runbook?\n",
    )
    _commit(vault, "run")
    assert queue_added(vault, [(base, "HEAD")]) == [
        QueueEntry("Export row cap: 100,000 or 200,000?", "contradicted"),
        QueueEntry("Who owns the runbook?", None),
    ]


def test_queue_marker_in_another_hunk_is_not_attached(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    filler = "".join(f"- old line {i}\n" for i in range(20))
    _write(vault, "knowledge-base/review-queue.md", "# Review queue\n" + filler + "## Resolved\n")
    base = _commit(vault, "before")
    _write(
        vault,
        "knowledge-base/review-queue.md",
        "# Review queue\n### 2026-12-18 — Who owns the runbook?\n"
        + filler
        + "## Resolved\n- An old cap claim [contradicted]\n",
    )
    _commit(vault, "run")
    assert queue_added(vault, [(base, "HEAD")]) == [QueueEntry("Who owns the runbook?", None)]


def test_count_sources() -> None:
    assert count_sources("merged ([example-org/api#57](https://github.com/example-org/api/pull/57))") == 1
    assert (
        count_sources("[[people/sam|Sam]] closed [PROJ-1241](https://linear.app/x/issue/PROJ-1241). See [[exports]]")
        == 1
    )
    assert count_sources("api#40 and https://github.com/example-org/api/pull/57 and example-org/api#40") == 2
    assert count_sources("[[people/priya|Priya]] said so") == 0


def test_count_sources_ignores_non_tickets_and_topic_links() -> None:
    assert count_sources("Export hashes with SHA-256, UTF-8 encoded, per ISO-8601") == 0
    assert count_sources("Exports stream, see [[exports]] and [[limits]]") == 0
    assert count_sources("PROJ-1 and UTF-8", trackers={"PROJ"}) == 1
    assert count_sources("per [[sources/2026-12/2026-12-17-sync|the sync]]") == 1
    assert count_sources("per [[2026-12-17-sync]]", source_notes={"2026-12-17-sync": ()}) == 1


TODAY = "action-items/action-items-2026-12-18.md"
YESTERDAY = (
    "# Action Items\n\n## 🔴 Urgent\n\n- [ ] [#LATE] **Send the numbers** — due\n\n"
    "## 🟡 To Do\n\n- [ ] [#LCHK] **Finish the checklist** — x\n- [ ] [#OVRD] **Send the survey** — x\n"
)


def test_item_changes_vs_yesterday(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    _write(vault, "action-items/action-items-2026-12-17.md", YESTERDAY)
    base = _commit(vault, "yesterday")
    _write(
        vault,
        "action-items/action-items-2026-12-18.md",
        "# Action Items\n\n## 💡 Today's Focus\n\n- **Decide the quota** — focus bullet\n\n"
        "## 🔴 Urgent\n\n- [ ] [#LATE] **Send the numbers** — due\n"
        "- [ ] [#QUOTA] **Decide the quota** — new\n\n## 🟢 Watching\n\n- [ ] [#OVRD] **Send the survey** — x\n\n"
        "## ✅ Recently Completed\n\n- [x] [#LCHK] **Finish the checklist** — done\n\n"
        "## 🪵 Run notes\n\n- **2026-12-18 08:00 UTC** (morning briefing) — 1 new\n",
    )
    _commit(vault, "run")
    found = item_changes(vault, "2026-12-18", [(base, "HEAD")])
    assert not isinstance(found, str)
    changes, carried = found
    assert changes == [
        ItemChange("new", "🔴", "Decide the quota", TODAY),
        ItemChange("moved", "🟢", "Send the survey", TODAY),
        ItemChange("done", "🟡", "Finish the checklist", TODAY),
    ]
    assert carried == 2


def test_item_changes_count_only_this_run(tmp_path: Path) -> None:
    """A later run compares with today's file as it found it, not with yesterday's."""
    vault, _ = _vault(tmp_path)
    _write(vault, "action-items/action-items-2026-12-17.md", YESTERDAY)
    _write(vault, "action-items/action-items-2026-12-18.md", YESTERDAY + "- [ ] [#QUOTA] **Decide the quota** — new\n")
    base = _commit(vault, "the 08:00 briefing")
    _write(
        vault,
        "action-items/action-items-2026-12-18.md",
        YESTERDAY.replace("- [ ] [#LATE]", "- [x] [#LATE]") + "- [ ] [#QUOTA] **Decide the quota** — new\n",
    )
    _commit(vault, "the 11:00 consolidation")
    found = item_changes(vault, "2026-12-18", [(base, "HEAD")])
    assert not isinstance(found, str)
    changes, carried = found
    assert changes == [ItemChange("done", "🔴", "Send the numbers", TODAY)]
    assert carried == 3


def test_item_changes_without_a_baseline_are_unknown(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "action-items/action-items-2026-12-18.md", YESTERDAY)
    _commit(vault, "run")
    assert item_changes(vault, "2026-12-18", [(base, "HEAD")]) == "no earlier list to compare"


def test_commits_between(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "a.md", "one\ntwo\n")
    _write(vault, "b.md", "three\n")
    _commit(vault, "consolidation [08:00]: two notes")
    (commit,) = commits_between(vault, base)
    assert (len(commit.sha), commit.subject, commit.files, commit.insertions) == (
        7,
        "consolidation [08:00]: two notes",
        2,
        3,
    )


def test_commit_subject_with_separators(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "a.md", "one\n")
    _commit(vault, "fix @@ hunk parsing")
    assert [c.subject for c in commits_between(vault, base)] == ["fix @@ hunk parsing"]


A, B = "https://a.example/1", "https://b.example/2"
WIDGETS = "knowledge-base/projects/widgets/widgets.md"


def _claims(tmp_path: Path, before: str, after: str) -> list[tuple[str, int, str]]:
    vault, _ = _vault(tmp_path)
    _write(vault, WIDGETS, "# Widgets\n" + before)
    base = _commit(vault, "before")
    _write(vault, WIDGETS, "# Widgets\n" + after + "\nThe end.\n")
    _commit(vault, "run")
    return [(c.tag, c.sources, c.text) for c in claims_added(vault, [(base, "HEAD")])]


@pytest.mark.parametrize(
    ("marker", "tag"),
    [
        ("[unverified]", "unverified"),
        ("[unverified — not queried this run]", "unverified"),
        ("[single-source: Slack]", "single-source"),
        ("[Contradicted]", "contradicted"),
        ("[[contradicted]]", "cited"),  # a link to a note of that name
        (f"[stale data]({A})", "cited"),  # a link's text
        (f"[stale]({A})", "cited"),
        ("[unverifiedly]", "cited"),
        ("[stale-while-revalidate]", "cited"),
        ("[Speculative decoding]", "cited"),
        (f"[contradicted — see [PR]({A})]", "contradicted"),
        ("[contradicted — see [[sync]]]", "contradicted"),
        ("[stale since 2026-12-01]", "stale"),
        ("[single-source] [contradicted]", "contradicted"),
        ("[stale] [unverified — not queried this run]", "unverified"),
        ("~~[contradicted]~~ [single-source]", "single-source"),
    ],
)
def test_marker_forms(tmp_path: Path, marker: str, tag: str) -> None:
    ((found, sources, text),) = _claims(tmp_path, "", f"- X owns Y ([a]({A}), [b]({B})) {marker}\n")
    assert (found, sources) == (tag, 2)
    assert text.startswith("X owns Y") and (tag == "cited" or text == "X owns Y")


def test_a_wrapped_bullet_is_one_claim(tmp_path: Path) -> None:
    """Its marker and links count wherever they wrapped to; the next bullet and paragraph are not part of it."""
    after = (
        f"- The cap is 200,000 per the notes ([n]({A}))\n  but the tracker says otherwise. [contradicted]\n"
        f"- Exports stream now\n  ([a]({A}), [b]({B})).\n  - A nested fact\n    from {A}\n\nA paragraph [stale]\n"
    )
    assert _claims(tmp_path, "", after) == [
        ("contradicted", 1, "The cap is 200,000 per the notes but the tracker says otherwise."),
        ("cited", 2, "Exports stream now."),
        ("cited", 1, "A nested fact from"),
    ]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (f"- Exports stream now ([a]({A})).", f"* **Exports** stream now, ([the PR]({B}))."),
        (f"- Exports stream now. Memory stays flat. ({A})", f"- Memory stays flat. Exports stream now. ({A})"),
        (f"- [x] Exports stream now ({A})", f"- Exports stream now ({A})"),
        (
            f"- Exports stream now and memory\n  stays flat ([a]({A})).",
            f"- Exports stream now and memory stays flat ({A}).",
        ),
        (f"Exports stream now ([a]({A})). It is done.", f"- Exports stream now ([a]({A}))."),
    ],
)
def test_the_same_words_again_are_not_a_new_claim(tmp_path: Path, before: str, after: str) -> None:
    assert _claims(tmp_path, before + "\n", after + "\n") == []


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (f"- The cap is 100,000 rows ({A})", f"- The cap is 200,000 rows ({A})"),
        (f"- The cap is raised ({A})", f"- The cap is not raised ({A})"),
        (f"- Traffic moved +5% ({A})", f"- Traffic moved -5% ({A})"),
        (f"- Traffic moved 5% ({A})", f"- Traffic moved −5% ({A})"),
        (f"- Exports: ✅ ({A})", f"- Exports: ❌ ({A})"),
        (f"- Latency < 5 s ({A})", f"- Latency > 5 s ({A})"),
        (f"- [ ] The cap is raised ({A})", f"- [x] The cap is raised ({A})"),
        (f"- Is the cap raised? ({A})", f"- Is the cap raised. ({A})"),
        (f"- Priya replaces Sam ({A})", f"- Sam replaces Priya ({A})"),
        (f"- The cap is raised ({A})", f"- The cap is raised ({A}) [contradicted]"),
        (f"- Old. ({A}) [contradicted]\n- The cap is raised. ({A})", f"- The cap is raised. ({A}) [contradicted]"),
    ],
)
def test_a_changed_number_word_or_marker_is_a_new_claim(tmp_path: Path, before: str, after: str) -> None:
    assert len(_claims(tmp_path, before + "\n", after + "\n")) == 1


def test_a_claim_moved_from_another_note_is_not_new(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    line = f"- Exports stream now ({A})\n"
    _write(vault, WIDGETS, "# Widgets\n" + line)
    base = _commit(vault, "before")
    _write(vault, WIDGETS, "# Widgets\n")
    _write(vault, "knowledge-base/topics/exports.md", f"# Exports\n{line}- And they are fast ({A})\n")
    _commit(vault, "run")
    assert [c.text for c in claims_added(vault, [(base, "HEAD")])] == ["And they are fast"]


@pytest.mark.parametrize(
    "text",
    [
        f"```\n- an example {A}\n```",
        f"~~~~\n```\n- an example {A}\n~~~~",
        f"<!--\n- hidden {A} {B}\n-->",
        f"- [ ] Ask Priya {A}",
        f"- ~~Launch is on Tuesday~~ {A}",
        f"- {A}",
        "- Launch soon, no citation",
        f"## - A heading {A}",
        f"| - a table | {A} |",
    ],
)
def test_what_is_not_a_claim(tmp_path: Path, text: str) -> None:
    assert _claims(tmp_path, "", text + "\n") == []


def test_frontmatter_lists_are_not_claims(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, WIDGETS, f"---\nlinks:\n  - see {A}\n---\n- A fact ({A})\n")
    _commit(vault, "run")
    assert [c.text for c in claims_added(vault, [(base, "HEAD")])] == ["A fact"]


@pytest.mark.parametrize(
    ("bullet", "text"),
    [
        (f"Launch is on Tuesday {A} (not confirmed, Priya disputes it)", "(not confirmed, Priya disputes it)"),
        (f"The job was removed (planned, see [x]({A}))", "The job was removed (planned, see x)"),
        (f"The job was removed (per [x]({A}), {B}, and example-org/api#5)", "The job was removed"),
        (f"The job was removed ([the sync notes]({A}), [PR #57]({B}), [[sources/2026-12/sync|sync]])", "removed"),
        (f"The job was removed ([not confirmed]({A}))", "The job was removed (not confirmed)"),
        (f"The job was removed (per [Sam, who doubts it]({A}))", "The job was removed (per Sam, who doubts it)"),
        ("The job was removed ([[sources/2026-12/sync|planned only]])", "The job was removed (planned only)"),
        (f"-5% traffic ({A})", "-5% traffic"),
        (f"[x] The job was removed ({A})", "The job was removed"),
        (f"~~On Tuesday.~~ Launch is on Friday ({A})", "Launch is on Friday"),
    ],
)
def test_a_qualifier_in_parentheses_stays(tmp_path: Path, bullet: str, text: str) -> None:
    ((_, _, shown),) = _claims(tmp_path, "", f"- {bullet}\n")
    assert shown.endswith(text) and "~" not in shown


def test_log_is_matched_as_a_word(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    names = ("catalog-quota", "login-flow", "logistics", "w-log", "log", "decision_log")
    for name in names:
        _write(vault, f"knowledge-base/projects/widgets/{name}.md", f"- A fact about {name} ({A})\n")
    _commit(vault, "run")
    found = {c.note.rsplit("/", 1)[-1] for c in claims_added(vault, [(base, "HEAD")])}
    assert found == {"catalog-quota", "login-flow", "logistics"}


PR = "https://github.com/example-org/api/pull/57"
DOC_ID = "1AbCdEfGhIjKlMnOp"
DOC = f"https://docs.google.com/document/d/{DOC_ID}"


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (f"[1]({A}). and {A}.", 1),
        (f"{A} and {A}, and {A}/", 1),
        (f"{A} and {A}#c2 and {A}?x=1", 1),
        ("http://a.example/1 and https://www.a.example/1", 1),
        (f"`{A}` vs {A}", 1),
        (f"{PR} and {PR}/files and example-org/api#57 and Example-Org/api#57", 1),
        (f"{PR} and {PR}0", 2),
        ("[PROJ-1](https://linear.app/x/issue/proj-1/some-title) and PROJ-1", 1),
        ("PROJ-1 and https://linear.app/x/issue/PROJ-12", 2),
        ("PROJ-1 and https://acme.example/tickets/PROJ-1/history", 1),
        ("[[sources/2026-12/sync]] and [[sync|the sync]] and [[knowledge-base/sources/2026-12/sync]]", 1),
        (f"[[sources/2026-12/pr-57]] ({PR}/files)", 1),
        (f"[[sources/2026-12/pr-57]] ({A})", 2),
        ("[a](https://a.example/w/X_(y)) and https://a.example/w/X_(y).", 1),
        (f"{A} and {B}", 2),
        (f"{DOC}/edit#heading=h.1 and {DOC}/view and {DOC}", 1),
        (f"{DOC} and https://docs.google.com/document/u/0/d/{DOC_ID}/edit?tab=t.0", 1),
        (f"https://drive.google.com/open?id={DOC_ID} and https://drive.google.com/file/d/{DOC_ID}/view", 1),
        (f"{DOC}/edit and {DOC}xyz/edit", 2),
        ("http://localhost:3000/x and http://127.0.0.1:8000 and http://[::1]:80/ and http://app.localhost/a", 0),
        ("http://mac.local:8080/x and https://localhost.example.com/1", 1),
    ],
)
def test_one_source_counts_once(text: str, want: int) -> None:
    notes = {"sync": (), "pr-57": ("gh:example-org/api#57",)}
    assert count_sources(text, trackers={"PROJ"}, source_notes=notes) == want


def test_a_source_note_and_the_page_it_is_about_are_one_source(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    _write(vault, "knowledge-base/sources/2026-12/pr-57.md", f"---\nsource: {PR}\n---\n# PR\nAlso {A}\n")
    base = _commit(vault, "sources")
    _write(vault, WIDGETS, f"- It merged, [[pr-57]] ({PR})\n- It is fast, [[pr-57]] ({A})\n")
    _commit(vault, "run")
    assert [c.sources for c in claims_added(vault, [(base, "HEAD")])] == [1, 2]


def test_a_queue_entry_that_was_there_is_not_new(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    path = "knowledge-base/review-queue.md"
    _write(vault, path, "# Queue\n## Pending\n### 2026-12-17 — Who owns it?\n## Reviewed\n")
    base = _commit(vault, "before")
    _write(
        vault,
        path,
        "# Queue\n## Pending\n```\n### An example\n```\n### 2026-12-18 — **Cap**: which one?\n"
        "**Claim:** two answers\n  [unverified — not queried this run]\n## Reviewed\n### 2026-12-17 — Who owns it?\n",
    )
    _commit(vault, "run")
    assert queue_added(vault, [(base, "HEAD")]) == [QueueEntry("Cap: which one?", "unverified")]


def test_a_queue_entry_shows_its_most_serious_marker_wherever_it_is(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    path = "knowledge-base/review-queue.md"
    _write(vault, path, "# Queue\n### Who owns it? [unverified]\n")
    base = _commit(vault, "before")
    _write(
        vault,
        path,
        "# Queue\n### Who owns it? [single-source]\n### Which cap? [contradicted]\n- A [single-source]\n"
        f"### Which date?\n- A [stale]\n- B\n  [unverified — see\n  [PR]({A})]\n### Which name?\n- A\n",
    )
    _commit(vault, "run")
    assert queue_added(vault, [(base, "HEAD")]) == [
        QueueEntry("Which cap?", "contradicted"),
        QueueEntry("Which date?", "unverified"),
        QueueEntry("Which name?", None),
    ]


def test_uncommitted_notes_and_lists_are_reported(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    _write(vault, WIDGETS, "- A\n")
    _commit(vault, "run")
    _write(vault, "scratch.txt", "not the run's record")
    assert uncommitted(vault) == []
    _write(vault, WIDGETS, "- B\n")
    _write(vault, "action-items/new/list é.md", "- C\n")
    assert sorted(uncommitted(vault)) == ["action-items/new/list é.md", WIDGETS]


def test_items_after_a_gap_compare_with_the_last_list(tmp_path: Path) -> None:
    """Monday's run compares with Friday's list; a list dated later is never the baseline."""
    vault, _ = _vault(tmp_path)
    _write(vault, "action-items/action-items-2026-12-15.md", YESTERDAY.replace("LATE", "OLDR"))
    _write(vault, "action-items/action-items-2026-12-16.md", YESTERDAY)
    _write(vault, "action-items/action-items-2026-12-19.md", "# Action Items\n")
    base = _commit(vault, "before")
    _write(vault, "action-items/action-items-2026-12-18.md", YESTERDAY + "- [ ] [#QUOTA] **Decide the quota** — new\n")
    _commit(vault, "run")
    assert item_changes(vault, "2026-12-18", [(base, "HEAD")]) == (
        [ItemChange("new", "🟡", "Decide the quota", TODAY)],
        3,
    )
    assert item_changes(vault, "2026-12-20", [(base, "HEAD")]) == item_changes(vault, "2026-12-18", [(base, "HEAD")])


def test_a_run_that_touched_no_list_is_told_by_the_days_own(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    _write(vault, TODAY, YESTERDAY)
    base = _commit(vault, "before")
    _write(vault, WIDGETS, "- A\n")
    _commit(vault, "run")
    assert item_changes(vault, "2026-12-18", [(base, "HEAD")]) == ([], 3)
    assert item_changes(vault, "2026-12-20", [(base, "HEAD")]) == "no list committed for the day"
    _git(vault, "rm", "-q", TODAY)
    _commit(vault, "run")
    assert item_changes(vault, "2026-12-18", [(base, "HEAD")]) == "no list committed for the day"


def _today(vault: Path, *lists: str) -> tuple[list[ItemChange], int] | str:
    """What the later lists changed, one commit each, after the first."""
    _write(vault, TODAY, lists[0])
    before = _commit(vault, "before")
    steps = []
    for text in lists[1:]:
        _write(vault, TODAY, text)
        steps.append((before, before := _commit(vault, "run")))
    return item_changes(vault, "2026-12-18", steps)


def test_an_item_that_gains_a_tag_is_the_same_item(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    plain, tagged = "## 🟡 To Do\n- [ ] **Call** — x\n", "## 🟡 To Do\n- [ ] [#CALL] **Call** — x\n"
    done = tagged.replace("[ ]", "[x]")
    assert _today(vault, plain, tagged) == ([], 1)
    assert _today(vault, plain, done) == ([ItemChange("done", "🟡", "Call", TODAY)], 0)
    # done first, tagged later: counted once, from its first state
    assert _today(vault, plain, plain.replace("[ ]", "[x]"), done) == ([ItemChange("done", "🟡", "Call", TODAY)], 0)
    # a second item of that title, while the first is still there, is a new one
    assert _today(vault, plain, plain + "- [ ] [#CALL] **Call** — x\n") == ([ItemChange("new", "🟡", "Call", TODAY)], 1)


def test_an_item_added_already_done_is_shown_as_done(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    more = YESTERDAY + "- [x] [#FAST] **Fix the link** — y\n"
    assert _today(vault, YESTERDAY, more) == ([ItemChange("done", "🟡", "Fix the link", TODAY)], 3)
    assert _today(vault, more + "\n", more) == ([], 3)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("diff.noprefix", "true"),
        ("diff.dstPrefix", "new/"),
        ("diff.external", "false"),
        ("color.ui", "always"),
        ("log.showSignature", "true"),
        ("core.abbrev", "12"),
        ("diff.renames", "copies"),
    ],
)
def test_the_owners_git_config_changes_nothing(tmp_path: Path, key: str, value: str) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, WIDGETS, f"- Exports stream ({A})\n")
    _commit(vault, "run")
    want = (claims_added(vault, [(base, "HEAD")]), commits_between(vault, base))
    _git(vault, "config", key, value)
    assert (claims_added(vault, [(base, "HEAD")]), commits_between(vault, base)) == want and want[0] and want[1]


def test_a_git_failure_is_never_an_empty_answer(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    nowhere = "0" * 40
    for read in (claims_added, queue_added):
        with pytest.raises(GitError, match="failed in the vault|isn't on this machine"):
            read(vault, [(nowhere, "HEAD")])
    with pytest.raises(GitError, match="failed in the vault|isn't on this machine"):
        commits_between(vault, nowhere)
    with pytest.raises(GitError):
        item_changes(vault, "2026-12-18", [("HEAD", nowhere)])


def test_unusual_line_separators_stay_inside_their_line(tmp_path: Path) -> None:
    assert _claims(tmp_path, "", f"- Exports\u2028stream\x85now ({A})\r\n") == [("cited", 1, "Exports stream now")]
