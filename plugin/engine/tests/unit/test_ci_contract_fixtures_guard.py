"""contract.yml's guard for the contract fixtures (.github/scripts/contract_fixtures_guard.py, #944).

The macOS app's tests read plugin/engine/tests/fixtures/contract/ from their bundle, through a
synchronized group on the ScoutTests target. The guard fails on a copy under apps/, on the group
missing from ScoutTests or added to another target (which would ship the fixtures in the app), and
on a regenerating test file none of whose tests ran.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / ".github" / "scripts" / "contract_fixtures_guard.py"

_spec = importlib.util.spec_from_file_location("contract_fixtures_guard", SCRIPT)
assert _spec and _spec.loader
guard = importlib.util.module_from_spec(_spec)
sys.modules["contract_fixtures_guard"] = guard
_spec.loader.exec_module(guard)

GROUP = "5AC0FFEE2F9599AB000000C0"


def _pbxproj(app_groups: str, test_groups: str) -> str:
    return f"""
/* Begin PBXFileSystemSynchronizedRootGroup section */
\t\t{GROUP} /* ContractFixtures */ = {{
\t\t\tisa = PBXFileSystemSynchronizedRootGroup;
\t\t\tname = ContractFixtures;
\t\t\tpath = ../../plugin/engine/tests/fixtures/contract;
\t\t\tsourceTree = "<group>";
\t\t}};
/* End PBXFileSystemSynchronizedRootGroup section */
/* Begin PBXNativeTarget section */
\t\tAAAAAAAAAAAAAAAAAAAAAAAA /* Scout */ = {{
\t\t\tisa = PBXNativeTarget;
\t\t\tfileSystemSynchronizedGroups = (
{app_groups}\t\t\t);
\t\t\tname = Scout;
\t\t}};
\t\tBBBBBBBBBBBBBBBBBBBBBBBB /* ScoutTests */ = {{
\t\t\tisa = PBXNativeTarget;
\t\t\tfileSystemSynchronizedGroups = (
{test_groups}\t\t\t);
\t\t\tname = ScoutTests;
\t\t}};
/* End PBXNativeTarget section */
"""


def _line(group_id: str) -> str:
    return f"\t\t\t\t{group_id} /* ContractFixtures */,\n"


def test_the_repository_passes() -> None:
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "copies"], cwd=REPO, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "only ScoutTests bundles" in done.stdout


def test_the_group_is_found_and_placed_by_target() -> None:
    text = _pbxproj("", _line(GROUP))
    assert guard._group_id(text) == [GROUP]
    targets = guard._targets(text)
    assert set(targets) == {"Scout", "ScoutTests"}
    assert GROUP in targets["ScoutTests"] and GROUP not in targets["Scout"]


def test_the_group_on_the_app_target_fails(tmp_path, monkeypatch, capsys) -> None:
    proj = tmp_path / "project.pbxproj"
    proj.write_text(_pbxproj(_line(GROUP), _line(GROUP)), encoding="utf-8")
    monkeypatch.chdir(REPO)
    monkeypatch.setattr(guard, "PBXPROJ", str(proj))
    assert guard.copies() == 1
    assert "the Scout target bundles" in capsys.readouterr().out


def test_the_group_missing_from_scouttests_fails(tmp_path, monkeypatch, capsys) -> None:
    proj = tmp_path / "project.pbxproj"
    proj.write_text(_pbxproj("", ""), encoding="utf-8")
    monkeypatch.chdir(REPO)
    monkeypatch.setattr(guard, "PBXPROJ", str(proj))
    assert guard.copies() == 1
    assert "no longer bundles" in capsys.readouterr().out


def test_a_generator_with_no_test_run_fails(tmp_path, capsys) -> None:
    junit = tmp_path / "junit.xml"
    junit.write_text(
        "<testsuites><testsuite>"
        '<testcase classname="tests.unit.test_a" name="test_x"/>'
        '<testcase classname="tests.unit.test_b" name="test_y"><skipped/></testcase>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    assert guard.ran(str(junit), ["tests/unit/test_a.py"]) == 0
    assert guard.ran(str(junit), ["tests/unit/test_a.py", "tests/unit/test_b.py", "tests/unit/test_c.py"]) == 1
    out = capsys.readouterr().out
    assert "test_b.py::no test in this file ran" in out and "test_c.py::no test in this file ran" in out
    assert "test_a.py::" not in out
