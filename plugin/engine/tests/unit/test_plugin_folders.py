"""The folders Claude Code loads plugins from are a run's to read, never to write (scout.kb.plugin_folders)."""

from __future__ import annotations

import json
import os
import subprocess
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from scout.kb import hook_paths, plugin_folders
from scout.sandbox import launch
from scout.sandbox import profile as sbx
from scout.scripts import bootstrap_doctor


class World:
    def __init__(self, root: Path) -> None:
        self.home, self.vault, self.state = root / "home", root / "vault", root / "state"
        self.claude = self.home / ".claude"
        self.store = self.claude / "plugins"
        self.store.mkdir(parents=True)
        self.vault.mkdir()
        self.state.mkdir()
        subprocess.run(["git", "init", "-q", str(self.vault)], check=True)
        self.env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("CLAUDE_CONFIG_DIR", "GIT_DIR", launch.ENV_SWITCH) and not k.startswith("CLAUDE_CODE_PLUGIN")
        }
        self.env.update(HOME=str(self.home), SCOUT_STATE_DIR=str(self.state))
        self.market = self.home / "code" / "market"

    def json(self, path: Path, data: Any) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def registry(self, **sources: dict[str, Any]) -> None:
        self.json(
            self.store / "known_marketplaces.json",
            {n: {"source": s, "installLocation": s.get("path", str(self.store / "m" / n))} for n, s in sources.items()},
        )

    def local_market(self, *sources: Any, metadata: dict[str, Any] | None = None, kind: str = "directory") -> Path:
        plugins = [{"name": f"p{i}", "source": s} for i, s in enumerate(sources)]
        listing = self.json(
            self.market / ".claude-plugin" / "marketplace.json",
            {"name": "market", "plugins": plugins, "metadata": metadata or {}},
        )
        self.registry(market={"source": kind, "path": str(listing if kind == "file" else self.market)})
        return listing

    def notes(self) -> str:
        """What the doctor is told."""
        warnings, links = bootstrap_doctor._check_plugin_folders(vault=self.vault, home=self.home)
        return "\n".join([*warnings, *links])

    def denied(self, path: Path) -> bool:
        """Whether a run is refused a write to ``path``, asserting that the hooks and the sandbox agree."""
        hook_paths._ROOTS_CACHE.clear()
        hooks = hook_paths.protected_write(path, self.vault, self.env) is not None
        kernel = sbx.decide(sbx.build_rules(self.vault, self.env), str(path)) == "deny"
        assert hooks == kernel, (path, hooks, kernel)
        return hooks


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    w = World(tmp_path.resolve())
    for name in [k for k in os.environ if k.startswith("CLAUDE_CODE_PLUGIN")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("SCOUT_STATE_DIR", str(w.state))  # the doctor reads the process's own environment
    return w


# -- a marketplace kept in a folder --------------------------------------------------------------------------------


def test_a_local_marketplaces_list_and_plugins_are_protected_and_the_rest_is_not(world: World) -> None:
    world.local_market("./plugins/one", "./two")
    for rel in (".claude-plugin/marketplace.json", ".claude-plugin/new", "plugins/one", "plugins/one/a/b", "two/x"):
        assert world.denied(world.market / rel), rel
    for rel in ("README.md", "plugins/other/x", "src/x.py"):
        assert not world.denied(world.market / rel), rel


@pytest.mark.parametrize("kind", ["directory", "file"])
def test_the_form_a_deny_names(world: World, kind: str) -> None:
    listing = world.local_market("./one", kind=kind)
    hook_paths._ROOTS_CACHE.clear()
    for path in (listing, world.market / "one" / "x"):
        assert hook_paths.protected_write(path, world.vault, world.env) == hook_paths.PLUGIN_FOLDERS


def test_a_bare_name_resolves_under_plugin_root(world: World) -> None:
    world.local_market("formatter", metadata={"pluginRoot": "./plugins"})
    assert world.denied(world.market / "plugins" / "formatter" / "x")
    assert not world.denied(world.market / "plugins" / "other" / "x")


@pytest.mark.parametrize("source", [".", "./"])
def test_a_marketplace_that_is_its_own_plugin_is_protected_whole(world: World, source: str) -> None:
    world.local_market(source)
    assert world.denied(world.market / "anything")


def test_a_plugin_fetched_from_elsewhere_adds_nothing(world: World) -> None:
    world.local_market({"source": "git-subdir", "url": "https://example.com/x.git", "path": "plugin"})
    assert world.denied(world.market / ".claude-plugin" / "marketplace.json")
    assert not world.denied(world.market / "plugin" / "x")


def test_a_plugin_folder_that_is_a_link_is_protected_at_both_ends(world: World) -> None:
    real = world.home / "work" / "real-plugin"
    real.mkdir(parents=True)
    world.local_market("./one")
    (world.market / "one").symlink_to(real)
    assert world.denied(real / "x")
    assert world.denied(world.market / "one")


def test_what_a_plugins_own_links_lead_to_is_protected(world: World) -> None:
    shared = world.home / "shared"
    (shared / "hooks").mkdir(parents=True)
    (shared / "one.ts").write_text("x")
    world.local_market("./one")
    one = world.market / "one"
    (one / "hooks").mkdir(parents=True)
    (one / "hooks" / "one.ts").symlink_to(shared / "one.ts")
    (one / "more").symlink_to(shared / "hooks")
    (one / "self").symlink_to(one / "hooks")
    assert world.denied(shared / "one.ts")
    assert world.denied(shared / "hooks" / "x")
    assert not world.denied(shared / "other")


def test_a_marketplace_list_that_is_a_link_is_protected_where_it_leads(world: World) -> None:
    listing = world.local_market("./one")
    real = world.home / "lists" / "marketplace.json"
    real.parent.mkdir()
    listing.rename(real)
    listing.symlink_to(real)
    assert world.denied(real)
    assert world.denied(world.market / "one" / "x")
    assert not world.denied(real.parent / "other")


def test_a_marketplace_the_settings_add_is_protected_too(world: World) -> None:
    world.local_market("./one")
    world.registry()
    assert not world.denied(world.market / "one" / "x")
    entry = {"market": {"source": {"source": "directory", "path": "~/code/market"}}}
    for config in (world.claude, world.vault / ".claude"):
        path = world.json(config / "settings.json", {"extraKnownMarketplaces": entry})
        assert world.denied(world.market / "one" / "x"), config
        path.unlink()


def test_a_fetched_marketplace_adds_nothing_of_its_own(world: World) -> None:
    world.registry(hub={"source": "github", "repo": "example/plugins"})
    specs = hook_paths.protected_specs(world.vault, world.env)
    assert not [s for s in specs if s.form == hook_paths.PLUGIN_FOLDERS]


# -- a list that can't be read -------------------------------------------------------------------------------------


@pytest.mark.parametrize("damage", ["{", "[]", "{}", '{"plugins": 3}', None])
def test_an_unreadable_marketplace_is_protected_whole(world: World, damage: str | None) -> None:
    listing = world.local_market("./one")
    listing.unlink() if damage is None else listing.write_text(damage)
    assert world.denied(world.market / "one" / "x")
    assert world.denied(world.market / "anything")


def test_a_marketplace_folder_that_is_gone_cant_be_made(world: World) -> None:
    world.registry(market={"source": "directory", "path": str(world.market)})
    assert world.denied(world.market)
    assert world.denied(world.market / ".claude-plugin" / "marketplace.json")


@pytest.mark.parametrize("damage", ["{", "[]", None])
def test_the_last_list_read_well_is_used_when_the_registry_cant_be(world: World, damage: str | None) -> None:
    outside = world.home / "elsewhere"
    listing = world.local_market("./one", "../../elsewhere")
    launch.remember_plugin_folders(world.vault, world.env)
    registry = world.store / "known_marketplaces.json"
    registry.unlink() if damage is None else registry.write_text(damage)
    assert world.denied(world.market / "one" / "x")
    assert world.denied(outside / "x")
    listing.write_text("{")  # both at once: whole, and the folder the list named outside it
    assert world.denied(world.market / "anything")
    assert world.denied(outside / "x")
    launch.remember_plugin_folders(world.vault, world.env)  # a run in that state keeps what it can't re-read
    assert world.denied(outside / "x")


def test_the_last_lists_are_used_when_a_settings_file_is_damaged(world: World) -> None:
    world.local_market("./one")
    world.registry()
    entry = {"market": {"source": {"source": "directory", "path": str(world.market)}}}
    settings = world.json(world.claude / "settings.json", {"extraKnownMarketplaces": entry})
    launch.remember_plugin_folders(world.vault, world.env)
    settings.write_text("{")
    assert world.denied(world.market / "one" / "x")
    settings.write_text("{}")
    assert not world.denied(world.market / "one" / "x")


def test_the_owner_can_take_a_marketplace_off_the_list(world: World) -> None:
    world.local_market("./one")
    launch.remember_plugin_folders(world.vault, world.env)
    world.registry()
    assert not world.denied(world.market / "one" / "x")
    launch.remember_plugin_folders(world.vault, world.env)
    (world.store / "known_marketplaces.json").unlink()
    assert not world.denied(world.market / "one" / "x")


def test_the_saved_list_is_an_owner_store(world: World) -> None:
    world.local_market("./one")
    launch.prepare(world.vault, {**world.env, launch.ENV_SWITCH: "off"})
    store = hook_paths.plugin_folders_store_path(world.env)
    assert store == world.state / hook_paths.PLUGIN_FOLDERS_NAME
    assert store.stat().st_mode & 0o777 == 0o600
    assert world.denied(store)
    assert world.denied(world.home / ".local" / "state" / "scout" / hook_paths.PLUGIN_FOLDERS_NAME)
    assert hook_paths.PLUGIN_FOLDERS_NAME in hook_paths.PROTECTED_TOKENS


def test_the_saved_list_is_under_the_account_home_by_default(world: World) -> None:
    del world.env["SCOUT_STATE_DIR"]
    store = hook_paths.plugin_folders_store_path(world.env)
    assert store == hook_paths.account_home() / ".local" / "state" / "scout" / hook_paths.PLUGIN_FOLDERS_NAME
    world.local_market("./one")
    launch.remember_plugin_folders(world.vault, world.env)
    assert str(world.market) in plugin_folders.load(store, world.vault).markets[str(world.store)]


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        '{"schema": 9, "vaults": {"VAULT": {"registries": {"/c": true}}}}',
        '{"schema": 2, "vaults": {"VAULT": 4}}',
        '{"schema": 2, "vaults": {"VAULT": {"markets": {"/c": 4}}}}',
        '{"schema": 2, "vaults": {"VAULT": {"links": {"/a": 1, "/b": {"/x\\n": "tree", "/y": "odd"}}}}}',
    ],
)
def test_a_damaged_saved_list_is_no_list(world: World, text: str) -> None:
    store = hook_paths.plugin_folders_store_path(world.env)
    store.write_text(text.replace("VAULT", str(world.vault)))
    kept = plugin_folders.load(store, world.vault)
    assert not kept.markets and not kept.registries and not any(kept.links.values())


