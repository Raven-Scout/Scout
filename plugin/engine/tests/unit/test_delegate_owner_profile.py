"""``profile: owner``: a delegate that is the owner's own always-on agent (a Claude Duet session, say).

A plain delegate is a narrower reader: it never sees a local-only path, and a private note only with
``include_private: true``. The owner's own agent reads as the owner instead: private notes and the
paths the overlay keeps home (``local_only_add``, such as a ``personal/`` kept off Agnes) included,
never machine plumbing (``local_only.always``), the phone inbox, a shared-in note, an agent's
unpromoted text or its own ``never`` globs. Over the privacy fixture vault, whose overlay keeps one folder home
(``local_only_add``: ``KEPT_HOME``'s); the pure policy tests use a made-up ``finance/**``.

``profile: owner`` in the config is half of it: a scheduled run can write the config (and commit it), so
the profile counts only with the owner's grant in the owner store (``scoutctl delegate trust <id>``,
:mod:`scout.kb.delegate_trust`), which only an owner session writes.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from scout import repo_sync as rs
from scout.cli import app
from scout.delegate_mirror import policy_document as mirror_policy_document
from scout.kb import agent_query as aq
from scout.kb import delegate_trust
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.privacy import (
    Label,
    Policy,
    load_policy,
    policy_from_config_text,
    policy_from_overlay,
    visible_to,
)
from tests.unit.privacy_vault_helpers import CANARIES, build_privacy_vault, commit_files

runner = CliRunner()
OWNER = "delegate:me"
FENCED = "delegate:me-fenced"
PLAIN = "delegate:duet"
# The fixture vault's kept-home note (local_only_add, not private), and its folder.
KEPT_HOME = next(p for p in CANARIES if p.endswith("/positions.md"))
KEPT_DIR = KEPT_HOME.split("/")[0]
FINANCE = "finance/ledger.md"  # a made-up kept-home note for the pure policy tests
SAM = "knowledge-base/people/sam.md"
PERMIT = "knowledge-base/personal/task-renew-permit.md"
INBOX = ".scout-inbox/phone-notifications-2026-10-01.jsonl"

DELEGATE_LINES = """\
  delegates:
    me:
      profile: owner
    me-fenced:
      profile: owner
      never: ["{kept}/**", "knowledge-base/personal/**"]
    duet:
      include_private: true
