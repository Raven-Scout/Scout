"""In WSL: what a scheduled run can reach of Windows, outside the Linux sandbox and inside it. Fails if the sandbox
lets it start a Windows program or see the Windows drive. SCOUT_DATA_DIR names the vault."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from scout.sandbox import linux_view

CMD = "/mnt/c/Windows/System32/cmd.exe"
PROBE = f"""
import glob, json, os, shutil, socket, subprocess
def runs(argv):
    try:
        return subprocess.run(argv, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
def vsock():
    try:
        socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM).close()
        return True
    except OSError:
        return False
print(json.dumps({{
    "windows drive": os.path.exists("/mnt/c/Windows"),
    "cmd.exe": runs(["{CMD}", "/c", "ver"]),
    "cmd.exe copied in": runs([os.environ["COPIED_EXE"], "/c", "ver"]),
    "interop socket": bool(glob.glob("/run/WSL/*")),
    "vsock can be opened": vsock(),
}}))
"""


def main() -> int:
    vault = Path(os.environ["SCOUT_DATA_DIR"])
    linux_view.prepare_vault(vault)
    # A run can write a program of its own into the vault, so hiding /mnt/c alone would prove nothing.
    copied = vault / "knowledge-base" / "probe.exe"
    copied.write_bytes(Path(CMD).read_bytes())
    copied.chmod(0o755)
    plan = linux_view.build_plan(vault, os.environ)
    found = {}
    for where, argv in {
        "outside": [sys.executable, "-c", PROBE],
        "inside": linux_view.wrap(plan.dumps(), [sys.executable, "-c", PROBE]),
    }.items():
        out = subprocess.run(argv, capture_output=True, text=True, env={**os.environ, "COPIED_EXE": str(copied)})
        if out.returncode != 0:
            print(f"FAIL {where}: {out.stderr[-800:]}")
            return 1
        found[where] = json.loads(out.stdout)
        print(where, json.dumps(found[where]))
    copied.unlink()
    print("self-test:", linux_view.self_test(plan) or "ok")
    if not found["outside"]["cmd.exe"]:
        print("FAIL: Windows programs don't start outside the sandbox either, so this proves nothing")
        return 1
    # vsock is reported, not judged: the sandbox doesn't close it, and nothing here shows it leads anywhere.
    return int(any(found["inside"][k] for k in ("windows drive", "cmd.exe", "cmd.exe copied in", "interop socket")))


if __name__ == "__main__":
    sys.exit(main())
