"""``scoutctl agent-runtime install codex|gemini [--check]`` (#889): their run-home templates, made by the owner.

Codex CLI and Gemini CLI need no first start, so a template is a private folder holding Scout's ``hooks`` key in
``.codex/hooks.json`` or ``.gemini/settings.json``. The account's home is a temp folder per test; no real CLI runs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.agent_runtimes import check as rt_check
from scout.agent_runtimes import codex_gate, gemini_gate, install, registry, run_home
from scout.agent_runtimes.base import GateContext
from scout.cli import app
from scout.kb import hook_paths
from scout.sandbox import profile as sbx

SCOUTCTL = Path("/opt/scout/engine/bin/scoutctl")
CASES = {
    "codex": (".codex/hooks.json", codex_gate),
    "gemini": (".gemini/settings.json", gemini_gate),
}


@pytest.fixture(autouse=True)
def _no_real_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's own codex or gemini may be on the developer's PATH: no test here may find it."""
    monkeypatch.setenv("PATH", "/usr/bin:/bin")


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    root = tmp_path.resolve() / "account"
    root.mkdir()
    return root


def _install(rid: str, base: Path, **kw: Any) -> install.InstallReport:
    return install.install(rid, binary=None, scoutctl=SCOUTCTL, base=base, **kw)


def _expected(rid: str, template: Path) -> Any:
    (gen,) = CASES[rid][1].gate_config(GateContext(scoutctl=SCOUTCTL, home=template))
    return json.loads(gen.content)["hooks"]


def _file(rid: str, base: Path) -> Path:
    return run_home.template_dir(rid, base) / CASES[rid][0]


@pytest.mark.parametrize("rid", sorted(CASES))
def test_they_run_in_a_per_run_home(rid: str) -> None:
    assert run_home.uses_run_home(rid) and rid in install.INSTALLABLE
    assert install.FIRST_START_FILES.get(rid, ()) == ()  # no first start to run


@pytest.mark.parametrize("rid", sorted(CASES))
def test_install_writes_scouts_hooks_into_a_private_template_without_the_cli(rid: str, base: Path) -> None:
    report = _install(rid, base)
    template = run_home.template_dir(rid, base)
    path = _file(rid, base)
    made = [f"made {rel}, empty" for rel in run_home.XDG_FOLDERS]  # every run home starts with them (#906 review)
    assert report.changed == [*made, f"wrote Scout's hooks into {CASES[rid][0]}"]
    assert json.loads(path.read_text())["hooks"] == _expected(rid, template)
    assert os.stat(template).st_mode & 0o777 == 0o700 and os.stat(path).st_mode & 0o777 == 0o600
    assert _install(rid, base, check=True).drift == []
    assert _install(rid, base).changed == []  # idempotent


@pytest.mark.parametrize("rid", sorted(CASES))
def test_install_never_touches_the_owners_own_cli_home(rid: str, base: Path) -> None:
    own = base / CASES[rid][0]
    own.parent.mkdir(parents=True)
    own.write_text('{"mine": true}\n')
    _install(rid, base)
    assert own.read_text() == '{"mine": true}\n'
    assert sorted(p.name for p in own.parent.iterdir()) == [own.name]


@pytest.mark.parametrize("rid", sorted(CASES))
def test_install_keeps_the_owners_other_keys_and_check_sees_an_edited_hook(rid: str, base: Path) -> None:
    _install(rid, base)
    path = _file(rid, base)
    signed = {**json.loads(path.read_text()), "security": {"auth": {"selectedType": "gemini-api-key"}}}
    path.write_text(json.dumps(signed))
    assert _install(rid, base).changed == []
    assert json.loads(path.read_text())["security"] == {"auth": {"selectedType": "gemini-api-key"}}
    path.write_text(json.dumps({**signed, "hooks": {}}))
    drift = _install(rid, base, check=True).drift
    assert drift and "aren't what this engine writes" in drift[0]
    assert install.gate_drift(rid, scoutctl=SCOUTCTL, base=base) == drift
    _install(rid, base)
    assert _install(rid, base, check=True).drift == []