def test_a_saved_list_that_cant_be_written_stops_nothing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise PermissionError("sandbox")

    world.local_market("./one")
    monkeypatch.setattr(plugin_folders, "save", refuse)
    launch.remember_plugin_folders(world.vault, world.env)


# -- plugins loaded in place some other way ------------------------------------------------------------------------


@pytest.mark.parametrize("listed", [True, False])
def test_an_installed_plugin_that_is_a_link_is_protected_where_it_leads(world: World, listed: bool) -> None:
    outside, part = world.home / "work" / "plugin", world.home / "work" / "part"
    outside.mkdir(parents=True)
    part.mkdir()
    linked = world.store / "cache" / "m" / "p" / "1.0"
    linked.parent.mkdir(parents=True)
    linked.symlink_to(outside)
    holds = world.store / "cache" / "m" / "q" / "1.0"
    holds.mkdir(parents=True)
    (holds / "hooks").symlink_to(part)
    rows = {"p@m": [{"installPath": str(linked)}], "q@m": {"installPath": str(holds)}, "r@m": ["odd"]}
    listing = world.json(world.store / "installed_plugins.json", {"plugins": rows})
    if not listed:  # those of the last run's start count while the list can't be read
        launch.remember_plugin_folders(world.vault, world.env)
        listing.write_text("{")
        assert "can't be read in full" in world.notes()
    assert world.denied(outside / "x")
    assert world.denied(part / "x")
    assert not world.denied(world.home / "work" / "other")


def test_a_linked_skill_folder_is_protected_whole(world: World) -> None:
    plain, plugin = world.home / "skills" / "plain", world.home / "skills" / "plugin"
    plain.mkdir(parents=True)
    world.json(plugin / ".claude-plugin" / "plugin.json", {"name": "p"})
    (world.claude / "skills").mkdir()
    (world.claude / "skills" / "plain").symlink_to(plain)
    (world.claude / "skills" / "plugin").symlink_to(plugin)
    assert world.denied(plain / ".claude-plugin" / "plugin.json")
    assert world.denied(plain / "SKILL.md")
    assert not world.denied(world.home / "skills" / "other" / "SKILL.md")
    assert world.denied(plugin / "hooks" / "x")


