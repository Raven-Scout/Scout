from pathlib import Path

from scout.kb.usage.match import KB_CALL_RE, KB_READ_RE, command_kb_paths, expand, vault_rel

# ``Path.expanduser`` raises RuntimeError for a ``~name`` that is no user's home: ``~5``, ``~$report.docx``.
NO_HOME = "~no-such-user-918"


def test_expand_leaves_a_tilde_name_without_a_home_as_typed():
    assert expand("~/x") == Path.home() / "x"
    assert expand(f"{NO_HOME}/x") == Path(f"{NO_HOME}/x")
    assert expand("~$report.docx") == Path("~$report.docx")
    assert expand("plain/x") == Path("plain/x")


def test_vault_rel_takes_a_tilde_name_without_a_home_as_a_relative_path(tmp_path):
    assert vault_rel("~5", tmp_path, [tmp_path / "v"]) is None
    assert vault_rel(f"{NO_HOME}/a.md", tmp_path, [tmp_path]) == f"{NO_HOME}/a.md"


def test_command_kb_paths_survives_tilde_tokens_that_are_no_home(tmp_path):
    vault = tmp_path / "v"
    (vault / "knowledge-base").mkdir(parents=True)
    cmd = f"scoutctl kb read knowledge-base/a.md --repo {vault} | head -n ~5 && ls '~$report.docx'"
    assert command_kb_paths(cmd, tmp_path / "other", [vault]) == ["knowledge-base/a.md"]
    # A --repo that names no home is a folder under the cwd, like any other relative one.
    cmd = f"scoutctl kb read knowledge-base/a.md --repo {NO_HOME}/v"
    assert command_kb_paths(cmd, tmp_path, [vault]) == []


def test_a_tilde_token_with_a_null_byte_is_no_path(tmp_path):
    """``~`` followed by a NUL makes the home lookup raise ValueError, not the
    RuntimeError a missing user gives. A transcript can hold one (binary output
    pasted into a command)."""
    assert expand("~\x00x") == Path("~\x00x")
    assert vault_rel("~\x00x", tmp_path, [tmp_path]) is None
    assert vault_rel("~a\x00b/note.md", tmp_path, [tmp_path]) is None
    vault = tmp_path / "v"
    (vault / "knowledge-base").mkdir(parents=True)
    cmd = "scoutctl kb read ~\x00x knowledge-base/a.md --repo ~\x00y"
    assert command_kb_paths(cmd, vault, [vault]) == []
    assert command_kb_paths("scoutctl kb read ~\x00x knowledge-base/a.md", vault, [vault]) == ["knowledge-base/a.md"]


def test_a_path_through_a_symlink_loop_is_no_page(tmp_path):
    """Resolving a path through a symlink loop raises RuntimeError on Python
    3.12 and older. It names no page under that root; another root is still tried."""
    looped, plain = tmp_path / "looped", tmp_path / "plain"
    looped.mkdir()
    (plain / "knowledge-base").mkdir(parents=True)
    (looped / "a").symlink_to(looped / "b")
    (looped / "b").symlink_to(looped / "a")
    assert vault_rel("a/note.md", looped, [looped]) in (None, "a/note.md")  # newer Pythons don't raise
    note = str(plain / "knowledge-base" / "n.md")
    assert vault_rel(note, looped / "a", [looped, plain]) == "knowledge-base/n.md"


def test_a_root_that_cannot_be_resolved_does_not_hide_the_next_one(tmp_path, monkeypatch):
    from scout.kb import privacy

    real = privacy.normalize_rel

    def looping(root, target):
        if root.name == "looped":
            raise RuntimeError(f"Symlink loop from {target}")
        return real(root, target)

    monkeypatch.setattr(privacy, "normalize_rel", looping)
    plain = tmp_path / "plain"
    (plain / "knowledge-base").mkdir(parents=True)
    note = str(plain / "knowledge-base" / "n.md")
    assert vault_rel(note, tmp_path, [tmp_path / "looped"]) is None
    assert vault_rel(note, tmp_path, [tmp_path / "looped", plain]) == "knowledge-base/n.md"


def test_vault_rel_matches_worktree_root(tmp_path):
    vault, tree = tmp_path / "v", tmp_path / "wt"
    (vault / "knowledge-base").mkdir(parents=True)
    (tree / "knowledge-base").mkdir(parents=True)
    assert vault_rel(str(tree / "knowledge-base/a.md"), tmp_path, [vault, tree]) == "knowledge-base/a.md"


def test_vault_rel_outside_roots_is_none(tmp_path):
    assert vault_rel("/elsewhere/knowledge-base/a.md", tmp_path, [tmp_path / "v"]) is None


def test_vault_rel_rejects_non_strings(tmp_path):
    assert vault_rel(None, tmp_path, [tmp_path]) is None
    assert vault_rel("", tmp_path, [tmp_path]) is None


def test_vault_rel_relative_uses_cwd(tmp_path):
    assert vault_rel("knowledge-base/a.md", tmp_path, [tmp_path]) == "knowledge-base/a.md"


def test_patterns():
    assert KB_CALL_RE.search("scoutctl kb search x")
    assert not KB_READ_RE.search("scoutctl kb search x")
    assert KB_READ_RE.search("scoutctl kb entity atlas")


def test_command_kb_paths_uses_repo_base(tmp_path):
    vault = tmp_path / "v"
    (vault / "knowledge-base/projects/atlas").mkdir(parents=True)
    cmd = f"scoutctl kb read knowledge-base/projects/atlas/atlas.md --repo {vault}"
    assert command_kb_paths(cmd, tmp_path / "other", [vault]) == ["knowledge-base/projects/atlas/atlas.md"]


def test_command_kb_paths_repo_equals_form_and_dedupe(tmp_path):
    vault = tmp_path / "v"
    (vault / "knowledge-base").mkdir(parents=True)
    cmd = f"scoutctl kb read knowledge-base/a.md knowledge-base/a.md --repo={vault}"
    assert command_kb_paths(cmd, tmp_path / "other", [vault]) == ["knowledge-base/a.md"]


def test_command_kb_paths_relative_repo(tmp_path):
    (tmp_path / "v/knowledge-base").mkdir(parents=True)
    cmd = "scoutctl kb related knowledge-base/b.md --repo v"
    assert command_kb_paths(cmd, tmp_path, [tmp_path / "v"]) == ["knowledge-base/b.md"]


def test_command_kb_paths_ignores_search():
    assert command_kb_paths("scoutctl kb search atlas --repo ~/v", Path("/"), [Path("/v")]) == []


def test_command_kb_paths_survives_bad_quoting(tmp_path):
    assert command_kb_paths("scoutctl kb read 'knowledge-base/x.md", tmp_path, [tmp_path]) == ["knowledge-base/x.md"]