"""
DELEGATES_BLOCK = DELEGATE_LINES.format(kept=KEPT_DIR)


def _label(path: str, visibility: str = "normal", local_only: bool = False, **kw: Any) -> Label:
    return Label(path=path, visibility=visibility, visibility_source="frontmatter", local_only=local_only, **kw)  # type: ignore[arg-type]


def _trusted(policy: Policy) -> Policy:
    """``policy`` as :func:`load_policy` gives it once the owner has trusted every ``profile: owner`` delegate."""
    return dataclasses.replace(
        policy, delegates=tuple(dataclasses.replace(d, trusted=d.profile == "owner") for d in policy.delegates)
    )


UNTRUSTED = policy_from_overlay(
    {
        "local_only_add": ["finance/**"],
        "delegates": {
            "me": {"profile": "owner"},
            "me-fenced": {"profile": "owner", "never": ["finance/**"]},
            "duet": {"include_private": True, "never": ["knowledge-base/health/**"]},
        },
    }
)
POLICY = _trusted(UNTRUSTED)


# ----- the policy key ------------------------------------------------------------------------


def test_profile_and_never_parse() -> None:
    rules = {d.id: d for d in POLICY.delegates}
    assert rules["me"].owner and rules["me"].sees_private and not rules["me"].include_private
    assert rules["me-fenced"].never == ("finance/**",)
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
    assert policy.delegates[0].profile == "owner" and policy.warnings == ()


@pytest.mark.parametrize("value", ["finance/**", [""], [1], {"glob": "x"}])
def test_a_bad_never_list_hides_everything_from_that_delegate(value: Any) -> None:
    policy = _trusted(policy_from_overlay({"delegates": {"me": {"profile": "owner", "never": value}}}))
    assert policy.delegates[0].never == ("**",)
    assert "privacy-overlay-invalid" in policy.warnings
    for label in (_label("a.md"), _label("knowledge-base/people/sam.md", "private")):
        assert not visible_to(label, OWNER, policy)


def test_the_policy_json_names_profile_and_never_only_when_set() -> None:
    delegates = POLICY.to_json()["delegates"]
    assert delegates["me"] == {"include_private": False, "profile": "owner"}
    assert delegates["me-fenced"] == {"include_private": False, "profile": "owner", "never": ["finance/**"]}
    assert delegates["duet"] == {"include_private": True, "never": ["knowledge-base/health/**"]}
    plain = policy_from_overlay({"delegates": {"grok": {}}}).to_json()["delegates"]
    assert plain == {"grok": {"include_private": False}}  # other vaults' policy hash stays as it was


def test_the_documents_that_leave_the_machine_name_no_delegate() -> None:
    """``privacy-policy.json`` for Agnes (whole or scoped to sync_only) and for a delegate's mirror: no ids, no
    ``never`` globs, no profiles. The hash still covers them (to_json)."""
    scoped = dataclasses.replace(POLICY, sync_only=("knowledge-base/**",))
    rules = rs.LocalOnlyRules.build([scoped], ())
    docs = [
        rs.policy_document(POLICY, [], host_entries=[]),
        rs.policy_document(scoped, [], host_entries=[], rules=rules),
        mirror_policy_document(POLICY, []),
    ]
    for raw in docs[:2]:
        assert "delegates" not in json.loads(raw)["policy"] and "me-fenced" not in raw.decode()
    assert json.loads(docs[2])["policy"]["delegates"]["me"] == {"include_private": False}  # its own entry, bare
    for raw in docs:
        doc = raw.decode()
        for word in ("never", "profile", "knowledge-base/health/**"):
            assert word not in doc
    assert "delegates" in POLICY.to_json()


def test_never_globs_match_case_folded() -> None:
    """``Finance/**`` hides ``finance/x.md`` and the other way about: one folder on a case-insensitive disk."""
    policy = _trusted(
        policy_from_overlay(
            {"delegates": {"me": {"profile": "owner", "never": ["Finance/**", "knowledge-base/ＰＥＲＳＯＮＡＬ/**"]}}}
        )
    )
    for path in ("finance/x.md", "Finance/x.md", "FINANCE/x.md", "knowledge-base/personal/a.md"):
        assert not visible_to(_label(path), OWNER, policy), path
    lower = _trusted(policy_from_overlay({"delegates": {"me": {"profile": "owner", "never": ["finance/**"]}}}))
    assert not visible_to(_label("FINANCE/x.md"), OWNER, lower)
    assert visible_to(_label("other/x.md"), OWNER, lower)


def test_a_delegate_id_written_twice_is_dropped_with_a_warning() -> None:
    """``duet: {}`` then ``duet: {profile: owner}`` would load as the last one and widen silently."""
    text = "privacy:\n  delegates:\n    duet: {}\n    me: {}\n    duet:\n      profile: owner\n"
    policy = policy_from_config_text(text)
    assert [d.id for d in policy.delegates] == ["me"]
    assert "privacy-overlay-invalid" in policy.warnings
    other = policy_from_config_text("privacy:\n  sync_only: [a/**]\n  sync_only: [b/**]\n  delegates:\n    me: {}\n")
    assert [d.id for d in other.delegates] == ["me"] and "privacy-overlay-invalid" in other.warnings
    clean = policy_from_config_text("privacy:\n  delegates:\n    duet: {}\n    me: {}\n")
    assert clean.warnings == ()


@pytest.mark.parametrize(
    "entry",
    [
        # a later never: [] would show what the first hid
        "    duet:\n      never: [x/**]\n      never: []\n",
        # a later profile: owner would widen a plain delegate
        "    duet:\n      profile: delegate\n      profile: owner\n",
        # and the same one level down, in a flow mapping
        "    duet: {include_private: false, include_private: true}\n",
    ],
)
def test_a_delegate_whose_entry_repeats_a_key_is_dropped(entry: str) -> None:
    policy = policy_from_config_text("privacy:\n  delegates:\n" + entry + "    me: {}\n")
    assert [d.id for d in policy.delegates] == ["me"]
    assert "privacy-overlay-invalid" in policy.warnings


@pytest.mark.parametrize(
    "text",
    [
        # privacy: twice: the second block replaces the first whole
        "privacy:\n  delegates:\n    me: {}\nprivacy:\n  delegates:\n    duet:\n      profile: owner\n",
        # delegates: twice in one block
        "privacy:\n  delegates:\n    me: {}\n  delegates:\n    duet:\n      profile: owner\n",
    ],
)
def test_a_repeated_privacy_or_delegates_block_drops_every_delegate(text: str) -> None:
    policy = policy_from_config_text(text)
    assert policy.delegates == ()
    assert "privacy-overlay-invalid" in policy.warnings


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
        (OWNER, _label(FINANCE, local_only=True), True),  # the overlay's local_only_add
        (OWNER, _label(FINANCE, "private", local_only=True), True),
        (OWNER, _label(".scout-state/link.json", local_only=True), False),  # plumbing
        (OWNER, _label(".env.local", local_only=True), False),
        (OWNER, _label(".claude/settings.json", local_only=True), False),
        (OWNER, _label(INBOX, "private"), False),  # the phone inbox
        (OWNER, _label(".scout-inbox/agents/duet/x.md", "private", local_only=True), False),
        (OWNER, _label("a.md", shared_source=True), False),  # someone else's shared note
        (OWNER, _label("knowledge-base/from-agents/me/x.md", delegate_source=True), False),
        (OWNER, _label("a.md", delegate_scope=("duet",)), False),
        (OWNER, _label("a.md", delegate_scope=("me",)), True),
        (FENCED, _label(FINANCE, local_only=True), False),  # its own never list
        (FENCED, _label(SAM, "private"), True),
        (PLAIN, _label(FINANCE, local_only=True), False),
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
    commit_files(vault, "list the delegates")
    state = vault / ".scout-state"
    state.mkdir(exist_ok=True)
    (state / "plumbing.md").write_text("CANARY-PLUMBING-1Z\n", encoding="utf-8")
    return vault


@pytest.fixture
def untrusted_vault(shared_vault: Path) -> Path:
    """The vault with ``profile: owner`` in its config and no grant (each test has its own owner store)."""
    clear_frontmatter_cache()
    return shared_vault


@pytest.fixture
def vault(untrusted_vault: Path) -> Path:
    for delegate in ("me", "me-fenced"):
        delegate_trust.grant(untrusted_vault, delegate, {})
    return untrusted_vault


def kb(vault: Path, *args: str, reader: str) -> Result:
    return runner.invoke(
        app, ["kb", *args, "--repo", str(vault)], env={"SCOUT_READER": reader, "SCOUT_DATA_DIR": str(vault)}
    )


def kb_json(vault: Path, *args: str, reader: str) -> Any:
    result = kb(vault, *args, "--json", reader=reader)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_the_owners_agent_reads_kept_home_and_private_notes(vault: Path) -> None:
    paths = {r["path"] for r in kb_json(vault, "files", reader=OWNER)}
    assert {KEPT_HOME, SAM, PERMIT} <= paths
    assert INBOX not in paths and not any(p.startswith(".scout-state/") for p in paths)
    got = kb_json(vault, "read", KEPT_HOME, reader=OWNER)
    assert got["label"]["local_only"] is True and CANARIES[KEPT_HOME] in got["content"]
    hits = {m["path"] for m in kb_json(vault, "search", "CANARY-PRIV", reader=OWNER)}
    assert {KEPT_HOME, SAM, PERMIT} <= hits and INBOX not in hits
    assert kb(vault, "read", ".scout-state/plumbing.md", reader=OWNER).exit_code == 3
    assert kb(vault, "read", INBOX, reader=OWNER).exit_code == 3


def test_its_never_list_and_a_plain_delegate_keep_the_old_lines(vault: Path) -> None:
    fenced = {r["path"] for r in kb_json(vault, "files", reader=FENCED)}
    assert SAM in fenced and KEPT_HOME not in fenced and PERMIT not in fenced
    assert kb(vault, "read", PERMIT, reader=FENCED).exit_code == 3
    plain = {r["path"] for r in kb_json(vault, "files", reader=PLAIN)}
    assert SAM in plain and PERMIT in plain and KEPT_HOME not in plain


def test_query_info_names_the_owners_agent(vault: Path) -> None:
    out = runner.invoke(app, ["query", "info", "--as", "me", "--repo", str(vault)], env={})
    assert out.exit_code == 0, out.output
    view = json.loads(out.stdout)["results"]["view"]
    assert view == {"kind": "delegate", "includes_private": True, "profile": "owner"}
    text = runner.invoke(app, ["query", "info", "--as", "me", "--text", "--repo", str(vault)], env={})
    assert text.stdout.startswith("view: delegate, as the owner's own agent")
    assert aq.view_of(PLAIN, vault) == {"kind": "delegate", "includes_private": True}


# ----- the owner's grant ---------------------------------------------------------------------


def test_the_config_alone_grants_nothing(untrusted_vault: Path) -> None:
    """A run can write and commit scout-config.yaml: profile: owner without the grant reads as a plain delegate."""
    rule = load_policy(untrusted_vault).delegate(OWNER)
    assert rule is not None and not rule.owner and rule.owner_untrusted and not rule.sees_private
    assert kb(untrusted_vault, "read", KEPT_HOME, reader=OWNER).exit_code == 3
    assert kb(untrusted_vault, "read", SAM, reader=OWNER).exit_code == 3
    paths = {r["path"] for r in kb_json(untrusted_vault, "files", reader=OWNER)}
    assert KEPT_HOME not in paths and SAM not in paths
    out = runner.invoke(app, ["query", "info", "--as", "me", "--repo", str(untrusted_vault)], env={})
    view = json.loads(out.stdout)["results"]["view"]
    assert view["kind"] == "delegate" and "profile" not in view and not view["includes_private"]
    assert view["warning"] == "profile: owner in config, but not trusted: run `scoutctl delegate trust me`"
    text = runner.invoke(app, ["query", "info", "--as", "me", "--text", "--repo", str(untrusted_vault)], env={})
    assert "warning: profile: owner in config, but not trusted" in text.stdout


def test_grant_and_config_give_owner_and_a_revoke_drops_it_on_the_next_call(untrusted_vault: Path) -> None:
    trust = runner.invoke(app, ["delegate", "trust", "me", "--repo", str(untrusted_vault)], env={})
    assert trust.exit_code == 0, trust.output
    assert "trusted to read as you" in trust.stdout
    assert kb(untrusted_vault, "read", KEPT_HOME, reader=OWNER).exit_code == 0
    untrust = runner.invoke(app, ["delegate", "untrust", "me", "--repo", str(untrusted_vault)], env={})
    assert untrust.exit_code == 0, untrust.output
    assert kb(untrusted_vault, "read", KEPT_HOME, reader=OWNER).exit_code == 3
    assert not load_policy(untrusted_vault).delegate(OWNER).owner  # type: ignore[union-attr]


def test_a_grant_is_for_its_own_vault(untrusted_vault: Path, tmp_path: Path) -> None:
    delegate_trust.grant(tmp_path, "me", {})
    assert not load_policy(untrusted_vault).delegate(OWNER).owner  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "env",
    [{"SCOUT_MODE": "briefing"}, {"SCOUT_READER": "autonomous"}, {"SCOUT_READER": "delegate:me"}],
)
def test_a_run_or_a_delegate_cant_write_the_grant(untrusted_vault: Path, env: dict[str, str]) -> None:
    with pytest.raises(PermissionError):
        delegate_trust.grant(untrusted_vault, "me", env)
    out = runner.invoke(app, ["delegate", "trust", "me", "--repo", str(untrusted_vault)], env=env)
    assert out.exit_code == 2
    assert delegate_trust.trusted_ids(untrusted_vault) == frozenset()
    assert not load_policy(untrusted_vault).delegate(OWNER).owner  # type: ignore[union-attr]


def test_a_run_cant_revoke_either(vault: Path) -> None:
    with pytest.raises(PermissionError):
        delegate_trust.revoke(vault, "me", {"SCOUT_MODE": "dreaming"})
    assert "me" in delegate_trust.trusted_ids(vault)


def test_an_unreadable_grant_store_trusts_nobody(vault: Path) -> None:
    store = delegate_trust._path()
    store.write_text("{not json", encoding="utf-8")
    assert not load_policy(vault).delegate(OWNER).owner  # type: ignore[union-attr]


def test_trusting_a_delegate_the_config_doesnt_make_owner_says_so(untrusted_vault: Path) -> None:
    out = runner.invoke(app, ["delegate", "trust", "duet", "--repo", str(untrusted_vault)], env={})
    assert out.exit_code == 0, out.output
    assert "reads as a plain delegate until scout-config.yaml gives it" in out.stdout
    bad = runner.invoke(app, ["delegate", "trust", "Not An Id", "--repo", str(untrusted_vault)], env={})
    assert bad.exit_code == 2