def test_a_skills_folder_that_is_a_link_is_protected_where_it_leads(world: World) -> None:
    real = world.home / "dotfiles" / "skills"
    real.mkdir(parents=True)
    (world.claude / "skills").symlink_to(real)
    assert world.denied(real / "new" / ".claude-plugin" / "plugin.json")


def test_the_folders_plugin_dirs_names_are_protected(world: World) -> None:
    one, two = world.home / "one", world.home / "two"
    world.env["CLAUDE_CODE_PLUGIN_DIRS"] = f"~/one{os.pathsep}relative{os.pathsep}"
    world.json(world.claude / "settings.json", {"env": {"CLAUDE_CODE_PLUGIN_DIRS": str(two)}})
    assert world.denied(one / "x")
    assert world.denied(two / "x")


# -- never so broad that a run can't work --------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["home", "vault", "above"])
def test_a_marketplace_holding_the_vault_or_home_is_protected_by_its_parts(world: World, where: str) -> None:
    world.market = {"home": world.home, "vault": world.vault, "above": world.home.parent}[where]
    world.local_market("./")
    other = world.home / "code" / "other"
    other.mkdir(parents=True, exist_ok=True)
    (world.market / "a-link").symlink_to(other)
    assert not world.denied(other / "x")
    assert world.denied(world.market / ".claude-plugin" / "marketplace.json")
    assert world.denied(world.market / "hooks" / "hooks.json")
    assert not world.denied(world.vault / "notes" / "a.md")
    assert not world.denied(world.home / "code" / "x")


def test_odd_entries_are_skipped(world: World) -> None:
    odd = {"a": 3, "b": {"source": "x"}, "c": {"source": {"source": "directory", "path": "rel"}}, "d": {}}
    world.json(world.store / "known_marketplaces.json", odd)
    world.json(world.vault / ".claude" / "settings.json", {"extraKnownMarketplaces": [1], "env": 4})
    specs = hook_paths.protected_specs(world.vault, world.env)
    assert not [s for s in specs if s.form == hook_paths.PLUGIN_FOLDERS]


# -- links, at any depth ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("rel", ["skills", "commands", "agents", "scripts", "hooks/lib", ".claude-plugin", "a/b/c/d/e"])
def test_a_link_anywhere_in_a_plugin_is_followed(world: World, rel: str) -> None:
    world.local_market("./one")
    shared = world.home / "shared"
    (shared / "part").mkdir(parents=True)
    (shared / "second").mkdir()
    (shared / "part" / "hop").symlink_to(shared / "second")  # a link in what a link leads to
    folder = world.market / "one" / rel
    folder.mkdir(parents=True)
    (folder / "x").symlink_to(shared / "part")
    assert world.denied(shared / "part" / "x")
    assert world.denied(shared / "second" / "x")
    assert not world.denied(shared / "other")


def test_a_link_beside_the_marketplaces_list_is_followed(world: World) -> None:
    listing = world.local_market("./one")
    (world.home / "part").mkdir()
    (listing.parent / "x").symlink_to(world.home / "part")
    assert world.denied(world.home / "part" / "x")


def test_every_hop_of_a_chain_of_links_is_protected(world: World) -> None:
    world.local_market("./one")
    real, links = world.home / "real", world.home / "links"
    real.mkdir()
    links.mkdir()
    (links / "inner").symlink_to("../real")
    (links / "outer").symlink_to(links / "inner")
    (world.market / "one").symlink_to(links / "outer")
    for path in (real / "x", links / "inner", links / "outer", world.market / "one"):
        assert world.denied(path), path
    assert not world.denied(links / "other")


def test_a_chain_is_followed_as_far_as_the_system_follows_one(world: World) -> None:
    world.local_market("./one")
    real, links = world.home / "real", world.home / "links"
    real.mkdir()
    links.mkdir()
    for n in range(1, plugin_folders.MAX_HOPS + 1):  # link n is n links from the folder
        (links / f"{n}").symlink_to(links / f"{n - 1}" if n > 1 else real)
    one = world.market / "one"
    one.symlink_to(links / f"{plugin_folders.MAX_HOPS - 1}")
    assert world.denied(real / "x")
    one.unlink()
    one.symlink_to(links / f"{plugin_folders.MAX_HOPS}")  # one too many, for the system as well
    assert not os.path.exists(one) and not world.denied(real / "x")


def test_a_link_that_leads_round_in_a_ring_ends(world: World) -> None:
    world.local_market("./one")
    one = world.market / "one"
    one.mkdir()
    (one / "a").symlink_to(one / "b")
    (one / "b").symlink_to(one / "a")
    (one / "up").symlink_to(one)
    assert world.denied(one / "x")
    (world.vault / "skills").symlink_to(world.vault)  # and one that only a folder's parts are followed through
    world.registry(m={"source": "directory", "path": str(world.vault)})
    assert not world.denied(world.vault / "notes" / "a.md")


