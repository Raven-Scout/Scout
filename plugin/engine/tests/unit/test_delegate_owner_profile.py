"""``profile: owner``: a delegate that is the owner's own always-on agent (a Claude Duet session, say).

A plain delegate is a narrower reader: it never sees a local-only path, and a private note only with
``include_private: true``. The owner's own agent reads as the owner instead: private notes and the
paths the overlay keeps home (``local_only_add``, such as a ``personal/`` kept off Agnes) included,
never machine plumbing (``local_only.always``), the phone inbox, a shared-in note, an agent's
unpromoted text or its own ``never`` globs. Over the privacy fixture vault, where ``trading/**`` is
the overlay's local-only path.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from scout.cli import app
from scout.kb import agent_query as aq
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.privacy import Label, policy_from_config_text, policy_from_overlay, visible_to
from tests.unit.privacy_vault_helpers import CANARIES, build_privacy_vault

runner = CliRunner()
OWNER = "delegate:me"
FENCED = "delegate:me-fenced"
PLAIN = "delegate:duet"
TRADING = "trading/positions.md"
SAM = "knowledge-base/people/sam.md"
PERMIT = "knowledge-base/personal/task-renew-permit.md"
INBOX = ".scout-inbox/phone-notifications-2026-10-01.jsonl"

DELEGATES_BLOCK = """\
  delegates:
    me:
      profile: owner
    me-fenced:
      profile: owner
      never: ["trading/**", "knowledge-base/personal/**"]
    duet:
      include_private: true
"""


def _label(path: str, visibility: str = "normal", local_only: bool = False, **kw: Any) -> Label:
    return Label(path=path, visibility=visibility, visibility_source="frontmatter", local_only=local_only, **kw)  # type: ignore[arg-type]


POLICY = policy_from_overlay(
    {
        "local_only_add": ["trading/**"],
        "delegates": {
            "me": {"profile": "owner"},
            "me-fenced": {"profile": "owner", "never": ["trading/**"]},
            "duet": {"include_private": True, "never": ["knowledge-base/health/**"]},
        },
    }
)


# ----- the policy key ------------------------------------------------------------------------


def test_profile_and_never_parse() -> None:
    rules = {d.id: d for d in POLICY.delegates}
    assert rules["me"].owner and rules["me"].sees_private and not rules["me"].include_private
    assert rules["me-fenced"].never == ("trading/**",)
    assert not rules["duet"].owner and rules["duet"].sees_private
    assert rules["duet"].never == ("knowledge-base/health/**",)
    assert POLICY.warnings == ()


@pytest.mark.parametrize("value", ["Owner", "admin", True, ["owner"], None])
def test_any_other_profile_is_a_plain_delegate_with_a_warning(value: Any) -> None:
    policy = policy_from_overlay({"delegates": {"me": {"profile": value}}})
    (rule,) = policy.delegates
    assert rule.profile == "delegate" and not rule.owner and not rule.sees_private
    assert "privacy-overlay-invalid" in policy.warnings


def test_a_quoted_owner_is_still_the_word() -> None:
    """A string can't be misread the way ``yes`` reads as true: ``"owner"`` and ``owner`` are the same word."""
    policy = policy_from_config_text('privacy:\n  delegates:\n    me:\n      profile: "owner"\n')
    assert policy.delegates[0].owner and policy.warnings == ()


@pytest.mark.parametrize("value", ["trading/**", [""], [1], {"glob": "x"}])
def test_a_bad_never_list_hides_everything_from_that_delegate(value: Any) -> None:
    policy = policy_from_overlay({"delegates": {"me": {"profile": "owner", "never": value}}})
    assert policy.delegates[0].never == ("**",)
    assert "privacy-overlay-invalid" in policy.warnings
    for label in (_label("a.md"), _label("knowledge-base/people/sam.md", "private")):
        assert not visible_to(label, OWNER, policy)


def test_the_policy_json_names_profile_and_never_only_when_set() -> None:
    delegates = POLICY.to_json()["delegates"]
    assert delegates["me"] == {"include_private": False, "profile": "owner"}
    assert delegates["me-fenced"] == {"include_private": False, "profile": "owner", "never": ["trading/**"]}
    assert delegates["duet"] == {"include_private": True, "never": ["knowledge-base/health/**"]}
    plain = policy_from_overlay({"delegates": {"grok": {}}}).to_json()["delegates"]
    assert plain == {"grok": {"include_private": False}}  # other vaults' policy hash stays as it was


def test_an_unreadable_config_lists_no_owner_agent() -> None:
    """While the config doesn't load, only what narrows applies: no delegate at all, so no owner's agent."""
    policy = policy_from_config_text("privacy:\n  delegates:\n    me:\n      profile: owner\n  bad: [\n")
    assert policy.delegates == ()


