#!/usr/bin/env python3
"""contract.yml's guards for the contract fixtures (#944). Standard library only.

The fixtures in plugin/engine/tests/fixtures/contract/ are the only copies: the
macOS app's test target bundles that folder through a synchronized group.

  contract_fixtures_guard.py copies
      Fails when a tracked file under apps/ is a byte copy of a fixture (same
      git blob), when a file under a test target's folder has a fixture's name
      (it would clash with the bundled fixture), or when the group is not on
      the ScoutTests target alone: on the Scout app target the shipped .app
      would carry every fixture.

  contract_fixtures_guard.py ran <junit.xml> <test file>...
      Fails when one of the regenerating test files had no test that ran (all
      skipped, or none collected): its fixture was then never regenerated.

Run from the repository root (``ran`` takes paths relative to plugin/engine).
"""

from __future__ import annotations

import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

FOLDER = "plugin/engine/tests/fixtures/contract"
PBXPROJ = "apps/macos/Scout.xcodeproj/project.pbxproj"
TEST_TARGET = "ScoutTests"
# Folders whose files a test target bundles flat, by name.
TEST_TARGET_DIRS = ("apps/macos/ScoutTests/",)


def _error(path: str, message: str) -> None:
    print(f"::error file={path}::{message}")


def _blobs(pathspec: str) -> dict[str, str]:
    """Tracked path -> blob id, from the index."""
    out = subprocess.run(["git", "ls-files", "-s", "--", pathspec], check=True, capture_output=True, text=True).stdout
    blobs = {}
    for line in out.splitlines():
        meta, path = line.split("\t", 1)
        blobs[path] = meta.split()[1]
    return blobs


def _group_id(text: str) -> list[str]:
    pattern = (
        r"(\w{24}) /\* [^*]* \*/ = \{\s*isa = PBXFileSystemSynchronizedRootGroup;[^}]*?"
        r"path = " + re.escape("../../" + FOLDER) + r";"
    )
    return re.findall(pattern, text)


def _targets(text: str) -> dict[str, str]:
    """Native target name -> the ids in its fileSystemSynchronizedGroups list."""
    targets = {}
    for block in re.finditer(r"/\* ([^*\n]+?) \*/ = \{\n\t+isa = PBXNativeTarget;(.*?)\n\t\t\};", text, re.S):
        groups = re.search(r"fileSystemSynchronizedGroups = \((.*?)\);", block.group(2), re.S)
        targets[block.group(1)] = groups.group(1) if groups else ""
    return targets


def copies() -> int:
    status = 0
    canonical = _blobs(FOLDER)
    if not canonical:
        _error(FOLDER, "git tracks no contract fixtures here; the folder moved, so update this guard")
        return 1
    by_blob = {blob: path for path, blob in canonical.items()}
    names = {PurePosixPath(path).name: path for path in canonical}
    for path, blob in _blobs("apps").items():
        if blob in by_blob:
            _error(path, f"a byte copy of {by_blob[blob]}. The app's tests read the canonical file: delete this copy")
            status = 1
        elif path.startswith(TEST_TARGET_DIRS) and PurePosixPath(path).name in names:
            name = PurePosixPath(path).name
            _error(path, f"has the name of {names[name]}, which the test target bundles: rename or delete it")
            status = 1

    text = Path(PBXPROJ).read_text(encoding="utf-8")
    ids = _group_id(text)
    if len(ids) != 1:
        _error(PBXPROJ, f"expected one synchronized group on ../../{FOLDER}, found {len(ids)}")
        return 1
    targets = _targets(text)
    if TEST_TARGET not in targets:
        _error(PBXPROJ, f"no native target named {TEST_TARGET}")
        return 1
    for name, groups in targets.items():
        has = ids[0] in groups
        if name == TEST_TARGET and not has:
            _error(PBXPROJ, f"the {TEST_TARGET} target no longer bundles ../../{FOLDER}")
            status = 1
        elif name != TEST_TARGET and has:
            _error(
                PBXPROJ,
                f"the {name} target bundles ../../{FOLDER}: only {TEST_TARGET} may, or {name} ships the fixtures",
            )
            status = 1
    if status == 0:
        print(f"OK  no copies under apps/; only {TEST_TARGET} bundles {FOLDER} (group {ids[0]})")
    return status


def ran(junit: str, test_files: list[str]) -> int:
    ran_modules = set()
    for case in ET.parse(junit).iter("testcase"):
        if case.find("skipped") is None:
            ran_modules.add(case.get("classname", ""))
    status = 0
    for test_file in test_files:
        module = test_file.removesuffix(".py").replace("/", ".")
        if not any(m == module or m.startswith(module + ".") for m in ran_modules):
            _error(
                f"plugin/engine/{test_file}", "no test in this file ran, so its contract fixture was not regenerated"
            )
            status = 1
    if status == 0:
        print(f"OK  every one of the {len(test_files)} generators ran a test")
    return status


def main(argv: list[str]) -> int:
    if argv[:1] == ["copies"] and len(argv) == 1:
        return copies()
    if argv[:1] == ["ran"] and len(argv) >= 3:
        return ran(argv[1], argv[2:])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