@pytest.mark.parametrize("limit", ["MAX_TOTAL", "MAX_SECONDS"])
def test_the_doctor_says_when_a_folder_is_too_big_to_look_through(
    world: World, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    world.local_market("./one")
    for name in ("a", "b", "c"):
        (world.market / "one" / name).mkdir(parents=True)
    out = world.home / "out"
    out.mkdir()
    (world.market / "one" / "c" / "x").symlink_to(out)
    launch.remember_plugin_folders(world.vault, world.env)
    assert world.notes() == ""
    monkeypatch.setattr(plugin_folders, limit, -1 if limit == "MAX_SECONDS" else 2)
    assert "links" in world.notes() and "may be missed" in world.notes()
    assert world.denied(world.market / "one" / "x")
    assert world.denied(out / "x")  # the links last found in it still count


@pytest.mark.parametrize("name", plugin_folders.CONFIG_PARTS)
def test_a_link_beside_the_settings_is_protected_where_it_leads(world: World, name: str) -> None:
    (world.vault / ".claude").mkdir()
    for n, config in enumerate((world.claude, world.vault / ".claude")):
        real = world.home / "dotfiles" / str(n) / name
        real.mkdir(parents=True)
        (config / name).symlink_to(real)
        assert world.denied(real / "x"), config


def test_a_link_deep_in_a_skill_is_followed(world: World) -> None:
    (world.home / "out").mkdir()
    (world.claude / "skills" / "one").mkdir(parents=True)
    (world.claude / "skills" / "one" / "hooks").symlink_to(world.home / "out")
    assert world.denied(world.home / "out" / "hooks.json")


# -- a folder that is missing ----------------------------------------------------------------------------------------


def test_each_missing_folder_on_the_way_is_protected_by_name(world: World) -> None:
    world.registry(market={"source": "directory", "path": str(world.home / "a" / "b" / "market")})
    assert world.denied(world.home / "a")
    assert world.denied(world.home / "a" / "b")
    assert not world.denied(world.home / "a" / "other")
    world.local_market("./plugins/one")
    assert world.denied(world.market / "plugins")
    assert not world.denied(world.market / "plugins" / "other")


def test_a_missing_folder_runs_write_in_is_left_to_them(world: World) -> None:
    logs = world.vault / ".scout-logs"
    world.registry(market={"source": "directory", "path": str(logs / "x" / "market")})
    assert world.denied(logs / "x" / "market" / "y")
    assert not world.denied(logs)


# -- a value that can't be used --------------------------------------------------------------------------------------

BAD = [["x"], {}, 7, None, "", "./a\ud800", "./a\nb", "./a\0b", "./" + "a" * 100_000, "./" + "a" * 256]


@pytest.mark.parametrize("bad", [*BAD, {"source": ["x"]}, {"source": {}}, {"source": "local"}], ids=repr)
def test_a_plugin_entry_that_cant_be_used_protects_its_marketplace_whole(world: World, bad: Any) -> None:
    world.local_market("../elsewhere", bad)
    result = launch.prepare(world.vault, world.env, available=lambda: True, self_test=lambda _p: None)
    assert result.status == "enforced", result.reason
    assert world.denied(world.market / "anything")
    assert world.denied(world.market.parent / "elsewhere" / "x")
    assert "is protected" in world.notes()


@pytest.mark.parametrize("bad", [["directory"], {}, None, 3], ids=repr)
def test_a_marketplace_entry_that_cant_be_used_is_protected_whole(world: World, bad: Any) -> None:
    listing = world.local_market("./one")
    entry = {"m": {"source": {"source": bad, "path": str(world.market)}}}
    world.registry()
    for path in (world.store / "known_marketplaces.json", world.vault / ".claude" / "settings.json"):
        world.json(path, entry if path.parent == world.store else {"extraKnownMarketplaces": entry})
        assert world.denied(world.market / "anything")
        assert "can't be used" in world.notes()
        path.write_text("{}")
    assert listing.exists() and not world.denied(world.market / "anything")


@pytest.mark.parametrize("bad", BAD, ids=repr)
def test_an_odd_path_anywhere_stops_no_run(world: World, bad: Any) -> None:
    world.json(world.store / "known_marketplaces.json", {"m": {"source": {"source": "directory", "path": bad}}})
    world.json(world.store / "installed_plugins.json", {"plugins": {"p@m": [{"installPath": bad}]}})
    env = {"CLAUDE_CODE_PLUGIN_DIRS": bad, "CLAUDE_CODE_PLUGIN_CACHE_DIR": bad}
    world.json(world.claude / "settings.json", {"env": env, "extraKnownMarketplaces": bad})
    result = launch.prepare(world.vault, world.env, available=lambda: True, self_test=lambda _p: None)
    assert result.status == "enforced", result.reason
    assert "can't" in world.notes()


def test_a_marketplace_with_too_many_plugins_is_protected_whole(world: World) -> None:
    world.local_market(*(f"./p{i}" for i in range(plugin_folders.MAX_LISTED + 1)), "../outside")
    assert world.denied(world.market / "anything")
    assert world.denied(world.market.parent / "outside" / "x")
    assert len(hook_paths.plugin_scan(world.vault, world.env).places()) < 10


def test_a_failure_while_keeping_the_list_stops_no_run(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_a: object, **_k: object) -> None:
        raise KeyError("odd")

    monkeypatch.setattr(plugin_folders, "Scan", broken)
    assert launch.prepare(world.vault, {**world.env, launch.ENV_SWITCH: "off"}).status == "off"
    assert "[scout:plugin-folders]" in capsys.readouterr().err
    assert "couldn't check" in world.notes()


# -- what runs write in stays theirs ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel",
    [
        "vault", "vault/knowledge-base", "vault/.scout-logs", "home/.scout-worktrees", "home/.scout-worktrees/x",
        "home/.claude/projects", "home/.claude/projects/p", "home",
    ],
)  # fmt: skip
def test_a_link_to_where_runs_write_protects_only_what_names_a_plugin(world: World, rel: str) -> None:
    target = world.home.parent / rel
    target.mkdir(parents=True, exist_ok=True)
    world.local_market("./one")
    one = world.market / "one"
    one.mkdir()
    (one / "x").symlink_to(target)
    assert not world.denied(target / "clone" / "a.md")
    for part in (".claude-plugin/plugin.json", "hooks/hooks.json", "SKILL.md", "bin/x", ".mcp.json"):
        assert world.denied(target / part), part
    assert world.denied(one / "x")
    assert str(target) in world.notes()


def test_the_folder_a_link_names_is_not_the_link(world: World) -> None:
    """The link's own name is protected; the notes folder it leads to can still be touched as a folder."""
    world.local_market("./one")
    notes = world.vault / "knowledge-base"
    notes.mkdir()
    (world.market / "one").symlink_to(notes)
    assert not world.denied(notes)
    assert sbx.decide(sbx.build_rules(world.vault, world.env), str(world.market / "one")) == "deny"


def test_a_link_to_one_file_runs_write_is_left_to_them(world: World) -> None:
    world.local_market("./one")
    one = world.market / "one"
    one.mkdir()
    for name in (".scout-logs/run.log", "script.sh"):
        (world.vault / name).parent.mkdir(exist_ok=True)
        (world.vault / name).write_text("x")
        (one / Path(name).name).symlink_to(world.vault / name)
    assert not world.denied(world.vault / ".scout-logs" / "run.log")
    assert world.denied(world.vault / "script.sh")
    assert "run.log" in world.notes()


