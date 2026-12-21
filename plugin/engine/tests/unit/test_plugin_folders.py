"""The folders Claude Code loads plugins from are a run's to read, never to write (scout.kb.plugin_folders)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scout.kb import hook_paths, plugin_folders
from scout.sandbox import launch
from scout.sandbox import profile as sbx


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
            if k not in ("CLAUDE_CONFIG_DIR", "GIT_DIR", "CLAUDE_CODE_PLUGIN_DIRS", launch.ENV_SWITCH)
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

    def denied(self, path: Path) -> bool:
        """Whether a run is refused a write to ``path``, asserting that the hooks and the sandbox agree."""
        hook_paths._ROOTS_CACHE.clear()
        hooks = hook_paths.protected_write(path, self.vault, self.env) is not None
        kernel = sbx.decide(sbx.build_rules(self.vault, self.env), str(path)) == "deny"
        assert hooks == kernel, (path, hooks, kernel)
        return hooks


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path.resolve())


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
    world.local_market({"source": "git-subdir", "url": "https://example.com/x.git", "path": "plugin"}, 7, None)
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
    assert str(world.market) in plugin_folders.load(store)[str(world.claude)]


@pytest.mark.parametrize("text", ["{", "[]", '{"schema": 9, "configs": {}}', '{"schema": 1, "configs": {"/c": 4}}'])
def test_a_damaged_saved_list_is_no_list(world: World, text: str) -> None:
    store = hook_paths.plugin_folders_store_path(world.env)
    store.write_text(text)
    assert plugin_folders.load(store) == {}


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
    if listed:
        rows = {"p@m": [{"installPath": str(linked)}], "q@m": {"installPath": str(holds)}, "r@m": ["odd"]}
        world.json(world.store / "installed_plugins.json", {"plugins": rows})
    assert world.denied(outside / "x")
    assert world.denied(part / "x")
    assert not world.denied(world.home / "work" / "other")


def test_a_linked_skill_folder_cant_become_a_plugin(world: World) -> None:
    plain, plugin = world.home / "skills" / "plain", world.home / "skills" / "plugin"
    plain.mkdir(parents=True)
    world.json(plugin / ".claude-plugin" / "plugin.json", {"name": "p"})
    (world.claude / "skills").mkdir()
    (world.claude / "skills" / "plain").symlink_to(plain)
    (world.claude / "skills" / "plugin").symlink_to(plugin)
    assert world.denied(plain / ".claude-plugin" / "plugin.json")
    assert not world.denied(plain / "SKILL.md")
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
    (world.market / "a-link").symlink_to(other)  # in a folder too broad to protect whole, so not followed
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