@pytest.mark.parametrize(
    ("rid", "leftover"), [("codex", ".codex/sessions"), ("codex", ".codex/history.jsonl"), ("gemini", ".gemini/tmp")]
)
def test_a_session_left_in_the_template_is_drift_and_install_prunes_it(rid: str, leftover: str, base: Path) -> None:
    _install(rid, base)
    path = run_home.template_dir(rid, base) / leftover
    if leftover.endswith(".jsonl"):
        path.write_text("{}\n")
    else:
        path.mkdir()
    assert any(leftover in d for d in _install(rid, base, check=True).drift)
    assert f"removed {leftover}" in _install(rid, base).changed
    assert not path.exists()


@pytest.mark.parametrize("rid", sorted(CASES))
def test_install_never_writes_through_a_linked_cli_folder(rid: str, base: Path, tmp_path: Path) -> None:
    template = run_home.make_template(rid, base)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (template / CASES[rid][0].split("/")[0]).symlink_to(elsewhere)
    with pytest.raises(install.InstallError, match="link"):
        _install(rid, base)
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize("rid", sorted(CASES))
def test_a_run_home_is_a_clone_of_the_template(rid: str, base: Path) -> None:
    _install(rid, base)
    home = run_home.prepare(rid, owner_pid=os.getpid(), base=base)
    assert home.parent == run_home.runs_dir(rid, base)
    assert json.loads((home / CASES[rid][0]).read_text())["hooks"] == _expected(rid, run_home.template_dir(rid, base))
    run_home.remove(home, rid, base)


@pytest.mark.parametrize("rid", sorted(CASES))
def test_a_run_cant_read_the_owners_own_cli_home_or_another_runs(rid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    install.install(rid, binary=None, scoutctl=SCOUTCTL)
    own, other = (run_home.prepare(rid, owner_pid=os.getpid()) for _ in range(2))
    account = hook_paths.account_home()
    rules = sbx.run_home_read_rules(rid, {"HOME": str(own)})
    folder = CASES[rid][0].split("/")[0]
    assert sbx.decide(rules, str(account / folder / "auth.json"), "read") == "deny"
    assert sbx.decide(rules, str(other / folder / "hooks.json"), "read") == "deny"
    assert sbx.decide(rules, str(own / CASES[rid][0]), "read") == "allow"


@pytest.mark.parametrize("rid", sorted(CASES))
def test_installed_is_still_refused_until_a_probe_proves_its_hooks(
    rid: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The template is in place and matches, but capabilities are still the declared set: tier_too_low."""
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    install.install(rid, binary=None)
    adapter = registry.get(rid)
    binary = tmp_path / rid
    binary.write_text("#!/bin/sh\necho 1.2.3\n")
    binary.chmod(0o755)
    report = rt_check.evaluate(tmp_path, adapter, reader="autonomous", mode=None, interactive=True, binary=binary)
    assert report.refusal is not None and report.refusal.code == "tier_too_low"


@pytest.mark.parametrize("rid", sorted(CASES))
def test_the_cli_installs_and_checks(rid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    runner = CliRunner()
    made = runner.invoke(app, ["agent-runtime", "install", rid])
    assert made.exit_code == 0, made.output
    assert f"{rid}: wrote Scout's hooks into {CASES[rid][0]}" in made.output
    checked = runner.invoke(app, ["agent-runtime", "install", rid, "--check", "--json"])
    assert checked.exit_code == 0, checked.output
    assert json.loads(checked.output.strip().splitlines()[-1])["drift"] == []


@pytest.mark.parametrize("rid", sorted(CASES))
def test_signin_is_agys_and_says_how_codex_and_gemini_sign_in(rid: str, tmp_path: Path) -> None:
    """`agent-runtime signin` (#911) starts agy in the template; codex and gemini have their own steps (#889)."""
    install.install(rid, binary=None, scoutctl=SCOUTCTL)
    started: list[object] = []

    def _start(*a: object, **_k: object) -> int:
        started.append(a)
        return 0

    with pytest.raises(install.InstallError) as e:
        install.signin(rid, binary=tmp_path / rid, interactive=_start, tty=True)
    assert run_home.SIGN_IN[rid] in str(e.value) and not started
    assert run_home.sign_in_how(rid) == run_home.SIGN_IN[rid]
    assert run_home.sign_in_how("antigravity") == "run scoutctl agent-runtime signin antigravity"