def test_a_temp_folder_is_never_protected_whole(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    temp = world.home.parent / "temp"
    (temp / "one").mkdir(parents=True)
    world.env["TMPDIR"] = str(temp)
    world.registry(market={"source": "directory", "path": str(temp)})
    assert not world.denied(temp / "x")
    assert world.denied(temp / ".claude-plugin" / "marketplace.json")


def test_every_default_part_of_a_plugin_is_protected_in_a_broad_folder(world: World) -> None:
    world.registry(market={"source": "directory", "path": str(world.vault)})
    parts = (
        ".claude-plugin", "hooks", "commands", "agents", "skills", "output-styles", "workflows", "themes", "monitors",
        "bin", "SKILL.md", ".mcp.json", ".lsp.json",
    )  # fmt: skip
    for part in parts:
        assert world.denied(world.vault / part), part


def test_a_folder_is_the_same_in_any_case_and_unicode_form(world: World) -> None:
    root = world.home.parent / unicodedata.normalize("NFC", "Café")
    vault = root / "vault"
    vault.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(vault)], check=True)
    world.vault = vault
    spelled = world.home.parent / unicodedata.normalize("NFD", "cAFÉ")
    if not spelled.exists():
        pytest.skip("this disk tells the two spellings apart")
    world.registry(market={"source": "directory", "path": str(spelled)})
    assert not world.denied(vault / "notes" / "a.md")


# -- what was last read ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("closed", ["code", "code/market", "code/market/one"])
def test_what_a_links_target_was_is_kept_while_its_folder_cant_be_listed(world: World, closed: str) -> None:
    if os.getuid() == 0:
        pytest.skip("root lists any folder")
    world.local_market("./one")
    out = world.home / "out"
    out.mkdir()
    (world.market / "one").mkdir()
    (world.market / "one" / "hooks").symlink_to(out)
    launch.remember_plugin_folders(world.vault, world.env)
    folder = world.home / closed
    folder.chmod(0)
    try:
        for _ in range(2):  # kept again by a run in that state
            assert world.denied(out / "x")
            launch.remember_plugin_folders(world.vault, world.env)
        assert "can't be" in world.notes()
    finally:
        folder.chmod(0o755)
    (world.market / "one" / "hooks").unlink()  # the owner's change, once it can be read again
    launch.remember_plugin_folders(world.vault, world.env)
    assert not world.denied(out / "x")


