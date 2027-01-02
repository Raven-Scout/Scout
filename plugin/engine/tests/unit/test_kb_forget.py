"""``scoutctl kb forget``: the report misses no place it can read, the removal takes the name out of the present files
and nothing else, and both say what stays. Everybody here is invented."""

from __future__ import annotations

import json
import random
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import delegate_mirror as dm
from scout import repo_sync as rs
from scout.cli import app
from scout.kb import forget as kf
from scout.kb import name_trace as nt
from scout.kb import owner_folder
from scout.kb.hook_paths import NOTE_INDEX_NAME
from scout.kb.name_uses import NameIndex, links
from scout.kb.rename import Refused, _properties
from scout.repo_sync import RepoSyncError

from .privacy_vault_helpers import git
from .test_delegate_mirror import _bare, _link
from .test_delegate_mirror import vault as mirror_vault  # noqa: F401 - a fixture
from .test_kb_rename import TEMPLATE, commit, files, put, text

KB = "knowledge-base/"
SAM, PRIYA, DEMO, PEOPLE = (
    f"{KB}people/sam-rivera.md",
    f"{KB}people/priya-shah.md",
    f"{KB}projects/demo/demo.md",
    f"{KB}people.md",
)
TALK, NEW_TALK = f"{KB}meetings/2026-10-01-sam-rivera-1-1.md", f"{KB}meetings/2026-10-01-name-removed-1-1.md"
TODAY = "action-items/action-items-2026-10-01.md"
LOG, IDS = ".scout-logs/run.jsonl", ".scout-state/id-map.json"
GONE = kf.PROSE

SEED = {
    SAM: "---\nname: Sam Rivera\ntype: person\naliases: [Sam]\nemail: sam@example.org\nslack: U0SAMSAM12\n---\n"
    "\n# Sam Rivera\n\nDesigner.\n",
    PRIYA: "---\nname: Priya Shah\ntype: person\nrelationships:\n  - type: works_with\n    target: Sam Rivera\n---\n"
    "\n# Priya Shah\n\n[[sam-rivera]] helps, [[sam-rivera|the designer]] too.\n",
    PEOPLE: "# People\n\n| Name | Role | Email |\n|---|---|---|\n| [[sam-rivera\\|Sam Rivera]] | Designer | "
    "sam@example.org |\n"
    "| Priya Shah | Works with Sam Rivera | |\n\n- **Sam Rivera** (contractor): designer\n  - likes tea\n"
    "- Priya Shah\n\n"
    "## Sam Rivera\n\nMore.\n\n## Priya Shah\n\nPM.\n",
    DEMO: '---\nname: Demo\ntype: project\nowner: "[[people/sam-rivera|Sam Rivera]]"\nteam: [Sam Rivera, Priya Shah]\n'
    "relationships:\n  - {type: worked_on_by, target: Sam Rivera}\n  - {type: worked_on_by, target: Priya Shah}\n---\n"
    "\n# Demo\n\nRivera, Sam wrote it: sam@example.org, <@U0SAMSAM12>, https://git.example.org/samrivera.\n"
    "See [[2026-10-01-sam-rivera-1-1]], [her note](../../people/sam-rivera.md#role) and\n"
    "[the talk](../../meetings/2026-10-01-sam-rivera-1-1.md). [[Sam]] agreed.\nSam said hi. Same here.\n",
    TALK: "---\nname: Sam Rivera 1-1\n---\n\n# Sam Rivera 1-1\n\nAbout [[Demo]].\n",
    TODAY: "- [ ] **Reply to Sam Rivera** about [[Sam Rivera 1-1]]\n- [ ] Ask Priya\n",
    IDS: '{"a": {"last_title": "Reply to Sam Rivera"}}\n',
    "scout-config.yaml": "user:\n  email: owner@example.org\n",
    ".gitignore": ".scout-logs/\n.scout-cache/\n",
}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr("scout.kb.hook_paths.account_home", lambda: folder)
    for name in ("SCOUT_MODE", "SCOUT_READER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(kf, "_commit", commit)
    return folder


@pytest.fixture
def vault(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = (tmp_path / "vault").resolve()
    root.mkdir()
    git(root, "init", "-q")
    put(root, SEED)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(root))
    (root / ".scout-logs").mkdir()
    (root / LOG).write_text('{"to": "\\nSam Rivera", "path": "people/sam-rivera.md"}\n{"x": 1}\n')
    return root


def report(vault: Path, who: str = "Sam Rivera", *also: str) -> kf.Report:
    return kf.report(vault, who, also, env={})


def remove(vault: Path, who: str = "Sam Rivera", *also: str) -> kf.Report:
    found = report(vault, who, *also)
    if found.refused:
        raise found.refused
    assert found.removal is not None
    return kf.apply(vault, who, also, confirm=found.removal.code, env={})


def finder(*names: str, exact: tuple[str, ...] = (), possible: tuple[str, ...] = ()) -> nt.Finder:
    return nt.Finder(nt.Person(names[0] if names else "x", None, names, exact, possible))


# ----- finding a name ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "said", "matched"),
    [
        ("Sam Rivera", "ask Sam Rivera's team", "Sam Rivera"),
        ("Sam Rivera", "SAM  RIVERA", "SAM  RIVERA"),
        ("Sam Rivera", "sam-rivera.md", "sam-rivera"),
        ("Sam Rivera", "x_sam_rivera_y", "sam_rivera"),
        ("Sam Rivera", "Sam\nRivera", "Sam\nRivera"),
        ("Sam Rivera", "> Sam\n> Rivera", "Sam\n> Rivera"),
        ("Sam Rivera", "Rivera, Sam", "Rivera, Sam"),
        ("Sam Rivera", "**Sam** Rivera", "Sam** Rivera"),
        ("Sam Rivera", "Sam%20Rivera.md", "Sam%20Rivera"),
        ("Sam Rivera", "to sam.rivera+x@mail.example.org now", "sam.rivera+x@mail.example.org"),
        ("Sam Rivera", '"\\nSam Rivera"', "Sam Rivera"),
        ("Sam Rivera", "%2FSam%20Rivera", "Sam%20Rivera"),
        ("Sam Rivera", "- Sam\n- Rivera", None),
        ("Sam Rivera", "Sam and Rivera", None),
        ("Sam Rivera", "Samuel Riverason", None),
        ("Sam Rivera", "Balsam Rivera", None),
        ("René Lee", "Rene Lee", "Rene Lee"),
        ("Rene Lee", "Rene\u0301 Lee!", "Rene\u0301 Lee"),
        ("René Lee", '"Ren\\u00e9 Lee"', "Ren\\u00e9 Lee"),
        ("René Lee", "Ren%C3%A9%20Lee", "Ren%C3%A9%20Lee"),
        ("Pat O'Neil", "Pat O’Neil", "Pat O’Neil"),
        ("Anna Maria Lee", "Lee, Anna Maria", "Lee, Anna Maria"),
        ("Sam R. Rivera", "Sam R. Rivera", "Sam R. Rivera"),
        ("Sam Rivera", "I like Sam. Rivera is a town", None),
        ("Mark Will", "The mark will hold", None),
        ("田中太郎", "昨日田中太郎さんと", "田中太郎"),
        ("Ş. Öz", "Ş. Öz", "Ş. Öz"),
    ],
)
def test_the_spellings_of_a_name(name: str, said: str, matched: str | None) -> None:
    hits = finder(name).sure(said)
    assert [said[h.start : h.end] for h in hits] == ([matched] if matched else [])
    assert finder(name).holds(said.encode()) is bool(matched)


