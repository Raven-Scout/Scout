"""Name resolution for the graph verbs (#968): every input form, on both backends and through the CLI."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from scout.cli import app
from scout.kb.backend import FilesBackend, KBBackend
from scout.kb.name_resolution import AMBIGUOUS, NOT_FOUND, RESOLVED, EntityResolution, fold, slug_fold
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.relate_backend import RelateBackend
from tests.unit.test_kb_relate_backend import _FakeRelateDriver

ENGINE_SCHEMA = Path(__file__).resolve().parent.parent.parent / "scout" / "kb" / "schema.yaml"
AGENT = "agent:person:alex@example.com"
runner = CliRunner()


def _write(vault: Path, rel: str, text: str) -> None:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    v = tmp_path / "vault"
    _write(v, "scout-config.yaml", "schema_version: 1\n")
    _write(v, "knowledge-base/ontology/schema.yaml", ENGINE_SCHEMA.read_text(encoding="utf-8"))
    _write(
        v,
        "knowledge-base/people/jane-doe.md",
        "---\nname: Jane Doe\ntype: person\naliases: [JD]\nrelationships:\n"
        "  - type: works_on\n    target: Acme Website Redesign\n"
        "  - type: employed_by\n    target: Acme Corp\n---\n# Jane Doe\n",
    )
    _write(v, "knowledge-base/people/jane-smith.md", "---\nname: Jane Smith\ntype: person\n---\n# Jane Smith\n")
    _write(
        v,
        "knowledge-base/people/john_roe.md",
        "---\nname: John Roe\ntype: person\nrelationships:\n"
        "  - type: works_on\n    target: Acme Website Redesign\n---\n# John Roe\n",
    )
    _write(v, "knowledge-base/people/zoe.md", "---\nname: Zoë Adams\ntype: person\n---\n# Zoë\n")
    _write(
        v,
        "knowledge-base/people/pat.md",
        "---\nname: Pat Hidden\ntype: person\nvisibility: private\n---\n# Pat\n",
    )
    _write(v, "knowledge-base/organizations/acme-corp.md", "---\nname: Acme Corp\ntype: organization\n---\n")
    _write(
        v,
        "knowledge-base/projects/acme-website-redesign/acme-website-redesign.md",
        "---\nname: Acme Website Redesign\ntype: project\nstatus: active\n---\n# Acme Website Redesign\n",
    )
    return v


def _files(vault: Path, reader: str) -> KBBackend:
    return FilesBackend(vault, reader)


def _relate(vault: Path, reader: str) -> KBBackend:
    return RelateBackend(vault, reader, driver=_FakeRelateDriver())


BACKENDS = pytest.mark.parametrize("make", [_files, _relate], ids=["files", "relate"])
Make = Callable[[Path, str], KBBackend]


def _resolve(make: Make, vault: Path, text: str, reader: str = "owner") -> EntityResolution:
    with make(vault, reader) as backend:
        return backend.resolve_entity(text)


@BACKENDS
def test_exact_name_resolves_as_itself_with_no_line(make: Make, vault: Path) -> None:
    res = _resolve(make, vault, "Jane Doe")
    assert (res.status, res.name, res.matched) == (RESOLVED, "Jane Doe", "exact")
    assert not res.changed and res.lines() == []


@BACKENDS
@pytest.mark.parametrize(
    ("text", "name", "matched"),
    [
        ("jane doe", "Jane Doe", "name"),
        ("  JANE   DOE ", "Jane Doe", "name"),
        ("zoe adams", "Zoë Adams", "name"),
        ("jd", "Jane Doe", "alias"),
        ("knowledge-base/people/jane-doe.md", "Jane Doe", "path"),
        ("knowledge-base/people/jane-doe", "Jane Doe", "path"),
        ("people/jane-doe.md", "Jane Doe", "path"),
        ("./knowledge-base/people/Jane-Doe.md", "Jane Doe", "path"),
        ("knowledge-base/projects/acme-website-redesign/", "Acme Website Redesign", "path"),
        ("projects/acme-website-redesign", "Acme Website Redesign", "path"),
        ("[[Jane Doe]]", "Jane Doe", "wikilink"),
        ("[[people/jane-doe|Jane]]", "Jane Doe", "path"),
        ("[[jane-doe#Background]]", "Jane Doe", "wikilink"),
        ("jane-doe", "Jane Doe", "wikilink"),
        ("john-roe", "John Roe", "wikilink"),
        ("acme-website-redesign", "Acme Website Redesign", "wikilink"),
        ("john", "John Roe", "partial"),
        ("website redesign", "Acme Website Redesign", "partial"),
        ("Zoe", "Zoë Adams", "wikilink"),
        ("ADAMS", "Zoë Adams", "partial"),
    ],
)
def test_each_input_form_resolves_to_one_name(make: Make, vault: Path, text: str, name: str, matched: str) -> None:
    res = _resolve(make, vault, text)
    assert (res.status, res.name, res.matched) == (RESOLVED, name, matched)
    assert res.changed and res.lines() == [f'resolved "{text}" → {name}']


@BACKENDS
def test_an_absolute_path_resolves(make: Make, vault: Path) -> None:
    res = _resolve(make, vault, str(vault / "knowledge-base" / "people" / "jane-doe.md"))
    assert (res.status, res.name, res.matched) == (RESOLVED, "Jane Doe", "path")


@BACKENDS
@pytest.mark.parametrize(
    ("text", "candidates"),
    [
        ("jane", ("Jane Doe", "Jane Smith")),
        ("acme", ("Acme Corp", "Acme Website Redesign")),
    ],
)
def test_ambiguous_input_names_every_candidate_and_picks_none(
    make: Make, vault: Path, text: str, candidates: tuple[str, ...]
) -> None:
    res = _resolve(make, vault, text)
    assert res.status == AMBIGUOUS and res.name is None and res.candidates == candidates
    assert res.target() == text
    assert res.error() == f'"{text}" matches 2 entities: {", ".join(candidates)}. Pass one of these names.'


@BACKENDS
def test_not_found_suggests_the_closest_names(make: Make, vault: Path) -> None:
    res = _resolve(make, vault, "jane doee")
    assert res.status == NOT_FOUND and res.name is None
    assert "Jane Doe" in res.suggestions
    assert res.lines() == [f'no entity matches "jane doee"; closest names: {", ".join(res.suggestions)}']
    assert res.target() == "jane doee"

    path_typo = _resolve(make, vault, "knowledge-base/people/jane-doo.md")
    assert path_typo.status == NOT_FOUND and "Jane Doe" in path_typo.suggestions

    nothing = _resolve(make, vault, "qqqqqqqq")
    assert nothing.status == NOT_FOUND and nothing.suggestions == ()
    assert nothing.lines() == []  # the verb's own "not found" line says it


@BACKENDS
def test_suggestions_and_candidates_follow_the_readers_visibility(make: Make, vault: Path) -> None:
    owner = _resolve(make, vault, "pat hiden")
    assert "Pat Hidden" in owner.suggestions
    assert _resolve(make, vault, "pat").name == "Pat Hidden"

    for reader in ("elsewhere", AGENT):
        hidden = _resolve(make, vault, "pat hiden", reader)
        assert hidden.status == NOT_FOUND and "Pat Hidden" not in hidden.suggestions
        assert _resolve(make, vault, "pat", reader).status == NOT_FOUND
        assert _resolve(make, vault, "knowledge-base/people/pat.md", reader).status == NOT_FOUND
    assert _resolve(make, vault, "Jane Doe", AGENT).status == NOT_FOUND


@BACKENDS
def test_resolved_name_gives_the_same_neighbors_as_the_exact_name(make: Make, vault: Path) -> None:
    with make(vault, "owner") as backend:
        exact = backend.neighbors("Acme Website Redesign", depth=1)
        for spelling in (
            "acme-website-redesign",
            "knowledge-base/projects/acme-website-redesign/acme-website-redesign.md",
        ):
            assert backend.neighbors(backend.resolve_entity(spelling).target(), depth=1) == exact
    assert {r["entity"] for r in exact} == {"Jane Doe", "John Roe"}


def test_short_or_stoplisted_partials_never_match(vault: Path) -> None:
    _write(
        vault, "knowledge-base/organizations/bolt-holdings.md", "---\nname: Bolt Holdings\ntype: organization\n---\n"
    )
    backend = FilesBackend(vault, "owner")
    assert backend.resolve_entity("jo").status == NOT_FOUND
    assert backend.resolve_entity("holdings").status == NOT_FOUND
    assert backend.resolve_entity("bolt").name == "Bolt Holdings"
    assert backend.resolve_entity("").status == NOT_FOUND
    assert backend.resolve_entity("[[ ]]").status == NOT_FOUND


def test_a_name_beats_an_alias_and_a_shared_stem_is_ambiguous(vault: Path) -> None:
    _write(vault, "knowledge-base/people/jd.md", "---\nname: JD\ntype: person\n---\n")
    _write(vault, "knowledge-base/customers/jane-doe.md", "---\nname: Jane Doe Ltd\ntype: organization\n---\n")
    backend = FilesBackend(vault, "owner")
    assert backend.resolve_entity("jd").name == "JD"
    stem = backend.resolve_entity("jane-doe")
    assert stem.status == AMBIGUOUS and stem.candidates == ("Jane Doe", "Jane Doe Ltd")
    assert backend.resolve_entity("customers/jane-doe").name == "Jane Doe Ltd"


def test_a_malformed_alias_list_is_ignored(vault: Path) -> None:
    _write(vault, "knowledge-base/people/kim.md", "---\nname: Kim Lee\ntype: person\naliases: KL\n---\n")
    backend = FilesBackend(vault, "owner")
    assert backend.resolve_entity("kl").status == NOT_FOUND
    assert backend.resolve_entity("kim lee").name == "Kim Lee"


def test_helpers_fold_case_accents_and_separators() -> None:
    assert fold("  Zoë   ADAMS ") == "zoe adams"
    assert slug_fold("Jane_Doe ") == slug_fold("jane doe") == "jane-doe"
    many = EntityResolution("x", AMBIGUOUS, candidates=tuple(f"N{i:02d}" for i in range(12)))
    assert many.error().endswith("N09 and 2 more. Pass one of these names.")
    assert many.to_json()["candidates"][-1] == "N11"


# ----- CLI ---------------------------------------------------------------------------------------


def _kb(vault: Path, *args: str, reader: str | None = None) -> Result:
    env = {"SCOUT_READER": reader} if reader else {}
    return runner.invoke(app, ["kb", *args, "--repo", str(vault)], env=env)


def test_cli_neighbors_slug_and_path_match_the_exact_name(vault: Path) -> None:
    exact = _kb(vault, "neighbors", "Acme Website Redesign", "--json")
    assert exact.exit_code == 0 and exact.stderr == ""
    for spelling in ("acme-website-redesign", "knowledge-base/projects/acme-website-redesign/acme-website-redesign.md"):
        res = _kb(vault, "neighbors", spelling, "--json")
        assert res.exit_code == 0
        assert json.loads(res.stdout) == json.loads(exact.stdout)
        assert res.stderr.strip() == f'resolved "{spelling}" → Acme Website Redesign'

    text = _kb(vault, "neighbors", "john", "--depth", "1").stdout.splitlines()
    assert text[0] == 'resolved "john" → John Roe'
    assert "Acme Website Redesign" in text[1]
    assert _kb(vault, "neighbors", "John Roe", "--depth", "1").stdout.splitlines() == text[1:]


def test_cli_ambiguous_fails_with_candidates_and_not_found_suggests(vault: Path) -> None:
    amb = _kb(vault, "neighbors", "jane")
    assert amb.exit_code == 2 and amb.stdout == ""
    assert '"jane" matches 2 entities: Jane Doe, Jane Smith' in amb.stderr

    missing = _kb(vault, "neighbors", "jane doee")
    assert missing.exit_code == 0
    lines = missing.stdout.splitlines()
    assert lines[0].startswith('no entity matches "jane doee"; closest names: ') and "Jane Doe" in lines[0]
    assert lines[1] == "No neighbors found for 'jane doee'."

    hidden = _kb(vault, "neighbors", "pat hiden", reader="elsewhere")
    assert hidden.exit_code == 0 and "Pat Hidden" not in hidden.stdout


def test_cli_paths_related_entity_traverse_and_path_resolve_names(vault: Path) -> None:
    paths = _kb(vault, "paths", "people/jane-doe.md", "john", "--json")
    assert paths.exit_code == 0
    data = json.loads(paths.stdout)
    assert (data["source"], data["target"]) == ("Jane Doe", "John Roe")
    assert paths.stderr.splitlines() == ['resolved "people/jane-doe.md" → Jane Doe', 'resolved "john" → John Roe']
    assert _kb(vault, "paths", "jane", "John Roe").exit_code == 2

    related = _kb(vault, "related", "jd").stdout.splitlines()
    assert related[0] == 'resolved "jd" → Jane Doe' and any("Acme Corp" in line for line in related)

    entity = _kb(vault, "entity", "[[jane-doe]]", "--json")
    assert json.loads(entity.stdout)["name"] == "Jane Doe"

    traverse = _kb(vault, "traverse", "acme-website-redesign", "--hops", "1").stdout
    assert traverse.startswith('resolved "acme-website-redesign" → Acme Website Redesign\n') and "Jane Doe" in traverse

    path = _kb(vault, "path", "jane doe", "john roe").stdout.splitlines()
    assert path[:2] == ['resolved "jane doe" → Jane Doe', 'resolved "john roe" → John Roe']
    assert _kb(vault, "path", "Jane Doe", "John Roe").stdout.splitlines() == path[2:]

    assert _kb(vault, "entity", "acme").exit_code == 2
    unknown = _kb(vault, "entity", "Nobody Here")
    assert unknown.stdout.splitlines()[-1] == "Entity 'Nobody Here' not found."