def test_a_hook_takes_links_from_the_runs_start(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.local_market("./one")
    out = world.home / "out"
    out.mkdir()
    (world.market / "one" / "deep").mkdir(parents=True)
    (world.market / "one" / "deep" / "x").symlink_to(out)
    launch.remember_plugin_folders(world.vault, world.env)
    monkeypatch.setattr(plugin_folders.Scan, "_follow", lambda *_a: pytest.fail("a hook looked through a folder"))
    hook_paths._ROOTS_CACHE.clear()
    assert hook_paths.protected_write(out / "y", world.vault, world.env) == hook_paths.PLUGIN_FOLDERS


def test_a_marketplace_taken_out_of_the_vaults_settings_is_released(world: World) -> None:
    """The vault has no list of marketplaces of its own, so a missing one there means nothing."""
    world.local_market("./one")
    world.registry()
    entry = {"m": {"source": {"source": "directory", "path": str(world.market)}}}
    settings = world.json(world.vault / ".claude" / "settings.json", {"extraKnownMarketplaces": entry})
    launch.remember_plugin_folders(world.vault, world.env)
    assert world.denied(world.market / "one" / "x")
    settings.write_text("{}")
    (world.vault / ".claude" / "plugins").mkdir()
    assert not world.denied(world.market / "one" / "x")
    assert world.notes() == ""


def test_two_vaults_keep_their_own_lists(world: World, tmp_path: Path) -> None:
    world.local_market("./one")
    store = hook_paths.plugin_folders_store_path(world.env)
    other = tmp_path / "other"
    other.mkdir()
    launch.remember_plugin_folders(world.vault, world.env)
    launch.remember_plugin_folders(other, world.env)
    assert plugin_folders.load(store, world.vault).markets and plugin_folders.load(store, other).markets
    other.rmdir()
    world.registry()
    launch.remember_plugin_folders(world.vault, world.env)
    assert not plugin_folders.load(store, world.vault).markets and not plugin_folders.load(store, other).markets


# -- where the lists are, and how they spell a folder ----------------------------------------------------------------


@pytest.mark.parametrize("rel", ["lists/market.json", ".claude-plugin/team.json"])
def test_a_marketplace_file_starts_two_folders_up(world: World, rel: str) -> None:
    listing = world.json(world.market / rel, {"plugins": [{"name": "one", "source": "./one"}]})
    world.registry(market={"source": "file", "path": str(listing)})
    assert world.denied(listing)
    assert world.denied(world.market / "one" / "x")
    assert not world.denied(world.market / "other" / "x")
    listing.write_text("{")
    assert world.denied(world.market / "other" / "x")


def test_a_marketplace_known_only_by_where_it_is_installed_is_protected(world: World) -> None:
    world.local_market("./one")
    entry = {"m": {"source": {"source": "github", "repo": "example/x"}, "installLocation": str(world.market)}}
    world.json(world.store / "known_marketplaces.json", entry)
    assert world.denied(world.market / "one" / "x")


def test_a_marketplace_in_the_local_settings_is_protected(world: World) -> None:
    world.local_market("./one")
    world.registry()
    entry = {"m": {"source": {"source": "directory", "path": str(world.market)}}}
    world.json(world.vault / ".claude" / "settings.local.json", {"extraKnownMarketplaces": entry})
    assert world.denied(world.market / "one" / "x")


def test_a_relative_path_in_the_vaults_settings_starts_at_the_vault(world: World) -> None:
    entry = {"m": {"source": {"source": "directory", "path": "../code/market"}}}
    world.market = world.vault.parent / "code" / "market"
    world.local_market("./one")
    world.registry()
    world.json(world.vault / ".claude" / "settings.json", {"extraKnownMarketplaces": entry})
    assert world.denied(world.market / "one" / "x")


def test_a_plugin_source_spelled_as_an_object_is_protected(world: World) -> None:
    world.local_market({"source": "directory", "path": "./one"})
    assert world.denied(world.market / "one" / "x")
    assert not world.denied(world.market / "other")


def test_a_list_too_big_to_be_one_is_not_read(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.local_market("./one")
    listing = world.market / ".claude-plugin" / "marketplace.json"
    assert not world.denied(world.market / "other")
    monkeypatch.setattr(plugin_folders, "MAX_JSON", 2000)
    listing.write_text(listing.read_text().ljust(2000))
    assert not world.denied(world.market / "other")
    listing.write_text(listing.read_text() + " ")
    assert world.denied(world.market / "other")


def test_tilde_means_every_home(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_paths, "account_home", lambda: world.home)
    world.local_market("./one")
    world.registry()
    entry = {"m": {"source": {"source": "directory", "path": "~/code/market"}}}
    env = {"CLAUDE_CODE_PLUGIN_DIRS": "~/more"}
    world.json(world.claude / "settings.json", {"extraKnownMarketplaces": entry, "env": env})
    run_home = world.home.parent / "run-home"
    run_home.mkdir()
    world.env["HOME"] = str(run_home)
    assert world.denied(world.market / "one" / "x")
    assert world.denied(world.home / "more" / "x")


def test_a_store_kept_elsewhere_and_seed_folders_are_protected(world: World) -> None:
    store, seed = world.home / "store", world.home / "seed"
    world.local_market("./one")
    world.registry()
    world.json(store / "known_marketplaces.json", {"m": {"source": {"source": "directory", "path": str(world.market)}}})
    world.env["CLAUDE_CODE_PLUGIN_CACHE_DIR"] = str(store)
    world.env["CLAUDE_CODE_PLUGIN_SEED_DIR"] = f"{seed}{os.pathsep}{seed}2"
    for path in (
        store / "known_marketplaces.json", store / "cache" / "m" / "p" / "x", world.market / "one" / "x", seed / "x",
        world.home / "seed2" / "x",
    ):  # fmt: skip
        assert world.denied(path), path
    assert not world.denied(store / "data" / "p" / "x")


@pytest.mark.parametrize("name", ["PLUGIN_DIRS_ENV", "SEED_DIRS_ENV", "CACHE_DIR_ENV"])
def test_a_hook_sees_a_variable_that_changes(world: World, name: str) -> None:
    variable = getattr(plugin_folders, name)
    path = world.home / "later" / "cache" / "x"
    hook_paths._ROOTS_CACHE.clear()
    assert hook_paths.protected_write(path, world.vault, world.env) is None
    assert hook_paths.protected_write(path, world.vault, {**world.env, variable: str(world.home / "later")})


def test_a_marketplace_in_the_stores_data_folder_is_protected(world: World) -> None:
    """Plugins keep their state there, so runs may write the rest of it."""
    world.market = world.store / "data" / "market"
    world.local_market("./one")
    path = str(world.market / "one" / "x")
    assert sbx.decide(sbx.build_rules(world.vault, world.env), path) == "deny"
    assert sbx.decide(sbx.build_rules(world.vault, world.env), str(world.store / "data" / "p" / "x")) == "allow"


# -- a .claude folder below the vault's top --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rel", "refused"),
    [
        ("projects/.claude", True),
        ("projects/one/.claude/skills/x/SKILL.md", True),
        ("projects/one/.Claude/agents/x.md", True),
        ("projects/one/new/deep/.claude/anything", True),
        (".claude/skills/x/SKILL.md", True),
        ("projects/one/claude/skills/x.md", False),
        ("projects/one/.claudette/x.md", False),
        ("projects/one/a.claude/x.md", False),
    ],
)
def test_a_claude_folder_at_any_depth_is_the_owners(world: World, rel: str, refused: bool) -> None:
    (world.vault / "projects" / "one").mkdir(parents=True)
    assert world.denied(world.vault / rel) is refused
    form = hook_paths.protected_write(world.vault / rel, world.vault, world.env)
    assert form == (hook_paths.AGENT_SETTINGS if refused else None)


def test_a_link_to_one_is_the_same_folder(world: World) -> None:
    (world.vault / "projects" / ".claude").mkdir(parents=True)
    (world.vault / "short").symlink_to(world.vault / "projects" / ".claude")
    form = hook_paths.protected_write(world.vault / "short" / "agents" / "x.md", world.vault, world.env)
    assert form == hook_paths.AGENT_SETTINGS


def test_another_projects_folder_outside_the_vault_stays_writable(world: World) -> None:
    """A clone of a repository that holds one, in a scratch folder."""
    assert not world.denied(world.home / "clone" / ".claude" / "skills" / "x" / "SKILL.md")


def test_a_vault_that_is_itself_below_a_claude_folder_stays_writable(world: World) -> None:
    world.vault = world.home / "x" / ".claude" / "worktrees" / "vault"
    (world.vault / "projects").mkdir(parents=True)
    assert not world.denied(world.vault / "projects" / "a.md")


# -- what Claude Code reads beside its own settings ------------------------------------------------------------------

USER_PARTS = (*plugin_folders.CONFIG_PARTS, "settings.json", "settings.local.json", "plugins")


@pytest.mark.parametrize("name", USER_PARTS)
def test_what_claude_reads_beside_the_settings_is_the_owners(world: World, name: str) -> None:
    config = world.home / "config"
    world.env["CLAUDE_CONFIG_DIR"] = str(config)
    for base in (world.claude, config):
        assert world.denied(base / name), base
        if "." not in name:
            assert world.denied(base / name / "x" / "SKILL.md"), base
        assert hook_paths.protected_write(base / name, world.vault, world.env) == hook_paths.AGENT_SETTINGS


@pytest.mark.parametrize("name", sbx.CLAUDE_HOME_CARVE_DIRS)
def test_what_a_session_writes_there_stays_writable(world: World, name: str) -> None:
    path = str(world.claude / name / "x")
    assert sbx.decide(sbx.build_rules(world.vault, world.env), path) == "allow"
    if not name.startswith("plugins/"):  # the hooks refuse every file tool and command in the plugin store
        assert hook_paths.protected_write(path, world.vault, world.env) is None


def test_a_config_folder_that_is_a_link_is_protected_at_both_ends(world: World) -> None:
    real = world.home / "dotfiles" / "claude"
    real.parent.mkdir()
    world.claude.rename(real)
    world.claude.symlink_to(real)
    for base in (world.claude, real):
        assert world.denied(base / "skills" / "x" / "SKILL.md"), base
        assert world.denied(base / "CLAUDE.md"), base


def test_a_skills_folder_linked_to_where_runs_write_doesnt_close_it(world: World) -> None:
    notes = world.vault / "knowledge-base"
    notes.mkdir()
    (world.claude / "skills").symlink_to(notes)
    assert world.denied(world.claude / "skills")
    assert not world.denied(notes / "a.md")


# -- where runs write is a folder, not a link in its place -----------------------------------------------------------


@pytest.mark.parametrize(
    "name", [*(f"vault/{n}" for n in hook_paths.RUN_FOLDERS), "home/.claude/projects", "home/.claude/plugins/data"]
)
def test_a_link_in_place_of_a_folder_runs_write_in_opens_nothing(world: World, name: str) -> None:
    world.local_market("./one")
    one = world.market / "one"
    one.mkdir()
    (world.home.parent / name).symlink_to(one)
    assert world.denied(one / "x")


def test_a_link_in_place_of_the_temp_folder_opens_nothing(world: World) -> None:
    world.local_market("./one")
    one = world.market / "one"
    (one / "deep").mkdir(parents=True)
    temp = world.home.parent / "temp"
    temp.symlink_to(one)
    for tmpdir in (temp, temp / "deep"):
        world.env["TMPDIR"] = str(tmpdir)
        assert world.denied(one / "x") and world.denied(one / "deep" / "x")


def test_the_systems_own_links_dont_hide_a_temp_folder(tmp_path: Path) -> None:
    for path in ("/tmp", "/var/tmp"):
        assert hook_paths._is_itself(Path(path)), path
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    assert hook_paths._is_itself(tmp_path.resolve() / "real") and not hook_paths._is_itself(tmp_path / "link")


def test_the_folders_runs_keep_records_in_are_never_moved(world: World) -> None:
    rules = sbx.build_rules(world.vault, world.env)
    for folder in (world.vault / ".scout-logs", world.claude / "projects", world.store / "data"):
        assert sbx.decide(rules, str(folder), "unlink") == "deny"
        assert sbx.decide(rules, f"{folder}/x") == "allow" == sbx.decide(rules, f"{folder}/x", "unlink")


# -- a link where a component is read --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("link", "target", "read"),
    [
        ("home/.claude/skills", "vault/skills", "foo/SKILL.md"),
        ("home/.claude/skills/foo", "vault/skills/foo", "reference.md"),
        ("home/.claude/commands", "vault/commands", "x.md"),
        ("home/.claude/commands/team/a", "vault/commands", "b/x.md"),
        ("home/.claude/skills", "home/.scout-worktrees/x/skills", "foo/SKILL.md"),
        ("home/code/market/one/hooks", "vault/tools/hooks", "hooks.json"),
        ("home/code/market/one/skills", "vault/skills", "bar/SKILL.md"),
        ("home/code/market/one/commands/x", "vault/one-skill", "x.md"),
        ("home/code/market/one/Skills", "vault/skills", "bar/SKILL.md"),
        ("home/code/market/one/hooks/lib/x", "vault/lib", "run.sh"),
        ("home/code/market/one/output-styles/a/b", "vault/styles", "s.md"),
        ("home/.claude/skills/foo/scripts", "vault/scripts-of-a-skill", "go.sh"),
    ],
)
def test_a_linked_component_in_the_vault_is_protected_whole(world: World, link: str, target: str, read: str) -> None:
    root = world.home.parent
    world.local_market("./one")
    (root / target / read).parent.mkdir(parents=True)
    (root / target / read).write_text("x")
    (root / link).parent.mkdir(parents=True, exist_ok=True)
    (root / link).symlink_to(root / target)
    assert world.denied(root / target / read)
    assert not world.denied(root / target.split("/")[0] / "notes.md")
    assert f"{root / target}, so runs can't write there" in world.notes()


