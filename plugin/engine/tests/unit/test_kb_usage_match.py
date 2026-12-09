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
