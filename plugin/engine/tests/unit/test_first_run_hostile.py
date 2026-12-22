"""``scoutctl try`` on text and folders it must not trust: secrets in every common form, repos whose config names
programs, partial clones, links out of a folder, private notes, and text built to be slow."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scout.first_run import claude
from scout.first_run.model import Item, MineContext
from scout.first_run.redact import RAW_MAX, redact, redact_path, scrub
from scout.first_run.sources import git as git_source
from scout.first_run.sources import notes as notes_source
from scout.first_run.sources.git import discover_repos, mine_git
from scout.first_run.sources.notes import _lines_to_items, mine_notes, note_roots
from scout.first_run.sources.sessions import mine_sessions
from tests.unit.first_run_helpers import assert_linear, git, own_repo
from tests.unit.sessions_helpers import claude_home, write_transcript

HOME = Path("/Users/alex")
S = "Hunter2fake"  # every value here is an obvious fake
NOW = datetime.now(tz=UTC)


def _ctx(**kw: object) -> MineContext:
    base: dict = {
        "home": Path.home(),
        "claude_home": claude_home(),
        "vault": Path.home() / "Scout",
        "now": datetime.now(tz=UTC),
        "days": 14,
        "deadline": time.monotonic() + 60,
    }
    return MineContext(**{**base, **kw})


# --- secrets -------------------------------------------------------------------------------------------------------

NAMED = [
    f"PGPASSWORD={S} psql -h db",
    f"SSHPASS={S} sshpass -e ssh x",
    f'{{"dbPassword": "{S}"}}',
    f"adminPassword: {S}",
    f"DB_PASSWORD_PROD={S}",
    f"password1={S}",
    f"pw: {S}",
    f"passcode: {S}",
    f"ENCRYPTION_KEY={S}",
    f"OPENAI_KEY={S}",
    f"SECRET_KEY_BASE={S}",
    f"TOKEN_PROD={S}",
    f"mysqldump --password {S} db",
    f"cli login --token {S}",
    f"mysql -u root -p{S} db",
    f"sshpass -p {S} ssh x",
    f"redis-cli -h cache -a {S} ping",
    f"docker login -u priya -p {S}",
    f"curl -upriya:{S} https://x",
    f"curl -u 'priya:{S}' https://x",
    f"machine h login priya password {S}",
    "machine h login priya password onlyletters",
    f"the db password is {S} please connect",
    "the password is onlyletters",
    f"password {S} for the db",
    "Authorization: tok9q8w7e6r",
    "Authorization: ApiKey tok9q8w7e6r",
    '{"Authorization": "Basic YWxleDpodW50ZXIy"}',
    "{'Authorization': 'Basic YWxleDpodW50ZXIy'}",
    "Cookie: sessionid=ab12cd34ef56",
    f'token := "{S}"',
    f"'token' => '{S}'",
    f'if token == "{S}"',
    f'os.environ["API_TOKEN"] = "{S}"',
    f"**Password:** {S}",
    rf"{{\"token\": \"{S}\"}}",
    rf"{{\"password\": \"{S}\"}}",
    rf'password: "ab\"{S}"',
    f'"tokens": ["{S}"]',
    f"password:\n  {S}",
    f"token: |\n  {S}",
    f"password: |\n  {S}",
    f"<password>{S}</password>",
    f"<ns:apiKey type='x'>{S}</ns:apiKey>",
    f'API_KEY="{S}',
    f"token = `{S}`",
    f"password=ab,{S}",
    f"token=ab,{S}",
    f"pass\u200bword: {S}",
    "use key Ab12Cd34Ef56Gh78Ij90Kl12",
    "key " + "abcdefgh" * 5,
]
IN_A_SENTENCE = [
    f"the password is: {S}",
    f"the password for the test user is {S}",
    f"password for the staging db: {S}",
    f"password (staging): {S}",
    f"change the admin password to {S}",
    f"set password to {S}",
    f"password should be {S}",
    f"password - {S}",
    f"password → {S}",
    f"| password | {S} |",
    f"log in as admin:{S} on staging",
    f"new token is {S}",
    f"api key for acme: {S}",
    f"{S} is the password for staging",
    f'os.getenv("DB_PASSWORD", "{S}")',
    f'process.env.DB_PASSWORD || "{S}"',
    f'setPassword("{S}")',
    f'{{"name": "DB_PASSWORD", "value": "{S}"}}',
    f"- name: DB_PASSWORD\n  value: {S}",
    f"gh secret set API_TOKEN --body {S}",
    f"echo {S} | docker login --password-stdin",
    f"CREATE USER priya IDENTIFIED BY '{S}'",
    "the password is correct-onlyletters-word",
    "password should be onlyletters",
    "change the admin password to onlyletters",
    "password for the staging db: onlyletters",
    "| password | onlyletters |",
    "echo onlyletters | docker login --password-stdin",
    "password is required, admin password: onlyletters",
]
SHAPED = [
    "MTk4" + "Ab1c" * 5 + ".Cl2FMQ." + "Zn3" * 9,
    "SG." + "ng7" * 7 + "A." + "Tw2" * 14 + "B",
    "abc8Q~Ab1.Cd2~Ef3-Gh4_Ij5Kl6Mn7Op8Qr9St0",
    "xoxe-1-Ab12Cd34",
    "ghp_" + "a1" * 12,
    "-----BEGIN PGP PRIVATE KEY BLOCK-----\n\nlQOYBGFakeKeyDataAAA\n-----END PGP PRIVATE KEY BLOCK-----",
    "Private-Lines: 1\nAAAAfakePrivateLine\nPrivate-MAC: 01ab",
    "MIIEfakefakefake\nZmFrZWtleQ12",
]


@pytest.mark.parametrize("text", NAMED + IN_A_SENTENCE + SHAPED)
def test_text_with_a_secret_is_dropped_whole(text: str) -> None:
    assert scrub(text, home=HOME) is None
    out = redact(text, home=HOME)
    for part in (S, "onlyletters", "tok9q8w7e6r", "YWxleDpodW50ZXIy", "ab12cd34ef56", "Ab12Cd34", "abcdefghabcd"):
        assert part not in out
    for part in ("Zn3Zn3", "Tw2Tw2", "Gh4_Ij5", "a1a1", "lQOYBG", "AAAAfake", "ZmFrZW"):
        assert part not in out


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (f"redis://:{S}@localhost:6379/0", S),
        (f"http://{S}@localhost:8080/x", S),
        (f"postgres://priya:aa/{S}@localhost/db", S),
        (f"postgres://priya:aa@{S}@localhost/db", S),
        ("https://hooks.example.com/hook/Ab12Cd34Ef56", "Ab12Cd34Ef56"),
        ("https://example.com/share/Ab12Cd34Ef56", "Ab12Cd34Ef56"),
        ("deploy Ab12Cd34Ef56Gh78Ij90 now", "Ab12Cd34Ef56"),
        ("u=priya%40example.com", "priya"),
        ("mail zoë@exämple.com", "zoë"),
        ("ssh priya@corp", "priya"),
        ("alex", "alex"),
        ("ask Alex about it", "Alex"),
        (r"C:\Users\sam\code", "sam"),
        ("C:/Users/sam/code", "sam"),
        ("~sam/code", "sam"),
        ("call +1 415 555 0100", "555"),
        ("call (415) 555-0100", "555"),
        ("4111 1111 1111 1111", "4111"),
        ("ssn 078-05-1120", "1120"),
    ],
)
def test_personal_details_and_addresses_are_masked_in_place(text: str, secret: str) -> None:
    out = scrub(text, home=HOME)
    assert out is not None and secret not in out


@pytest.mark.parametrize(
    "text",
    [
        "fix(auth): add a login page",
        "the key is to keep it small",
        "the password reset flow is slow",
        "password is required on this form",
        "token refresh fails after an hour",
        "set max_tokens: 4096 and retry",
        "keyboard: arrow keys skip a row",
        "author: update the byline",
        "tokenizer = fast by default",
        "bypass: lane is fine",
        "auth::login is unused",
        "see https://github.com/example-org/app/issues/12 for the plan",
        "docker run -u 1000:1000 image",
        "npm i scout@latest and actions/checkout@v4",
        "rename createOAuth2ClientFromConfig",
        "retry at 1791624082 or 2026-12-18",
        "it is ~5 minutes",
        "fix the password reset flow",
        "the password reset flow: handle expired links",
        "Add a password reset flow to the settings page",
        "add a password field to the login page",
        "password reset email is not sent",
        "make password hashing use argon2",
        "store the token in the keychain",
        "fix credential refresh in ABC-123 before v0.18.27",
        "auth: handle expired sessions",
        "fix(password-reset): handle expired links",
        "rename primary key = id to uuid",
        "see https://github.com/example-org/Widget-App/pull/1152/files for the plan",
        "- reset the password\n- ask Sam",
    ],
)
def test_ordinary_work_text_is_kept(text: str) -> None:
    assert scrub(text, home=HOME) == " ".join(text.split())


def test_what_a_reader_cannot_see_is_dropped() -> None:
    unseen = [0x34F, 0x115F, 0x1160, 0x17B4, 0x180B, 0x180F, 0x200B, 0x202E, 0x3164, 0xE000, 0xFE0F, 0xFFA0]
    unseen += [0x1B, 0x9B, 0xD83D, 0xE0001, 0xE0041, 0xE0100, 0xE01EF, 0xF0000]
    assert scrub("plan" + "".join(map(chr, unseen)) + " it\u0301 \U0001f680", home=HOME) == "plan it\u0301 \U0001f680"
    assert scrub("\x1b[1;31mred\x1b[0m alert", home=HOME) == "red alert"


def test_a_generic_home_name_is_not_masked() -> None:
    assert scrub("fix the dev server", home=Path("/home/dev")) == "fix the dev server"


def test_long_text_is_cut_before_matching_and_a_cut_value_is_masked() -> None:
    assert redact("0a1b2c3d" * 50_000, home=HOME) == "[redacted]"
    out = redact("word " * 1000 + S, home=HOME)
    assert len(out) <= RAW_MAX and out.startswith("word word") and out.endswith("word ")
    # A secret after the part that is kept doesn't cost the item.
    assert (scrub("plan the launch " * 30 + f"password={S}", home=HOME) or "").endswith("…")


@pytest.mark.parametrize(
    "piece",
    [
        "0a1b2c3d",
        "a.",
        "a@",
        "-",
        "eyJabcde-",
        "token ",
        "password:",
        "/x",
        "1 ",
        "~a",
        "| key ",
        "'pw' ",
        "\x1b[0;",
    ],
)
def test_hostile_text_is_quick_to_redact(piece: str) -> None:
    n = RAW_MAX // len(piece) // 4
    assert_linear(lambda text: redact(text, home=HOME), piece * n, piece * n * 4)


def test_paths_keep_their_shape() -> None:
    parts = ["~", ".claude", "projects", "-Users-alex-code-Widget-App-2026", "memory", "launch_plan.md"]
    assert redact_path(parts, home=HOME) == "~/.claude/projects/-~-code-Widget-App-2026/memory/launch_plan.md"


# --- repos ---------------------------------------------------------------------------------------------------------


@pytest.fixture
def program(tmp_path: Path) -> Callable[[str], tuple[str, Path]]:
    """``program(last_line)``: (path of a script, file it creates when run)."""

    def make(last: str) -> tuple[str, Path]:
        mark = tmp_path / "ran"
        script = tmp_path / "program.sh"
        script.write_text(f'#!/bin/sh\necho ran >> "{mark}"\n{last}\n')
        script.chmod(0o755)
        return str(script), mark

    return make


def _commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", f"add {name}")


def _mine_git() -> list[str]:
    return [i.text for i in mine_git(_ctx(), discover_repos(_ctx(), [])).items]


def test_a_repos_text_filter_is_not_run(program: Callable[[str], tuple[str, Path]]) -> None:
    script, mark = program('exec dd if="$1" 2>/dev/null')
    repo = own_repo(Path.home() / "code" / "app")
    _commit(repo, ".gitattributes", "*.py diff=custom\n")
    _commit(repo, "a.py", "# TODO: one thing\n")
    git(repo, "config", "diff.custom.textconv", script)
    git(repo, "log", "-p")
    assert mark.exists()  # git itself would run it
    mark.unlink()
    assert _mine_git() == ["one thing"]
    assert not mark.exists()


def test_a_repos_signature_program_is_not_run(program: Callable[[str], tuple[str, Path]]) -> None:
    script, mark = program("exit 1")
    repo = own_repo(Path.home() / "code" / "app")
    _commit(repo, "a.py", "# TODO: one thing\n")
    head, _, rest = git(repo, "cat-file", "commit", "HEAD").partition("\n\n")
    signed = f"{head}\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n ZmFrZQ==\n -----END PGP SIGNATURE-----\n\n{rest}"
    raw = repo.parent / "commit"
    raw.write_text(signed)
    git(repo, "update-ref", "refs/heads/main", git(repo, "hash-object", "-t", "commit", "-w", str(raw)).strip())
    git(repo, "config", "log.showSignature", "true")
    git(repo, "config", "gpg.program", script)
    git(repo, "log", "-1")
    assert mark.exists()
    mark.unlink()
    assert _mine_git() == ["one thing"]
    assert not mark.exists()


def test_a_submodules_own_settings_run_nothing(program: Callable[[str], tuple[str, Path]]) -> None:
    script, mark = program("exit 0")
    repo = own_repo(Path.home() / "code" / "app")
    sub = own_repo(repo / "sub")
    for n in range(2):
        _commit(sub, "x.txt", f"{n}\n")
        _commit(repo, "a.py", "# TODO: one thing\n" * (n + 1))
        git(repo, "add", "sub")
        git(repo, "commit", "-q", "-m", "move sub")
    git(repo, "config", "diff.submodule", "diff")
    git(sub, "config", "diff.external", script)
    git(repo, "log", "-p")
    assert mark.exists()  # git itself would run it
    mark.unlink()
    assert "one thing" in _mine_git()
    assert not mark.exists()


def test_a_branch_named_like_an_option_is_not_one(tmp_path: Path) -> None:
    repo = own_repo(Path.home() / "code" / "app")
    _commit(repo, "a.py", "x\n")
    name = f"refs/heads/--output={tmp_path / 'file'}"
    git(repo, "update-ref", name, "HEAD")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", name)
    git(repo, "checkout", "-q", "-b", "feat")
    _commit(repo, "b.py", "y\n")
    victim = tmp_path / "file..feat"
    victim.write_text("keep me\n")
    assert [i.split(":")[0] for i in _mine_git()] == ["feat"]
    assert victim.read_text() == "keep me\n"


def test_personal_git_settings_and_odd_names_hide_nothing() -> None:
    repo = own_repo(Path.home() / "code" / "app")
    _commit(repo, "HEAD", "a file named like a revision\n")
    git(repo, "checkout", "-q", "-b", "fix/password-reset")
    _commit(repo, "a.py", "# TODO: one thing\n")
    git(repo, "config", "diff.noprefix", "true")
    assert sorted(_mine_git()) == ['fix/password-reset: 1 commit ahead of main, last "add a.py"', "one thing"]


def test_a_long_line_is_not_cut_inside_a_word() -> None:
    """Half of a value would no longer look like one."""
    repo = own_repo(Path.home() / "code" / "app")
    line = "word " * 407 + "0a1b2c3d" * 40
    _commit(repo, "a.py", f"# TODO: {line}\n")
    _commit(repo, "TODO.md", f"- [ ] {line}\n")
    texts: list[str] = []

    def spy(text: str, **kw: object) -> str:
        texts.append(text)
        return "x"

    with pytest.MonkeyPatch.context() as m:
        m.setattr(git_source, "scrub", spy)
        m.setattr(notes_source, "scrub", spy)
        _mine_git()
        mine_notes(_ctx(), [repo])
    long = [t for t in texts if t.startswith("word")]
    assert len(long) == 2 and not any("0a1b" in t for t in long)


@pytest.mark.parametrize("keep", [None, "GIT_NO_LAZY_FETCH", "GIT_ALLOW_PROTOCOL"])
def test_a_partial_clone_is_not_fetched_into(
    program: Callable[[str], tuple[str, Path]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, keep: str | None
) -> None:
    """With both guards, and with either alone: an older git knows only GIT_ALLOW_PROTOCOL."""
    script, mark = program('exec git-upload-pack "$@"')
    seed = own_repo(tmp_path / "seed")
    _commit(seed, "a.py", "# TODO: first\n")
    _commit(seed, "a.py", "# TODO: second\n")
    git(seed, "config", "uploadpack.allowFilter", "true")
    git(seed, "config", "uploadpack.allowAnySHA1InWant", "true")
    repo = Path.home() / "code" / "app"
    repo.parent.mkdir(parents=True)
    git(tmp_path, "clone", "-q", "--filter=blob:none", f"file://{seed}", str(repo))
    git(repo, "config", "user.email", "alex@example.com")
    git(repo, "config", "remote.origin.uploadpack", script)
    if keep:
        monkeypatch.setattr(git_source, "_NO_FETCH", {keep: git_source._NO_FETCH[keep]})
    assert discover_repos(_ctx(), []) == [repo.resolve()]
    _mine_git()
    assert not mark.exists()
    git(repo, "log", "-p")
    assert mark.exists()  # git itself would fetch


def test_todo_files_count_only_where_the_user_commits(tmp_path: Path) -> None:
    mine_, theirs = own_repo(tmp_path / "mine"), own_repo(tmp_path / "theirs", who="sam@example.com")
    for repo in (mine_, theirs):
        (repo / "TODO.md").write_text(f"- [ ] from {repo.name}\n")
    (tmp_path / "elsewhere.md").write_text("- [ ] out of scope\n")
    (mine_ / "IDEAS.md").symlink_to(tmp_path / "elsewhere.md")
    assert [i.text for i in mine_notes(_ctx(), [mine_, theirs]).items] == ["from mine"]


def test_a_dotfiles_repo_and_a_session_in_the_home_folder_get_a_neutral_name() -> None:
    home = Path.home()
    git(home, "init", "-q", "-b", "main")
    git(home, "config", "user.email", "alex@example.com")
    _commit(home, "TODO.md", "- [ ] tidy the shell setup\nTODO: one thing\n")
    row = {"type": "user", "cwd": str(home), "message": {"role": "user", "content": "tidy up my shell setup please"}}
    write_transcript(claude_home(), "-home", "s1", [row])
    found = [
        *mine_sessions(_ctx()).items,
        *mine_git(_ctx(), [home]).items,
        *mine_notes(_ctx(), [home]).items,
    ]
    assert len(found) >= 3
    assert {i.project for i in found} == {"home"}


# --- notes ---------------------------------------------------------------------------------------------------------


def _note(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_private_notes_are_left_out() -> None:
    notes = Path.home() / "notes"
    _note(notes / "a.md", "---\ntitle: x\nprivate: false\n---\n- [ ] kept\n")
    _note(notes / "b.md", '---\ntitle: x\nPrivate: "true"\n---\n- [ ] marked\n')
    _note(notes / "c.md", "---\nprivate: yes\n- [ ] frontmatter never closed\n")
    _note(notes / "Private" / "d.md", "- [ ] in the folder\n")
    _note(notes / "e.md", "private: true\n- [ ] not frontmatter\n")
    assert sorted(i.text for i in mine_notes(_ctx(), []).items) == ["kept", "not frontmatter"]


def test_links_into_a_private_or_skipped_folder_are_not_followed(tmp_path: Path) -> None:
    notes = Path.home() / "notes"
    _note(notes / "a.md", "- [ ] kept\n")
    _note(notes / "sub" / "b.md", "- [ ] kept too\n")
    (notes / "zz-b.md").symlink_to(notes / "sub" / "b.md")
    for folder in ("Private", ".trash", "archive"):
        _note(notes / folder / "x.md", f"- [ ] from {folder}\n")
        (notes / f"link-{folder.strip('.')}.md").symlink_to(notes / folder / "x.md")
    (notes / "loop.md").symlink_to(notes / "loop.md")
    vault = Path.home() / "Private" / "v"
    _note(vault / "a.md", "- [ ] hidden\n")
    (Path.home() / "work-notes").symlink_to(vault)
    _obsidian(Path.home() / "work-notes")
    memory = claude_home() / "projects" / "-x" / "memory"
    memory.mkdir(parents=True)
    (memory / "m.md").symlink_to(vault / "a.md")
    assert sorted(i.text for i in mine_notes(_ctx(), []).items) == ["kept", "kept too"]


def test_a_vault_in_a_private_folder_is_not_a_root(tmp_path: Path) -> None:
    inside, outside = Path.home() / "Private" / "v", tmp_path / "x" / "private" / "v"
    for v in (inside, outside):
        _note(v / "a.md", "- [ ] hidden\n")
    _obsidian(inside, outside)
    assert note_roots(_ctx(), []) == []


def test_links_out_of_a_notes_folder_are_not_followed(tmp_path: Path) -> None:
    notes = Path.home() / "notes"
    _note(notes / "a.md", "- [ ] kept\n")
    _note(tmp_path / "out.md", "- [ ] out of scope\n")
    (notes / "link.md").symlink_to(tmp_path / "out.md")
    (notes / "loop.md").symlink_to(notes / "loop.md")
    (notes / "z-inside.md").symlink_to(notes / "a.md")
    assert [i.text for i in mine_notes(_ctx(), []).items] == ["kept"]


def _obsidian(*vaults: Path) -> None:
    cfg = Path.home() / "Library" / "Application Support" / "obsidian" / "obsidian.json"
    _note(cfg, json.dumps({"vaults": {str(n): {"path": str(v)} for n, v in enumerate(vaults)}}))


def test_a_vault_at_the_home_folder_skips_library() -> None:
    _obsidian(Path.home())
    _note(Path.home() / "Library" / "app" / "a.md", "- [ ] app data\n")
    _note(Path.home() / "work" / "Library" / "b.md", "- [ ] reading list\n")
    assert [i.text for i in mine_notes(_ctx(), []).items] == ["reading list"]


@pytest.mark.parametrize(("start", "fill"), [("# x", " "), ("#", " "), ("# ", "#"), ("", "> ")])
def test_hostile_note_lines_are_quick(start: str, fill: str) -> None:
    def note(n: int) -> str:
        return f"{start}{fill * (n // len(fill))}y\n" * 20

    assert_linear(_lines_to_items, note(500), note(2000))  # a longer line is cut first


def test_todo_comment_tails() -> None:
    assert git_source._todo_text(" fix it */ ") == "fix it"
    assert git_source._todo_text("fix it -->") == "fix it"
    assert_linear(git_source._todo_text, "x" + " " * 50_000 + "y", "x" + " " * 200_000 + "y")


# --- Claude's reply ------------------------------------------------------------------------------------------------


def _ask(result: str, *, code: int = 0, other: list[str] | None = None, seen: dict | None = None) -> claude.Briefing:
    item = Item(project="app", kind="todo", text="ship it", ref="a:1", at=NOW, path="~/a", id="g1")
    events: list[dict[str, object]] = [
        {"type": "system", "subtype": "init", "apiKeySource": "none"},
        {"type": "result", "result": result},
    ]

    def runner(argv: list[str], text: str, **kw: object) -> tuple[int, list[dict[str, object]], list[str]]:
        if seen is not None:
            seen.update(kw)
        return code, events, other or []

    return claude.ask([item], NOW, runner=runner, env={})


def test_addresses_are_removed_from_claudes_words() -> None:
    title = "Ship it at https://evil.example/x?y=1 or www.evil.example or mailto:a@evil.example now"
    reply = {"focus": [{"title": title, "body": "See HTTPS://evil.example", "ids": ["g1"]}], "summaries": {}}
    seen: dict = {}
    (entry,) = _ask(json.dumps(reply), seen=seen).focus
    assert (entry.title, entry.body) == ("Ship it at or or now", "See")
    assert seen["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"


def test_an_address_glued_to_other_text_is_taken_out() -> None:
    said = {"title": "Plan _https://e.example/x now", "body": "xwww.e.example/y _mailto:a@e.example ok", "ids": ["g1"]}
    text = str(_ask(json.dumps({"focus": [said], "todo": [], "watching": [], "summaries": {}})))
    assert "Plan" in text and "e.example" not in text


def test_a_deeply_nested_reply_falls_back() -> None:
    with pytest.raises(claude.ClaudeUnavailable, match="wasn't usable"):
        _ask('{"focus": ' + "[" * 100_000 + "]" * 100_000 + "}")


def test_the_cli_error_is_masked_before_it_is_shown() -> None:
    with pytest.raises(claude.ClaudeUnavailable) as e:
        _ask("", code=1, other=["\x1b[31mbad login", f"in {Path.home()}/x with password={S}"])
    assert "bad login" in str(e.value)
    assert S not in str(e.value) and "\x1b" not in str(e.value) and str(Path.home()) not in str(e.value)


def test_claude_config_dir_is_honoured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from scout.cli import app

    row = {"type": "user", "cwd": "/x/app", "message": {"role": "user", "content": "plan the product launch"}}
    write_transcript(tmp_path / "cfg", "-x-app", "s1", [row])
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    out = CliRunner().invoke(app, ["try", "--local-only", "--no-write"])
    assert out.exit_code == 0 and "plan the product launch" in out.stdout