@pytest.mark.parametrize("how", ["listed", "plugin-dirs", "installed"])
@pytest.mark.parametrize("target", ["home/.scout-worktrees/dev/plugin", "vault/plugins/one"])
def test_a_plugin_folder_that_is_a_link_where_runs_write_is_protected_whole(
    world: World, how: str, target: str
) -> None:
    plugin = world.home.parent / target
    (plugin / "scripts").mkdir(parents=True)
    link = {"listed": world.market / "one", "plugin-dirs": world.home / "dev-plugin"}.get(
        how, world.store / "cache" / "m" / "p" / "1.0"
    )
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(plugin)
    if how == "listed":
        world.local_market("./one")
    elif how == "plugin-dirs":
        world.env["CLAUDE_CODE_PLUGIN_DIRS"] = str(link)
    else:
        world.json(world.store / "installed_plugins.json", {"plugins": {"p@m": [{"installPath": str(link)}]}})
    for rel in ("scripts/h.sh", "hooks/hooks.json", "x"):  # a hook can run anything in its plugin's folder
        assert world.denied(plugin / rel), rel
    assert not world.denied(plugin.parent / "other.md")
    if how != "plugin-dirs":  # the doctor reads its own environment
        assert f"{plugin}, so runs can't write there" in world.notes()


def test_a_link_in_a_plugin_but_no_component_protects_only_what_names_one(world: World) -> None:
    world.local_market("./one")
    (world.market / "one" / "data").mkdir(parents=True)
    (world.vault / "out").mkdir()
    (world.market / "one" / "data" / "out").symlink_to(world.vault / "out")
    assert not world.denied(world.vault / "out" / "a.md")
    assert world.denied(world.vault / "out" / "hooks" / "hooks.json")


@pytest.mark.parametrize("name", ["knowledge-base", "action-items", ".scout-logs", ""])
def test_a_linked_component_never_closes_what_every_run_writes(world: World, name: str) -> None:
    target = world.vault / name
    target.mkdir(exist_ok=True)
    (world.claude / "skills").mkdir()
    (world.claude / "skills" / "kb").symlink_to(target)
    assert not world.denied(target / "a.md")
    assert world.denied(target / "SKILL.md")


def test_a_link_that_closes_a_folder_many_programs_use_is_said(world: World) -> None:
    world.local_market("./one")
    (world.market / "one").mkdir()
    for name in ("Library", ".cache", "mine"):
        (world.home / name).mkdir()
        (world.market / "one" / name).symlink_to(world.home / name)
    notes = world.notes()
    for name in ("Library", ".cache"):
        assert world.denied(world.home / name / "x") and f"{world.home / name}, so runs can't write there" in notes
    assert str(world.home / "mine") not in notes


def test_the_owner_can_mark_a_links_warning_reviewed_and_no_other(world: World) -> None:
    world.local_market("./one")
    (world.market / "one").symlink_to(world.vault)
    (world.claude / "settings.json").write_text("{")
    warnings, links = bootstrap_doctor._check_plugin_folders(vault=world.vault, home=world.home)
    assert [str(world.vault) in line for line in links] == [True]
    assert len(warnings) == 1 and "settings.json" in warnings[0]


# -- limits ----------------------------------------------------------------------------------------------------------