# ----- visible_to ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reader", "label", "seen"),
    [
        (OWNER, _label("a.md"), True),
        (OWNER, _label(SAM, "private"), True),
        (OWNER, _label(TRADING, local_only=True), True),  # the overlay's local_only_add
        (OWNER, _label(TRADING, "private", local_only=True), True),
        (OWNER, _label(".scout-state/link.json", local_only=True), False),  # plumbing
        (OWNER, _label(".env.local", local_only=True), False),
        (OWNER, _label(".claude/settings.json", local_only=True), False),
        (OWNER, _label(INBOX, "private"), False),  # the phone inbox
        (OWNER, _label(".scout-inbox/agents/duet/x.md", "private", local_only=True), False),
        (OWNER, _label("a.md", shared_source=True), False),  # someone else's shared note
        (OWNER, _label("knowledge-base/from-agents/me/x.md", delegate_source=True), False),
        (OWNER, _label("a.md", delegate_scope=("duet",)), False),
        (OWNER, _label("a.md", delegate_scope=("me",)), True),
        (FENCED, _label(TRADING, local_only=True), False),  # its own never list
        (FENCED, _label(SAM, "private"), True),
        (PLAIN, _label(TRADING, local_only=True), False),
        (PLAIN, _label("knowledge-base/health/a.md"), False),  # never works for a plain delegate too
        (PLAIN, _label(SAM, "private"), True),
    ],
)
def test_visible_to_for_the_owners_agent(reader: str, label: Label, seen: bool) -> None:
    assert visible_to(label, reader, POLICY) is seen


# ----- the read commands over the fixture vault -------------------------------------------------


@pytest.fixture(scope="module")
def shared_vault(tmp_path_factory: pytest.TempPathFactory) -> Path:
    vault = build_privacy_vault(tmp_path_factory.mktemp("kb-owner-profile"))
    config = vault / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + DELEGATES_BLOCK, encoding="utf-8")
    state = vault / ".scout-state"
    state.mkdir(exist_ok=True)
    (state / "plumbing.md").write_text("CANARY-PLUMBING-1Z\n", encoding="utf-8")
    return vault


@pytest.fixture
def vault(shared_vault: Path) -> Path:
    clear_frontmatter_cache()
    return shared_vault


def kb(vault: Path, *args: str, reader: str) -> Result:
    return runner.invoke(app, ["kb", *args, "--repo", str(vault)], env={"SCOUT_READER": reader})


def kb_json(vault: Path, *args: str, reader: str) -> Any:
    result = kb(vault, *args, "--json", reader=reader)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_the_owners_agent_reads_kept_home_and_private_notes(vault: Path) -> None:
    paths = {r["path"] for r in kb_json(vault, "files", reader=OWNER)}
    assert {TRADING, SAM, PERMIT} <= paths
    assert INBOX not in paths and not any(p.startswith(".scout-state/") for p in paths)
    got = kb_json(vault, "read", TRADING, reader=OWNER)
    assert got["label"]["local_only"] is True and CANARIES[TRADING] in got["content"]
    hits = {m["path"] for m in kb_json(vault, "search", "CANARY-PRIV", reader=OWNER)}
    assert {TRADING, SAM, PERMIT} <= hits and INBOX not in hits
    assert kb(vault, "read", ".scout-state/plumbing.md", reader=OWNER).exit_code == 3
    assert kb(vault, "read", INBOX, reader=OWNER).exit_code == 3


def test_its_never_list_and_a_plain_delegate_keep_the_old_lines(vault: Path) -> None:
    fenced = {r["path"] for r in kb_json(vault, "files", reader=FENCED)}
    assert SAM in fenced and TRADING not in fenced and PERMIT not in fenced
    assert kb(vault, "read", PERMIT, reader=FENCED).exit_code == 3
    plain = {r["path"] for r in kb_json(vault, "files", reader=PLAIN)}
    assert SAM in plain and PERMIT in plain and TRADING not in plain


def test_query_info_names_the_owners_agent(vault: Path) -> None:
    out = runner.invoke(app, ["query", "info", "--as", "me", "--repo", str(vault)], env={})
    assert out.exit_code == 0, out.output
    view = json.loads(out.stdout)["results"]["view"]
    assert view == {"kind": "delegate", "includes_private": True, "profile": "owner"}
    text = runner.invoke(app, ["query", "info", "--as", "me", "--text", "--repo", str(vault)], env={})
    assert text.stdout.startswith("view: delegate, as the owner's own agent")
    assert aq.view_of(PLAIN, vault) == {"kind": "delegate", "includes_private": True}