def test_one_word_alone_is_only_possible_and_needs_a_capital() -> None:
    f = finder("Mark Will", possible=("Mark", "Will"))
    said = "Mark will mark it. @will, ask Mark Will."
    sure, maybe = f.find(said)
    assert [said[h.start : h.end] for h in sure] == ["Mark Will"]
    assert [said[h.start : h.end] for h in maybe] == ["Mark will", "Mark", "will"]
    assert said[maybe[2].start - 1] == "@"


def test_a_name_in_small_letters_counts_once_the_owner_says_so(vault: Path) -> None:
    put(vault, {f"{KB}x.md": "ask sam rivera\n"})
    assert f"{KB}x.md" in {f.path for f in report(vault).possible}
    remove(vault, "Sam Rivera", "sam rivera")
    assert text(vault, f"{KB}x.md") == f"ask {GONE}\n"


# ----- the report --------------------------------------------------------------------------------


def test_the_report_lists_every_place_and_writes_nothing(vault: Path) -> None:
    before = files(vault), (vault / LOG).read_bytes(), git(vault, "rev-parse", "HEAD")
    out = report(vault)
    assert {f.path for f in out.sure} == {SAM, PRIYA, PEOPLE, DEMO, TALK, TODAY, IDS, LOG}
    lines = {f.path: f.lines for f in out.files}
    assert lines[DEMO] == [4, 5, 7, 13, 14, 15]
    assert lines[LOG] == [1]
    assert [(f.path, f.possible) for f in out.possible] == [(DEMO, [16])]
    assert set(out.person.exact) == {"sam@example.org", "U0SAMSAM12"} and out.person.joined == ("SamRivera",)
    assert (files(vault), (vault / LOG).read_bytes(), git(vault, "rev-parse", "HEAD")) == before
    shown = "\n".join(out.lines())
    assert f"{DEMO}: lines 4, 5, 7, 13, 14, 15" in shown and "Scout can't see backups" in shown


def test_the_owners_details_and_ones_two_people_share_are_not_the_persons(vault: Path) -> None:
    put(
        vault,
        {
            SAM: "---\nname: Sam Rivera\nemail: [owner@example.org, desk@example.org, sam@example.org]\n---\n",
            PRIYA: "---\nname: Priya Shah\nemail: desk@example.org\n---\n",
        },
    )
    assert [e for e in report(vault).person.exact if "@" in e] == ["sam@example.org"]


def test_a_name_two_people_have_is_only_possible(vault: Path) -> None:
    put(
        vault, {f"{KB}clients/sam-rivera.md": "---\nname: Sam Rivera\ntype: person\n---\n", f"{KB}x.md": "Sam Rivera\n"}
    )
    with pytest.raises(Refused) as e:
        report(vault)
    assert e.value.code == "ambiguous"
    out = report(vault, SAM)
    assert "Sam Rivera" in out.person.possible and "Sam Rivera" not in out.person.names
    assert f"{KB}x.md" in {f.path for f in out.possible}
    assert f"{KB}clients/sam-rivera.md" not in {f.path for f in out.sure}


def test_someone_without_a_note(vault: Path) -> None:
    put(vault, {f"{KB}x.md": "Kim Novak called. Kim again.\n"})
    out = report(vault, "Kim Novak")
    assert out.person.rel is None and [f.path for f in out.sure] == [f"{KB}x.md"]
    remove(vault, "Kim Novak")
    assert text(vault, f"{KB}x.md") == f"{GONE} called. Kim again.\n"
    remove(vault, "Kim Novak", "Kim")
    assert text(vault, f"{KB}x.md") == f"{GONE} called. {GONE} again.\n"


def test_one_word_removes_nothing_until_it_is_added(vault: Path) -> None:
    put(vault, {f"{KB}x.md": "Cher called.\n"})
    out = report(vault, "Cher")
    assert not out.sure and [f.path for f in out.possible] == [f"{KB}x.md"]
    with pytest.raises(Refused) as e:
        remove(vault, "Cher")
    assert e.value.code == "nothing_to_do"


def test_a_project_is_not_a_person(vault: Path) -> None:
    with pytest.raises(Refused) as e:
        report(vault, "Demo")
    assert e.value.code == "not_a_person"


def test_the_history_counts_what_no_branch_holds_too(vault: Path) -> None:
    base = git(vault, "rev-parse", "HEAD").strip()
    put(vault, {f"{KB}x.md": "Sam Rivera one\n"}, "about Sam Rivera")
    git(vault, "reset", "-q", "--hard", base)
    git(vault, "reflog", "expire", "--expire=now", "--all")
    out = report(vault).history
    assert (len(out.old), out.messages) == (1, 1)
    put(vault, {TALK: None, f"{KB}meetings/talk.md": SEED[TALK]})
    out = report(vault).history
    assert TALK in out.paths


def test_files_nobody_can_search_are_named(vault: Path) -> None:
    put(vault, {f"{KB}scan.pdf": "%PDF-1.7 nothing\n"})
    (vault / f"{KB}db.sqlite").write_bytes(b"\0\1Sam Rivera\0")
    out = report(vault)
    assert out.blind.opaque == [f"{KB}scan.pdf"]
    assert next(f for f in out.files if f.path.endswith("db.sqlite")).in_bytes


def test_claude_codes_own_records_are_counted(vault: Path, home: Path) -> None:
    folder = home / ".claude/projects" / "".join(c if c.isalnum() else "-" for c in str(vault))
    folder.mkdir(parents=True)
    (folder / "a.jsonl").write_text('{"m": "Sam Rivera"}\n')
    (folder / "b.jsonl").write_text("{}\n")
    assert report(vault).records == (folder, 1)
    assert remove(vault).records == (folder, 1)


# ----- the copies --------------------------------------------------------------------------------


def test_a_git_remote_is_judged_by_what_was_last_seen_there(vault: Path, tmp_path: Path) -> None:
    bare = tmp_path / "copy.git"
    git(vault, "clone", "-q", "--bare", str(vault), str(bare))
    git(vault, "remote", "add", "origin", str(bare))
    unknown = report(vault).copies[0]
    assert unknown.files is None and unknown.holds
    git(vault, "fetch", "-q", "origin")
    copy = remove(vault).copies[0]
    assert (copy.kind, copy.name) == ("remote", "origin")
    assert copy.files is not None and {SAM, DEMO, TODAY} <= set(copy.files)
    git(vault, "push", "-q", "origin", "HEAD")
    copy = report(vault).copies[0]
    assert copy.files == [] and copy.history == 7
    git(vault, "remote", "set-url", "origin", "https://user:secret@git.example.org/x.git")
    assert report(vault).copies[0].where == "https://git.example.org/x.git"


def test_the_agnes_repository_and_who_reads_which_note_there(vault: Path) -> None:
    config = "privacy:\n  federation:\n    enabled: true\n  federation_defaults:\n"
    put(vault, {"scout-config.yaml": f"{config}    - {{glob: '{KB}projects/**', scope: ['person:kim@example.org']}}\n"})
    head = git(vault, "rev-parse", "HEAD").strip()
    rs.save_state(
        vault,
        rs.LinkState(
            agnes_url="https://agnes.example.org",
            clone_url="https://agnes.example.org/r.git",
            linked_at="",
            last_laptop=head,
            last_mirror=head,
        ),
    )
    out = report(vault)
    assert [(c.kind, c.where) for c in out.copies] == [("agnes", "https://agnes.example.org/r.git")]
    assert DEMO in (out.copies[0].files or [])
    assert out.shared == {"person:kim@example.org": [DEMO]}