def linked(world: World, count: int, to: str, below: str = "") -> Path:
    """A plugin with ``count`` links, each to a file or folder of its own outside it, or into the plugin itself."""
    world.local_market("./one")
    one = world.market / "one"
    (one / "real").mkdir(parents=True)
    for n in range(count):
        target = one / "real"
        if to != "inside":
            target = world.home / "out" / below / f"t{n}"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.mkdir() if to == "folder" else target.write_text("x")
        (one / f"l{n}").symlink_to(target)
    return one


def places(world: World) -> list[plugin_folders.Place]:
    return hook_paths.plugin_scan(world.vault, world.env).places()


def test_links_that_stay_inside_a_plugin_add_nothing(world: World) -> None:
    linked(world, 50, "inside")
    installed = world.store / "cache" / "m" / "p" / "1"
    (installed / "node_modules" / ".bin").mkdir(parents=True)
    for n in range(50):
        (installed / "node_modules" / ".bin" / f"t{n}").symlink_to("../x")
    world.json(world.store / "installed_plugins.json", {"plugins": {"p@m": [{"installPath": str(installed)}]}})
    assert {Path(p.path) for p in places(world)} == {world.market / ".claude-plugin", world.market / "one"}


@pytest.mark.parametrize("limit", ["MAX_PLACES", "MAX_BYTES", "MAX_NAMES"])
def test_folders_come_first_when_there_are_too_many_places(
    world: World, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    linked(world, 60, "file")
    for n in range(5):
        (world.home / f"d{n}").mkdir()
        (world.market / "one" / f"z{n}").symlink_to(world.home / f"d{n}")
    every = places(world)
    assert len(every) == 67 and "left out" not in world.notes()
    # about half of them, whatever the length of the temp folder's path
    half = {"MAX_PLACES": 40, "MAX_BYTES": sum(len(p.path) for p in every[:40]), "MAX_NAMES": len(every[0].path) + 200}
    monkeypatch.setattr(plugin_folders, limit, half[limit])
    some = places(world)
    assert 7 < len(some) <= 60 and some == every[: len(some)]
    assert [p.tree for p in some] == [True] * 7 + [False] * (len(some) - 7)
    assert f"{67 - len(some)} left out" in world.notes()  # the doctor asks for the places itself


def test_only_what_fits_is_kept_for_next_time(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    linked(world, 30, "file")
    monkeypatch.setattr(plugin_folders, "MAX_PLACES", 10)
    launch.remember_plugin_folders(world.vault, world.env)
    kept = plugin_folders.load(hook_paths.plugin_folders_store_path(world.env), world.vault)
    assert sum(len(places) for places in kept.links.values()) <= 10
    assert {p.path for places in kept.links.values() for p in places} == {p.path for p in places(world)}


def test_the_size_counts_the_folders_above_each_place_once() -> None:
    def fit(*paths: str) -> int:
        return plugin_folders._that_fit([plugin_folders.Place(p, True) for p in paths])

    for limit, value in (("MAX_BYTES", len("/aa/bb/c/aa/bb/aa/aa/bb/d")), ("MAX_NAMES", len("/aa/bb/c/d"))):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(plugin_folders, limit, value)
            assert fit("/aa/bb/c", "/aa/bb/d") == 2 and fit("/aa/bb/c", "/aa/xx/d") == 1
            assert fit("/aa/bb/c", "/aa/bb/d", "/e") == 2


def test_the_time_for_all_of_it_is_checked_between_links(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    one = linked(world, 200, "folder")
    now = [0.0]

    def clock() -> float:
        now[0] += plugin_folders.MAX_SECONDS / 100
        return now[0]

    monkeypatch.setattr(plugin_folders.time, "monotonic", clock)
    looked = []
    real = plugin_folders.Scan._resolve
    monkeypatch.setattr(plugin_folders.Scan, "_resolve", lambda self, p: looked.append(p) or real(self, p))
    scan = hook_paths.plugin_scan(world.vault, world.env)
    assert str(one) in {p.path for p in scan.places()}
    assert len(looked) < 120 and len([n for n in scan.notes if "may be missed" in n]) == 1


def test_what_a_session_reads_first_is_looked_at_first(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    linked(world, 0, "file")
    for n in range(30):
        (world.market / "one" / f"f{n}").write_text("x")
    skill = world.home / "dot" / "skill"
    skill.mkdir(parents=True)
    (world.claude / "skills").mkdir()
    (world.claude / "skills" / "one").symlink_to(skill)
    monkeypatch.setattr(plugin_folders, "MAX_TOTAL", 10)
    assert world.denied(skill / "SKILL.md") and "may be missed" in world.notes()


def test_a_hook_looks_at_less(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    one = linked(world, 0, "file")
    for n in range(30):
        (one / f"f{n}").write_text("x")
    monkeypatch.setattr(plugin_folders, "HOOK_ENTRIES", 10)

    def short(quick: bool) -> bool:
        return any("may be missed" in n for n in hook_paths.plugin_scan(world.vault, world.env, quick=quick).notes)

    assert short(quick=True) and not short(quick=False)
    monkeypatch.setattr(plugin_folders, "HOOK_ENTRIES", 100)
    assert not short(quick=True)
    monkeypatch.setattr(plugin_folders, "HOOK_SECONDS", -1.0)
    assert short(quick=True) and not short(quick=False)


def test_a_git_folder_isnt_looked_through(world: World) -> None:
    one = linked(world, 0, "file")
    out = world.home / "out"
    out.mkdir()
    (one / ".git").mkdir()
    (one / ".git" / "x").symlink_to(out)
    assert not world.denied(out / "y") and world.denied(one / ".git" / "config")


def test_a_review_of_many_links_names_each(world: World) -> None:
    world.local_market("./one")
    (world.market / "one").mkdir()
    for n in range(bootstrap_doctor.MAX_PLUGIN_FOLDER_LINES + 2):
        (world.vault / f"v{n}").mkdir()
        (world.market / "one" / f"l{n}").symlink_to(world.vault / f"v{n}")
    _, links = bootstrap_doctor._check_plugin_folders(vault=world.vault, home=world.home)
    assert len(links) == bootstrap_doctor.MAX_PLUGIN_FOLDER_LINES + 1 and "and 2 more" in links[-1]
    assert all(str(world.vault / f"v{n}") in "\n".join(links) for n in range(7))


def test_a_used_up_limit_is_said_once(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.local_market("./one", "./two")
    for name in ("one", "two"):
        (world.market / name / "deep").mkdir(parents=True)
    monkeypatch.setattr(plugin_folders, "MAX_TOTAL", 1)
    assert world.notes().count("may be missed") == 1
    assert world.denied(world.market / "one" / "x") and world.denied(world.market / "two" / "x")
