"""The skills-only plugin in ``hosted-plugin/`` must stay inside the plugin directory's file rules.

Anthropic's plugin directory accepts command hooks, scripts and any file that isn't Markdown, text,
JSON, YAML or an image only from Verified organizations (found on 1 Dec 2026 against ``plugin/``). The
hosted plugin is the version that passes those rules: instructions plus the address of Scout's hosted
MCP server, nothing that runs on the user's computer. These tests fail the build if that changes.
"""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
HOSTED = REPO_ROOT / "hosted-plugin"

ALLOWED_SUFFIXES = {".md", ".txt", ".json", ".yaml", ".yml", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}


def _files() -> list[Path]:
    return sorted(p for p in HOSTED.rglob("*") if p.is_file())


def test_hosted_plugin_exists() -> None:
    assert (HOSTED / ".claude-plugin" / "plugin.json").is_file()


def test_only_directory_safe_file_types() -> None:
    bad = [str(p.relative_to(HOSTED)) for p in _files() if p.suffix.lower() not in ALLOWED_SUFFIXES]
    assert not bad, f"hosted-plugin/ may hold only Markdown, text, JSON, YAML and images: {bad}"


def test_no_executable_files() -> None:
    bad = [str(p.relative_to(HOSTED)) for p in _files() if p.stat().st_mode & 0o111]
    assert not bad, f"nothing in hosted-plugin/ may be executable: {bad}"


def test_no_hooks() -> None:
    manifest = json.loads((HOSTED / ".claude-plugin" / "plugin.json").read_text())
    assert "hooks" not in manifest
    assert not (HOSTED / "hooks").exists()


def test_manifest_has_no_version_yet() -> None:
    # Scout ships one version across its manifests (scout.scripts.versioning). Until the hosted plugin
    # joins that list, it carries none, so a release can't leave it behind.
    manifest = json.loads((HOSTED / ".claude-plugin" / "plugin.json").read_text())
    assert "version" not in manifest


def test_mcp_servers_are_remote_https_only() -> None:
    servers = json.loads((HOSTED / ".mcp.json").read_text())["mcpServers"]
    assert servers, "the hosted plugin points at Scout's hosted MCP server"
    for name, server in servers.items():
        assert server.get("type") == "http", f"{name}: only remote http servers, never a local command"
        assert "command" not in server and "args" not in server, f"{name}: no local command"
        assert str(server.get("url", "")).startswith("https://"), f"{name}: the address must be https"