def test_an_agents_mirror_holds_only_what_it_was_sent(
    home: Path,
    mirror_vault: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    put(mirror_vault, {f"{KB}topics/kim.md": "# Kim\n\nKim Novak called.\n"})
    _link(mirror_vault, "grok-personal", _bare(tmp_path, "grok"))
    copy = next(c for c in report(mirror_vault, "Kim Novak").copies if c.kind == "agent")
    assert (copy.name, copy.files, copy.history) == ("grok-personal", [f"{KB}topics/kim.md"], 0)
    put(mirror_vault, {f"{KB}topics/kim.md": "# Kim\n\nSomebody called.\n"})
    dm.sync(mirror_vault, "grok-personal")
    copy = next(c for c in report(mirror_vault, "Kim Novak").copies if c.kind == "agent")
    assert (copy.files, copy.history) == ([], 1)


def test_a_link_state_that_cant_be_read_is_said(vault: Path) -> None:
    (vault / ".scout-state/repo-sync.json").write_text("not json")
    (vault / ".scout-state/delegate-mirrors.json").write_text("{}")
    out = report(vault)
    assert len(out.problems) == 2 and "Couldn't check the link to Agnes" in "\n".join(out.stays())


# ----- the removal -------------------------------------------------------------------------------


def test_the_removal_takes_the_name_out_in_one_save(vault: Path) -> None:
    before = git(vault, "rev-parse", "HEAD").strip()
    out = remove(vault)
    assert out.removal is not None and out.removal.done and not out.sure
    assert not (vault / SAM).exists() and not (vault / TALK).exists()
    assert text(vault, PRIYA) == (
        f"---\nname: Priya Shah\ntype: person\n---\n\n# Priya Shah\n\n{GONE} helps, the designer too.\n"
    )
    assert text(vault, PEOPLE) == (
        f"# People\n\n| Name | Role | Email |\n|---|---|---|\n| Priya Shah | Works with {GONE} | |\n\n- Priya Shah\n\n"
        "## Priya Shah\n\nPM.\n"
    )
    assert text(vault, DEMO) == (
        '---\nname: Demo\ntype: project\nowner: "name removed"\nteam: [name removed, Priya Shah]\n'
        "relationships:\n  - {type: worked_on_by, target: Priya Shah}\n---\n"
        f"\n# Demo\n\n{GONE} wrote it: {GONE}, <@{GONE}>, https://git.example.org/name-removed.\n"
        "See [[2026-10-01-name-removed-1-1]], her note and\n"
        f"[the talk](../../meetings/2026-10-01-name-removed-1-1.md). {GONE} agreed.\nSam said hi. Same here.\n"
    )
    assert text(vault, NEW_TALK) == f"---\nname: name removed 1-1\n---\n\n# {GONE} 1-1\n\nAbout [[Demo]].\n"
    assert text(vault, TODAY) == f"- [ ] **Reply to {GONE}** about [[name removed 1-1]]\n- [ ] Ask Priya\n"
    assert json.loads(text(vault, IDS)) == {"a": {"last_title": f"Reply to {GONE}"}}
    assert json.loads(text(vault, LOG).splitlines()[0]) == {"to": f"\n{GONE}", "path": "people/name-removed.md"}
    assert git(vault, "rev-parse", "HEAD^").strip() == before
    assert git(vault, "status", "--porcelain") == ""
    message = git(vault, "log", "-1", "--format=%B").lower()
    assert "sam" not in message and "rivera" not in message
    assert out.history.old and "older version" in "\n".join(out.stays())  # and it says the history still has it


def test_links_between_the_notes_that_stay_still_work(vault: Path) -> None:
    remove(vault)
    texts = {rel: data.decode() for rel, data in files(vault).items()}
    index = NameIndex.of(texts)
    assert [index.one(t) for _s, _e, t in links(texts[DEMO])] == [NEW_TALK]
    assert [index.one(t) for _s, _e, t in links(texts[TODAY])] == [NEW_TALK]


def test_a_git_revert_brings_the_saved_files_back(vault: Path) -> None:
    before = files(vault)
    out = remove(vault)
    assert out.removal is not None and out.removal.commit
    git(vault, "-c", "commit.gpgsign=false", "revert", "--no-edit", out.removal.commit)
    assert files(vault) == before


def test_what_is_left_is_named_with_why(vault: Path) -> None:
    put(
        vault,
        {
            "SKILL.md": "See Sam Rivera.\n",
            "scout-config.yaml": "note: Sam Rivera\n",
            f"{KB}bad.md": "---\nabout: [Sam Rivera\n---\n",
        },
    )
    (vault / f"{KB}draft.md").write_text("Sam Rivera\n")
    (vault / ".scout-logs/x.bin").write_bytes(b"\0Sam Rivera")
    (vault / ".scout-logs/link").symlink_to("Sam Rivera")
    out = remove(vault)
    assert out.removal is not None
    assert out.removal.left == {
        "SKILL.md": "instructions",
        "scout-config.yaml": "settings",
        f"{KB}bad.md": "properties",
        f"{KB}draft.md": "unsaved",
        ".scout-logs/x.bin": "not-text",
        ".scout-logs/link": "link",
    }
    assert text(vault, "SKILL.md") == "See Sam Rivera.\n"
    assert {f.path for f in out.sure} == set(out.removal.left)


def test_an_agents_unaccepted_text_is_left(vault: Path) -> None:
    rel = f"{KB}from-agents/grok/x.md"
    put(vault, {rel: "---\nsource: delegate:grok\n---\n\nSam Rivera\n"})
    out = remove(vault)
    assert out.removal is not None and out.removal.left == {rel: "unaccepted"}


def test_the_code_names_what_was_shown(vault: Path) -> None:
    shown = report(vault).removal
    assert shown is not None
    put(vault, {TODAY: SEED[TODAY] + "- [ ] Sam Rivera again\n"})
    before = files(vault)
    with pytest.raises(Refused) as e:
        kf.apply(vault, "Sam Rivera", confirm=shown.code, env={})
    assert e.value.code == "changed_since" and files(vault) == before
    assert "Sam Rivera" in text(vault, LOG)


def test_unsaved_edits_are_refused(vault: Path) -> None:
    (vault / TODAY).write_text("- [ ] Sam Rivera, new\n")
    out = report(vault)
    assert out.refused is not None and out.refused.code == "unsaved_edits"
    assert TODAY in {f.path for f in out.sure}  # the report itself still works


def test_a_failed_save_puts_everything_back_and_leaves_the_logs(vault: Path) -> None:
    before = files(vault), text(vault, LOG)
    shown = report(vault).removal
    assert shown is not None

    def fails(_vault: Path, _message: str, _paths: list[str]) -> str:
        raise RepoSyncError("commit_failed", "no")

    with pytest.raises(RepoSyncError):
        kf.apply(vault, "Sam Rivera", confirm=shown.code, env={}, commit=fails)
    assert (files(vault), text(vault, LOG)) == before


def test_a_second_person_gets_a_file_name_of_their_own(vault: Path) -> None:
    put(vault, {NEW_TALK: "# (name removed) 1-1\n"})
    remove(vault)
    assert (vault / f"{KB}meetings/2026-10-01-name-removed-2-1-1.md").exists()
    assert "[[2026-10-01-name-removed-2-1-1]]" in text(vault, DEMO)


def test_two_files_that_would_be_called_the_same_are_refused(vault: Path) -> None:
    put(vault, {TALK.replace("sam-rivera", "sam--rivera").replace(".md", ".MD"): "x\n", f"{KB}a.md": "x\n"})
    out = report(vault)
    assert out.refused is not None and out.refused.code == "taken"


def test_a_note_kept_private_by_its_path_isnt_opened_up(vault: Path) -> None:
    put(
        vault, {"scout-config.yaml": f"privacy:\n  visibility_defaults:\n    - {{glob: {TALK}, visibility: private}}\n"}
    )
    out = report(vault)
    assert out.refused is not None and out.refused.code == "would_open_up"


def test_a_private_persons_other_mentions_are_warned_about(vault: Path) -> None:
    put(vault, {SAM: SEED[SAM].replace("type: person", "type: person\nvisibility: private")})
    out = report(vault).removal
    assert out is not None and "Their note is private" in out.notices[0]


def test_the_search_indexes_go(vault: Path, home: Path) -> None:
    _fd, folder = owner_folder.open_owner_folder(NOTE_INDEX_NAME)
    mine, other = folder / f"{owner_folder.vault_key(vault)}-words-1.sqlite", folder / "0.sqlite"
    mine.write_text("x")
    other.write_text("x")
    view = vault / ".git/scout-delegate-views/grok/abc"
    view.mkdir(parents=True)
    remove(vault)
    assert not mine.exists() and other.exists() and not view.exists()


def test_a_log_that_changes_meanwhile_is_left(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = kf._scrubbed

    def slow(scrub: kf._Scrub, rel: str, data: bytes) -> bytes:
        out = real(scrub, rel, data)
        if rel == LOG:
            with (vault / LOG).open("a") as f:
                f.write("new row\n")
        return out

    monkeypatch.setattr(kf, "_scrubbed", slow)
    out = remove(vault)
    assert out.removal is not None and out.removal.left == {LOG: "changed"}
    assert text(vault, LOG).endswith("new row\n") and "Sam Rivera" in text(vault, LOG)


# ----- who may -----------------------------------------------------------------------------------


@pytest.mark.parametrize("env", [{"SCOUT_MODE": "dreaming"}, {"SCOUT_READER": "autonomous"}])
def test_a_scheduled_run_gets_neither(vault: Path, env: dict[str, str]) -> None:
    before = files(vault)
    with pytest.raises(RepoSyncError) as e:
        kf.report(vault, "Sam Rivera", env=env)
    assert e.value.code == "headless_refused"
    with pytest.raises(RepoSyncError) as e:
        kf.apply(vault, "Sam Rivera", confirm="x", env=env)
    assert e.value.code == "headless_refused" and files(vault) == before


def test_the_run_broker_doesnt_know_the_command() -> None:
    from scout.sandbox.kb_broker import ALLOWED

    assert ("forget",) not in ALLOWED


def _cli(vault: Path, *args: str) -> tuple[int, str]:
    out = CliRunner().invoke(app, ["kb", "forget", *args, "--repo", str(vault)])
    return out.exit_code, out.output


def test_the_command_in_a_run_is_refused(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_MODE", "dreaming")
    code, said = _cli(vault, "Sam Rivera")
    assert code == 1 and "scheduled run" in said and SAM not in said


def test_the_command_reports_then_removes_with_the_vaults_own_save_script(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    for name in ("SCOUT_MODE", "SCOUT_READER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(vault.parent / "home"))
    monkeypatch.setattr("scout.kb.hook_paths.account_home", lambda: vault.parent / "home")
    put(vault, {"scripts/git-safe-commit.sh": TEMPLATE.read_text().replace("{{SCOUT_DIR}}", str(vault))})
    (vault / "scripts/git-safe-commit.sh").chmod(0o755)
    git(vault, "commit", "-qam", "mode")

    code, said = _cli(vault, "Sam Rivera")
    assert code == 0 and "Nothing was changed." in said
    code, said = _cli(vault, "Sam Rivera", "--confirm", "x")
    assert code == 1 and "--confirm goes with --remove" in said
    code, said = _cli(vault, "Sam Rivera", "--remove", "--json")
    assert code == 1
    doc = json.loads(said)
    assert doc["removed"] is False and (vault / SAM).exists()
    code, said = _cli(vault, "Sam Rivera", "--remove", "--confirm", "0000000000")
    assert code == 1 and (vault / SAM).exists()
    code, said = _cli(vault, "Sam Rivera", "--remove", "--confirm", doc["removal"]["code"])
    assert code == 0 and "git revert" in said and "In the history: " in said
    assert not (vault / SAM).exists() and git(vault, "status", "--porcelain") == ""


def test_the_question_is_asked_and_no_means_no(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scout.cli._interactive", lambda: True)
    before = files(vault)
    args = ["kb", "forget", "Sam Rivera", "--remove", "--repo", str(vault)]
    out = CliRunner().invoke(app, args, input="n\n")
    assert out.exit_code == 1 and "Nothing was removed." in out.output and files(vault) == before
    out = CliRunner().invoke(app, args, input="y\n")
    assert out.exit_code == 0 and not (vault / SAM).exists()


# ----- somebody else's name ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "said",
    [
        "Sam Rivera-Lopez", "Sam Rivera Lopez came", "SAM RIVERA LOPEZ", "sam-rivera-lopez.md", "sam_rivera_lopez",
        "Sam%20Rivera%20Lopez", "sam.rivera.lopez@example.org", "met Anna Sam Rivera", "Anna-Sam Rivera",
        "anna.sam.rivera@example.org", "Attendees: Alex Rivera, Sam Lee", "Rivera, Sam Lee", "team: [Rivera, Sam]",
        "- Rivera, Sam, Priya", "Kim, Sam\nRivera, Alex",
        "Sam Rivera de la Cruz", "Sam Rivera von Berg", "Sam Rivera y Lopez", "Sam Rivera O'Neil",
        "Sam Rivera d’Angelo",
        "we met Sam Rivera\nLopez there", "x" * 90 + " Rivera, Sam",
    ],
)  # fmt: skip
def test_words_that_may_be_a_longer_name_or_two_people_are_only_possible(said: str) -> None:
    sure, maybe = finder("Sam Rivera").find(said)
    assert not sure and maybe and not finder("Sam Rivera").holds(said.encode())


@pytest.mark.parametrize(
    "said",
    [
        "Ask Sam Rivera about it", "Sam Rivera PM", "2026-10-01-sam-rivera-1-1.md", "call-with-sam-rivera.md",
        "Alex Rivera, Sam Rivera", "| Rivera, Sam | PM |", "- [ ] Rivera, Sam: call", "Met Sam Rivera Monday",
        "Sam Rivera, Priya Shah", "Sam Rivera\nLopez",
        "Sam Rivera de nuevo", "Sam Rivera i think", "x" * 90 + "\n- Rivera, Sam",
        "we ask Sam Rivera\nabout it",
        "we met Sam Rivera\nMonday at noon", "- Sam Rivera\n- Priya Shah", "- Sam Rivera\nDesigner at Acme",
    ],
)  # fmt: skip
def test_words_beside_a_name_that_arent_part_of_it(said: str) -> None:
    assert len(finder("Sam Rivera").sure(said)) == 1


def test_one_very_long_line_doesnt_take_long() -> None:
    f = finder("Sam Rivera", possible=("Sam", "Rivera"))
    started = time.process_time()
    f.find("Sam Rivera Lopez, Rivera, Sam, " * 6_000)  # took over 20 s when each hit looked at the whole line
    assert time.process_time() - started < 8


@pytest.mark.parametrize("called", ["Sam Rivera-Lopez", "Sam Rivera Lopez", "Sam Rivera Will"])
def test_another_note_with_a_longer_name_is_left_alone(vault: Path, called: str) -> None:
    stem = called.lower().replace(" ", "-")
    lopez, fund, note = f"{KB}people/{stem}.md", f"{KB}projects/sam-rivera-fund.md", f"{KB}topics/m.md"
    theirs = {
        lopez: f"---\nname: {called}\ntype: person\n---\n\n# {called}\n",
        fund: "---\nname: Sam Rivera Fund\ntype: project\n---\n\n# Sam Rivera Fund\n",
        note: f"[[{stem}]], [[{called}|x]], {called.lower()} and [[Sam Rivera Fund]]. Alex Rivera, Sam Lee.\n",
    }
    put(vault, theirs)
    out = remove(vault)
    assert {rel: text(vault, rel) for rel in theirs} == theirs
    assert {lopez, fund, note} <= {f.path for f in out.possible} and not out.sure
    assert f"{lopez}: the file's name, lines 2, 6" in "\n".join(out.lines())


def test_the_owner_can_say_that_a_longer_name_is_theirs(vault: Path) -> None:
    put(vault, {f"{KB}x.md": "Sam Rivera Lopez and Sam Rivera Kahn\n"})
    remove(vault, "Sam Rivera", "Sam Rivera Lopez")
    assert text(vault, f"{KB}x.md") == f"{GONE} and Sam Rivera Kahn\n"
    remove(vault, "Sam Rivera", "Sam Rivera")
    assert text(vault, f"{KB}x.md") == f"{GONE} and {GONE} Kahn\n"


def test_only_an_address_that_is_said_to_be_theirs_goes(vault: Path) -> None:
    head = (
        "manager: pat@example.org\nteam: design@example.org\nlocation: WASHINGTON\n"
        "contact:\n  work email: rivera.s@example.org\nslack_id: UABCDEFGHI\n"
    )
    body = "pat@example.org design@example.org boss@example.org Washington u0samsam12 rivera.s@example.org UABCDEFGHI\n"
    put(
        vault,
        {
            SAM: SEED[SAM].replace("slack: ", f"{head}slack: "),
            PEOPLE: "| Name | Role | E-mail |\n|---|---|---|\n"
            "| Sam Rivera | reports to boss@example.org | sr@example.org |\n\n"
            "- Sam Rivera\n  - Email: sr2@example.org\n  - Boss: boss@example.org\n\n"
            "## Sam Rivera\n\nEmail: sr3@example.org\n\n### Alex Kim\n\nEmail: alex@example.org\n",
            f"{KB}x.md": body,
        },
    )
    person = report(vault).person
    assert set(person.exact) == {
        "sam@example.org", "U0SAMSAM12", "rivera.s@example.org", "UABCDEFGHI", "sr@example.org", "sr2@example.org",
        "sr3@example.org",
    }  # fmt: skip
    assert {"pat@example.org", "design@example.org", "boss@example.org", "alex@example.org"} <= set(person.possible)
    remove(vault)
    kept = "pat@example.org design@example.org boss@example.org Washington u0samsam12"
    assert text(vault, f"{KB}x.md") == f"{kept} {GONE} {GONE}\n"


def test_a_names_words_as_one_count_only_as_a_handle(vault: Path) -> None:
    said = "Ask Maxwell. maxwell MAXWELL MaxWell @maxwell https://x.example.org/maxwell maxwell@example.org"
    f = nt.Finder(nt.Person("Max Well", None, ("Max Well",), joined=("MaxWell",)))
    sure, maybe = f.find(said)
    assert [said[h.start : h.end] for h in sure] == ["MaxWell", "maxwell", "maxwell", "maxwell@example.org"]
    assert [said[h.start : h.end] for h in maybe] == ["Maxwell", "maxwell", "MAXWELL"]


def test_a_relationship_to_someone_else_stays(vault: Path) -> None:
    put(vault, {f"{KB}x.md": "---\nrelationships:\n  - {type: met, target: Priya Shah, who: Sam Rivera}\n---\n"})
    remove(vault)
    assert _properties(text(vault, f"{KB}x.md"))["relationships"] == [
        {"type": "met", "target": "Priya Shah", "who": "name removed"}
    ]


def test_a_name_with_another_languages_ending_is_possible(vault: Path) -> None:
    f = nt.Finder(nt.Person("Petr Novák", None, ("Petr Novák",), possible=("Petr", "Novák")))
    for said, found in (("s Petrem Novákem", 2), ("Petra Nováka", 2), ("petrem", 0), ("Petrograd Novakov", 0)):
        sure, maybe = f.find(said)
        assert (len(sure), len(maybe)) == (0, found), said
    put(vault, {f"{KB}x.md": "Se Samem Riverou. Same river.\n"})
    assert f"{KB}x.md" in {t.path for t in report(vault).possible}


def test_other_encodings_and_what_isnt_searched_are_said(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (vault / "u16.txt").write_bytes("x\nSam Rivera".encode("utf-16"))
    (vault / "u16-none.txt").write_bytes("nobody".encode("utf-16"))
    (vault / "a.bz2").write_bytes(b"BZh\0zz")
    (vault / "b.dat").write_bytes(b"\xff\xfa\xfb")
    (vault / "mail.eml").write_text("Subject: =?utf-8?B?U2FtIFJpdmVyYQ==?=\n")
    (vault / "node_modules").mkdir()
    (vault / "sub/.git").mkdir(parents=True)
    git(vault, "branch", "sam-rivera-notes")
    out = report(vault)
    assert next(f for f in out.files if f.path == "u16.txt").in_bytes
    assert out.blind.opaque == ["a.bz2", "b.dat", "mail.eml"] and out.blind.folders == ["node_modules", "sub/.git"]
    said = "\n".join(remove(vault).lines())
    assert "refs/heads/sam-rivera-notes" in said and "2 folders not searched" in said
    assert "~/Library/Caches/Scout" in said and "doesn't recognise nicknames" in said
    (vault / "u16.txt").unlink()
    assert "No file that could be read names them now." in report(vault).lines()

    monkeypatch.setattr(nt, "MAX_TEXT_BYTES", 5)
    (vault / "u16.txt").write_bytes("Sam Rivera".encode("utf-16"))
    (vault / "big.pdf").write_bytes(b"%PDF nothing")
    out = report(vault)
    assert "big.pdf" in out.blind.opaque and any(f.path == "u16.txt" and f.in_bytes for f in out.files)
    assert finder("René Lee").holds("René Lee".encode("latin-1"))


# ----- the paths that seldom run ----------------------------------------------------------------


def test_names_that_say_too_little_are_refused(vault: Path) -> None:
    for asked, also in (("-", ()), ("Sam Rivera", ("x",))):
        with pytest.raises(Refused) as e:
            report(vault, asked, *also)
        assert e.value.code == "bad_name"


def test_a_note_can_be_found_by_an_address_or_have_a_one_word_name(vault: Path) -> None:
    put(
        vault, {f"{KB}people/cher.md": "---\nname: Cher\naliases: [cher@example.org]\n---\n", f"{KB}x.md": "[[cher]]\n"}
    )
    person = report(vault, "Cher").person
    assert person.possible == ("Cher",) and set(person.exact) == {"cher@example.org", "people/cher"}
    remove(vault, "cher@example.org")
    assert text(vault, f"{KB}x.md") == f"{GONE}\n" and not (vault / f"{KB}people/cher.md").exists()


def test_only_the_owner_and_only_a_vault(vault: Path) -> None:
    with pytest.raises(RepoSyncError) as e:
        kf.report(vault, "Sam Rivera", reader="guest", env={})
    assert e.value.code == "not_the_owner"
    with pytest.raises(RepoSyncError) as e:
        kf.report(vault / KB, "Sam Rivera", env={})
    assert e.value.code == "git_unreadable"


def test_a_merge_in_progress_is_refused(vault: Path) -> None:
    shown = report(vault).removal
    assert shown is not None
    git(vault, "checkout", "-q", "--detach")
    with pytest.raises(RepoSyncError) as e:
        kf.apply(vault, "Sam Rivera", confirm=shown.code, env={})
    assert e.value.code == "git_busy" and (vault / SAM).exists()


def test_proposals_the_shared_text_guard_and_other_encodings_are_left(vault: Path) -> None:
    inbox, guard, latin = ".scout-inbox/grok/a.md", ".scout-cache/shared-reads/a.json", f"{KB}latin.txt"
    put(vault, {inbox: "Sam Rivera\n"})
    (vault / ".scout-cache/shared-reads").mkdir(parents=True)
    (vault / guard).write_text("Sam Rivera\n")
    (vault / latin).write_bytes(b"caf\xe9 Sam Rivera\n")
    commit(vault, "latin", [latin])
    out = remove(vault)
    assert out.removal is not None
    assert out.removal.left == {inbox: "inbox", guard: "guard", latin: "not-text"}
    said = "\n".join([*out.removal.summary(), *out.lines()])
    assert "Left as they are, for you to look at:" in said and f"{latin}: not a text file" in said


def test_a_picture_named_after_them_is_renamed_and_kept_whole(vault: Path) -> None:
    for name, data in (("sam-rivera.png", b"\x89PNG\0\xff"), ("sam-rivera.bin", b"a\0b")):
        (vault / KB / name).write_bytes(data)
        commit(vault, name, [KB + name])
    remove(vault)
    assert (vault / KB / "name-removed.png").read_bytes() == b"\x89PNG\0\xff"
    assert (vault / KB / "name-removed.bin").read_bytes() == b"a\0b"


def test_a_note_of_theirs_that_cant_be_deleted_stops_the_removal(vault: Path) -> None:
    rel = f"{KB}people/kim-novak.md"
    (vault / rel).write_text("---\nname: Kim Novak\n---\n")
    out = report(vault, "Kim Novak")
    assert out.refused is not None and out.refused.code == "not_movable"
    assert "A removal isn't possible yet" in kf.next_step(out)[0]


def test_a_new_name_the_vault_ignores_is_refused(vault: Path) -> None:
    put(vault, {".gitignore": f"{SEED['.gitignore']}*name-removed*\n"})
    out = report(vault)
    assert out.refused is not None and out.refused.code == "ignored"


def test_what_couldnt_be_read_or_is_very_large_is_said(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put(vault, {f"{KB}big.md": "Sam Rivera\n" + "x" * 3000 + "\n"})
    put(vault, {f"{KB}big.md": None})
    (vault / ".scout-logs/big.log").write_text("x" * 3000 + "\nSam Rivera\n")
    (vault / ".scout-logs/big2.log").write_text("x" * 3000)
    (vault / ".scout-logs/shut.log").write_text("x")
    monkeypatch.setattr(nt, "MAX_TEXT_BYTES", 2000)
    monkeypatch.setattr(nt, "MAX_OLD_BYTES", 2000)
    real = Path.read_bytes

    def read(path: Path) -> bytes:
        if path.name == "shut.log":
            raise PermissionError("shut")
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    out = report(vault)
    said = "\n".join(out.lines())
    assert ".scout-logs/big.log: not a text file" in said and "big2.log" not in said
    assert "1 file couldn't be read:\n  .scout-logs/shut.log" in said
    assert "1 very large old file in the history was not searched." in said


def test_a_history_git_cant_list_is_said(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nt, "objects_of", lambda *_a: None)
    out = report(vault)
    assert not out.history.readable and "The vault's history couldn't be read" in "\n".join(out.stays())


def test_the_words_about_every_kind_of_copy(vault: Path, home: Path) -> None:
    out = report(vault)
    out.copies = [
        nt.Copy("remote", "origin", "x"),
        nt.Copy("remote", "clean", "x", []),
        nt.Copy("agnes", "Agnes", "y", [SAM], 2),
        nt.Copy("agent", "grok", "z", [SAM], 1),
    ]
    out.shared = {"person:kim@example.org": [f"{n}.md" for n in range(30)]}
    out.records = (home, 2)
    said = "\n".join(out.stays())
    assert "The git remote origin (x) may name them: this computer has no record" in said
    assert "The git remote clean (x) doesn't name them." in said
    assert "Your repository on Agnes (y): 1 file there now, 2 older versions in its history." in said
    assert "scoutctl delegate link grok --remote <url> --replace-remote" in said
    assert "19.md and more" in said and f"2 files in {home}" in said


def test_nobody_by_that_name(vault: Path) -> None:
    out = report(vault, "Kim Novak")
    assert not out.found and "No file names them now." in out.lines()
    assert kf.next_step(out) == ["Nothing was changed, and nothing here can be removed."]


def test_a_save_script_that_fails_is_a_plain_refusal(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.action_items import retitle

    def fails(*_a: object, **_k: object) -> str:
        raise retitle.RetitleError("hook said no")

    monkeypatch.undo()
    monkeypatch.setattr(retitle, "git_safe_commit", fails)
    with pytest.raises(RepoSyncError) as e:
        kf._commit(vault, "m", [])
    assert e.value.code == "commit_failed" and "hook said no" in e.value.message


def test_logs_named_after_them_and_a_broken_one(vault: Path) -> None:
    put(vault, {".gitignore": f"{SEED['.gitignore']}{KB}local/\n"})
    (vault / f"{KB}local").mkdir()
    (vault / ".scout-logs/sam-rivera.log").write_text("Sam Rivera\n")
    (vault / f"{KB}local/bad.md").write_text("---\na: [Sam Rivera\n---\n")
    out = remove(vault)
    assert out.removal is not None and out.removal.left == {f"{KB}local/bad.md": "properties"}
    assert text(vault, ".scout-logs/name-removed.log") == f"{GONE}\n"
    assert not (vault / ".scout-logs/sam-rivera.log").exists()


def test_indexes_that_cant_be_deleted_are_said(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    owner_folder.open_owner_folder(NOTE_INDEX_NAME)
    views = vault / ".git/scout-delegate-views"
    views.mkdir()
    (views / "note.txt").write_text("x")

    def shut(_name: str) -> tuple[int, Path]:
        raise PermissionError("shut")

    monkeypatch.setattr(owner_folder, "open_owner_folder", shut)
    out = remove(vault)
    assert out.removal is not None and "couldn't be deleted" in out.removal.notices[-1]


def test_a_file_with_a_second_name_on_disk_is_left(vault: Path) -> None:
    rel = f"{KB}x.md"
    put(vault, {rel: "Sam Rivera\n"})
    (vault.parent / "second.md").hardlink_to(vault / rel)
    out = remove(vault)
    assert out.removal is not None and out.removal.left == {rel: "protected"}


def test_a_path_in_the_properties_or_in_plain_text_loses_the_name(vault: Path) -> None:
    put(
        vault,
        {
            f"{KB}x.md": f'---\nsource: {SAM}\nabout: "[t](people/sam-rivera.md)"\n---\n\n`{SAM}` '
            "[a [b]](people/sam-rivera.md)\n",
            f"{KB}y.md": "---\nSam Rivera: lead\nknows:\n  - x: 1\n  - Sam Rivera\n---\n",
        },
    )
    remove(vault)
    for rel in (f"{KB}x.md", f"{KB}y.md"):
        assert "rivera" not in text(vault, rel).lower()
        _properties(text(vault, rel))


def test_who_reads_the_notes_couldnt_be_checked(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fails(*_a: object) -> dict[str, list[str]]:
        raise OSError("shut")

    monkeypatch.setattr(nt, "shared_with", fails)
    assert "Couldn't check who the notes are shared with: shut" in report(vault).stays()


# ----- many small vaults -------------------------------------------------------------------------

_BITS = (
    "Sam Rivera", "[[sam-rivera]]", "[[Sam Rivera|Sam]]", "[[people/sam-rivera\\|the lead]]", "![[sam-rivera]]",
    "**Sam** Rivera", "[Sam](../people/sam-rivera.md)", "[x](../people/sam-rivera.md#a)", "`sam-rivera`", "[[t0]]",
    "[[2026-sam-rivera-call]]", "sam@example.org", "Sam", "- [ ] ask Sam Rivera", "| Sam Rivera | [[t1]] |", "\n", "\n",
    "%%privacy:allow sam-rivera%% ok", "# Sam Rivera", "Rivera, Sam", "```\nSam Rivera\n```", "a long line", "é — ü",
    "[[Sam]]", *(_OTHERS := ("[[sam-rivera-lopez]]", "Sam Rivera-Lopez", "Attendees: Alex Rivera, Sam Lee;")),
)  # fmt: skip
_FIELDS = (
    "attendees: [Sam Rivera, Priya]", "owner: Sam Rivera", 'owner: "[[sam-rivera]]"', "about: Sam Rivera's plan  # x",
    "people:\n  - Sam Rivera\n  - Priya", "people:\n- '[[sam-rivera|Sam]]'",
    "relationships:\n  - type: knows\n    target: sam-rivera",
    "tags: [x]", "aliases: [Sam Rivera talk]",
)  # fmt: skip


@pytest.mark.parametrize("seed", range(16))
def test_random_vaults(vault: Path, seed: int) -> None:
    rng = random.Random(seed)
    seeded: dict[str, str | None] = {}
    for n in range(8):
        name = f"{KB}topics/{'2026-sam-rivera-call' if n == 7 else f't{n}'}.md"
        fields = {f.split(":")[0]: f for f in rng.sample(_FIELDS, 3)}
        head = "---\n" + "\n".join(fields.values()) + "\n---\n" if rng.random() < 0.7 else ""
        body = " ".join(rng.choice(_BITS) for _ in range(16)) + "\n"
        seeded[name] = (head + body).replace("\n", rng.choice(["\n", "\r\n"]))
    seeded[f"{KB}people/sam-rivera-lopez.md"] = "---\nname: Sam Rivera-Lopez\ntype: person\n---\n"
    put(vault, seeded)
    before = files(vault)
    unclear = {f.path.replace("sam-rivera-call", "name-removed-call") for f in report(vault).possible}
    out = remove(vault)
    for other in _OTHERS:
        assert sum(d.count(other.encode()) for d in files(vault).values()) == sum(
            d.count(other.encode()) for d in before.values()
        )
    assert out.removal is not None and not out.removal.left
    # a mention that was unclear beside another one can be clear once that one is gone; it is listed, not lost
    assert {f.path for f in out.sure} <= unclear
    index = NameIndex.of({rel: data.decode() for rel, data in files(vault).items()})
    for rel, data in files(vault).items():
        if rel.endswith(".md"):
            _properties(data.decode().replace("\r\n", "\n"))
            for _s, _e, target in links(data.decode()):
                assert index.one(target) is not None, (rel, target)
    git(vault, "-c", "commit.gpgsign=false", "revert", "--no-edit", str(out.removal.commit))
    assert files(vault) == before


# ----- what would bring the name back ------------------------------------------------------------


def _undone(vault: Path, rel: str, now: str, reason: str) -> None:
    from scout.kb import undo as ku

    sha = put(vault, {rel: now}, "work: x")
    assert ku.undo(vault, [sha], env={}, reason=reason, commit=commit).commit


def _told(vault: Path) -> list[tuple[str, str | None, str | None]]:
    from scout.kb import undone

    return [(r.path, r.reason, r.diff) for r in undone.undone(vault, "autonomous")]


def test_runs_are_no_longer_told_what_an_undone_change_said_about_them(vault: Path) -> None:
    note, other = f"{KB}topics/one.md", f"{KB}topics/two.md"
    put(vault, {note: "# One\n\nA.\n", other: "# Two\n\nB.\n"})
    _undone(vault, note, "# One\n\nA.\n\nSam Rivera is ill.\n", "not ours to keep")
    _undone(vault, other, "# Two\n\nB.\n\nMore.\n", "not true")
    _undone(vault, f"{KB}topics/three.md", "# Three\n\nSam Rivera again.\n", "no such topic")
    assert len(_told(vault)) == 3
    out = remove(vault)
    assert out.removal is not None and any(n.startswith("2 changes you undid") for n in out.removal.notices)
    assert git(vault, "status", "--porcelain") == ""
    told = _told(vault)
    assert (note, None, None) in told and len(told) == 2  # the added note is gone, and its path may name them
    assert [reason for path, reason, _diff in told if path == other] == ["not true"]
    assert "Sam" not in "".join(p.read_text() for p in (vault / ".scout-state/hidden-undos").iterdir())


def test_an_undone_change_alone_can_be_hidden(vault: Path) -> None:
    note = f"{KB}topics/one.md"
    put(vault, {note: "# One\n\nA.\n"})
    _undone(vault, note, "# One\n\nA.\n\nPat Doe is ill.\n", "Pat Doe asked")
    found = report(vault, "Pat Doe")
    assert found.removal is not None and found.removal.any and not found.removal.files
    remove(vault, "Pat Doe")
    assert _told(vault) == [(note, None, None)]
    assert "Pat" not in git(vault, "log", "-1", "--format=%B")


def test_the_list_of_hidden_changes_when_the_vault_ignores_it_or_it_cant_be_read(vault: Path) -> None:
    from scout.kb import undone

    note = f"{KB}topics/one.md"
    put(vault, {note: "# One\n\nA.\n", ".gitignore": ".scout-logs/\n.scout-cache/\n.scout-state/hidden-undos/\n"})
    _undone(vault, note, "# One\n\nA.\n\nSam Rivera is ill.\n", "x")
    remove(vault)
    assert _told(vault) == [(note, None, None)]
    (listed,) = (vault / undone.HIDDEN).iterdir()
    listed.write_text("{}")
    with pytest.raises(undone.Unreadable, match="git checkout"):
        _told(vault)
    remove(vault)  # written again as it should be, and no other removal reads it
    assert _told(vault) == [(note, None, None)]


def test_one_removal_can_be_taken_back_after_another(vault: Path, tmp_path: Path) -> None:
    from scout.kb import import_notes as im

    folder = tmp_path / "Notes"
    folder.mkdir()
    for name in ("Pat Doe", "Kim Frost"):
        (folder / f"{name}.md").write_text(f"# {name}\n")
    im.apply(im.plan_import(vault, folder), env={}, commit=commit)
    put(vault, {f"{KB}topics/one.md": "# One\n", f"{KB}topics/two.md": "# Two\n"})
    _undone(vault, f"{KB}topics/one.md", "# One\n\nMore.\n", "Pat Doe asked")
    _undone(vault, f"{KB}topics/two.md", "# Two\n\nMore.\n", "Kim Frost asked")
    remove(vault, "Pat Doe")
    first = git(vault, "rev-parse", "HEAD").strip()
    remove(vault, "Kim Frost")
    assert not im.plan_import(vault, folder).writes
    git(vault, "-c", "commit.gpgsign=false", "revert", "--no-edit", first)
    assert (vault / f"{KB}personal/imported/notes/Pat Doe.md").is_file()
    assert {reason for _path, reason, _diff in _told(vault)} == {"Pat Doe asked", None}
    plan = im.plan_import(vault, folder)
    assert not plan.writes and plan.left_out[im._FORGOTTEN] == ["Kim Frost.md"]


def _delta(vault: Path) -> str:
    from scout.kb.delta import cmd_delta

    return "\n".join(cmd_delta(vault, "autonomous", "3d", True).lines)


def test_runs_dont_see_the_removed_lines_as_a_recent_change(vault: Path) -> None:
    from scout.kb import undone

    ill, other, moved = f"{KB}topics/ill.md", f"{KB}topics/other.md", f"{KB}topics/Trip with Sam Rivera.md"
    put(vault, {ill: "# Ill\n\nSam Rivera is in hospital.\n", moved: "# Trip\n\nTo the lake.\n"}, "work: x")
    put(vault, {ill: "# Ill\n\nSam Rivera is home.\n", other: "# Other\n\nPlain words.\n"}, "work: y")
    assert "in hospital" in _delta(vault)
    out = remove(vault)
    assert out.removal is not None and any("kb delta --diff" in n for n in out.removal.notices)
    shown = _delta(vault)
    assert "in hospital" not in shown and "is home" not in shown and "+Plain words." in shown
    assert f"({ill}: changes left out" in shown
    put(vault, {ill: text(vault, ill) + "\nLater words.\n"}, "work: z")
    assert "+Later words." in _delta(vault)
    assert not report(vault, "Sam Rivera").removal.any  # type: ignore[union-attr]
    (listed,) = (vault / undone.HIDDEN).iterdir()
    listed.write_text("{}")
    assert "Plain words" not in _delta(vault) and "can't be read" in _delta(vault)


def test_a_name_a_run_took_out_already_can_still_be_kept_from_runs(vault: Path) -> None:
    note = f"{KB}topics/ill.md"
    put(vault, {note: "# Ill\n\nPat Doe is in hospital.\n"}, "work: x")
    put(vault, {note: "# Ill\n"}, "work: y")
    remove(vault, "Pat Doe")
    assert "hospital" not in _delta(vault)
    with pytest.raises(Refused):
        remove(vault, "Pat Doe")


def test_two_people_in_one_undone_change_are_hidden_apart(vault: Path) -> None:
    note = f"{KB}topics/one.md"
    put(vault, {note: "# One\n"})
    _undone(vault, note, "# One\n\nMore.\n", "Pat Doe and Kim Frost asked")
    remove(vault, "Pat Doe")
    first = git(vault, "rev-parse", "HEAD").strip()
    remove(vault, "Kim Frost")
    git(vault, "-c", "commit.gpgsign=false", "revert", "--no-edit", first)
    assert _told(vault) == [(note, None, None)]


def test_a_hidden_reason_is_not_taken_over_by_a_later_undo(vault: Path) -> None:
    from scout.kb import undo as u

    note = f"{KB}topics/one.md"
    put(vault, {note: "# One\n\nA.\n"})
    _undone(vault, note, "# One\n\nA.\n\nMore.\n", "Pat Doe asked me")
    of = git(vault, "rev-parse", "HEAD").strip()
    back = u.Trailers(u.PUT_BACK, (of,), None)
    assert u._first_reason(vault, [back]) == "Pat Doe asked me"
    remove(vault, "Pat Doe")
    assert u._first_reason(vault, [back]) is None


def test_a_vault_that_ignores_dot_files_can_forget_an_imported_person(vault: Path, tmp_path: Path) -> None:
    from scout.kb import import_notes as im

    folder = tmp_path / "Notes"
    folder.mkdir()
    (folder / "Pat Doe.md").write_text("# Pat Doe\n")
    im.apply(im.plan_import(vault, folder), env={}, commit=commit)
    put(vault, {".gitignore": ".*\n!.gitignore\n"})
    out = remove(vault, "Pat Doe")
    assert out.removal is not None and any(".gitignore covers" in n for n in out.removal.notices)
    assert not im.plan_import(vault, folder).writes


def test_an_import_does_not_bring_them_back(vault: Path, tmp_path: Path) -> None:
    from scout.kb import import_notes as im

    folder, into = tmp_path / "Notes", f"{KB}personal/imported/notes/"
    folder.mkdir()
    for name, said in {
        "Pat Doe": "# Pat Doe\n",
        "Lunch with Pat Doe": "# Lunch\n\nPat Doe paid.\n",
        "Garden": "# Garden\n\nWith Pat Doe. ![[Pat Doe.png]]\n",
    }.items():
        (folder / f"{name}.md").write_text(said)
    (folder / "Pat Doe.png").write_bytes(b"\x89PNG\0")
    im.apply(im.plan_import(vault, folder), env={}, commit=commit)
    out = remove(vault, "Pat Doe")
    assert out.removal is not None and any("The folder you imported" in n for n in out.removal.notices)
    plan = im.plan_import(vault, folder)
    assert not plan.writes and plan.edited == [f"{into}Garden.md"]
    assert sorted(plan.left_out[im._FORGOTTEN]) == ["Lunch with Pat Doe.md", "Pat Doe.md", "Pat Doe.png"]
    assert any("--include" in line for line in im.lines(plan)) and not plan.left_attachments
    assert "Pat" not in "".join(p.read_text() for p in (vault / im.FORGOTTEN).iterdir())
    assert [w.source for w in im.plan_import(vault, folder, include=["Pat Doe.md"]).new] == ["Pat Doe.md"]
    assert [w.source for w in im.plan_import(vault, folder, include=["Pat Doe.*"]).attachments] == ["Pat Doe.png"]


def test_a_name_written_without_a_space_is_the_first_one_offered(vault: Path) -> None:
    put(vault, {f"{KB}people/tanaka.md": "---\nname: 田中 太郎\ntype: person\n---\n\n# 田中 太郎\n"})
    put(vault, {f"{KB}topics/one.md": "田中太郎さんと会議。\n"})
    found = report(vault, "田中 太郎")
    assert found.person.possible[0] == "田中太郎"
    remove(vault, "田中 太郎", "田中太郎")
    assert text(vault, f"{KB}topics/one.md") == f"{GONE}さんと会議。\n"


def test_the_ending_an_import_gives_a_file_is_not_a_second_surname() -> None:
    who = finder("Sam Rivera")
    assert who.sure("Sam Rivera-ab12cd34.md") and who.sure("Sam Rivera-12345678.png")
    assert not who.sure("Sam Rivera-Badeface.md") and not who.sure("Sam Rivera-Lopez.md")
