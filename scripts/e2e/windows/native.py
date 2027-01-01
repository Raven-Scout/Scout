"""An ordinary Claude Code session with Scout's plugin installed must be able to read, write and run commands.

    python native.py <plugin folder> [--expect-blocked]

--expect-blocked: the control. Without ``onFailure`` in hooks.json, a Windows computer without Git for Windows has
these calls blocked; if that stops being so, the field isn't needed any more.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from model import Model


def main() -> int:
    plugin, expect_blocked = Path(sys.argv[1]).resolve(), "--expect-blocked" in sys.argv
    claude = shutil.which("claude")
    if claude is None:
        print("claude isn't on PATH")
        return 1
    failed = 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        # GitHub's %TEMP% is a short name (RUNNER~1), which Claude Code won't write to without asking.
        tmp = str(Path(tmp).resolve())
        work = Path(tmp) / "work"
        work.mkdir()
        note = work / "note.txt"
        note.write_text("the note's text\n", encoding="utf-8")
        copy = Path(tmp) / "plugin"
        shutil.copytree(plugin, copy, ignore=shutil.ignore_patterns(".venv", "tests"))
        if expect_blocked:
            hooks = copy / "hooks" / "hooks.json"
            data = json.loads(hooks.read_text(encoding="utf-8"))
            for entry in data["hooks"]["PreToolUse"]:
                for hook in entry["hooks"]:
                    hook.pop("onFailure", None)
            hooks.write_text(json.dumps(data), encoding="utf-8")
        # Claude Code offers Bash wherever it finds one, and PowerShell on a Windows computer without Git for Windows.
        shell = "PowerShell" if os.name == "nt" and shutil.which("git") is None else "Bash"
        calls = {
            "Read": {"file_path": str(note)},
            "Write": {"file_path": str(work / "new.txt"), "content": "x"},
            shell: {"command": "echo ran", "description": "say ran"},
        }
        for tool, arguments in calls.items():
            with Model(tool, arguments) as model:
                env = {k: v for k, v in os.environ.items() if not k.startswith(("SCOUT_", "CLAUDE", "ANTHROPIC_"))}
                env |= {
                    "ANTHROPIC_API_KEY": "none", "ANTHROPIC_BASE_URL": model.url, "CLAUDE_CONFIG_DIR": f"{tmp}/config",
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "NO_PROXY": "127.0.0.1",
                }  # fmt: skip
                argv = [claude, "-p", "go", "--plugin-dir", str(copy)]
                argv += ["--permission-mode", "acceptEdits", "--allowedTools", tool]
                run = subprocess.run(
                    argv, env=env, cwd=work, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180
                )
            if not model.results:
                print(f"FAIL {tool}: never ran (exit {run.returncode}): {(run.stderr or run.stdout)[-600:]}")
                failed = 1
                continue
            blocked, text = model.results[0]
            verdict = "ok  " if blocked == expect_blocked else "FAIL"
            failed |= blocked != expect_blocked
            print(f"{verdict} {tool}: {'blocked' if blocked else 'went ahead'}: {text[:300]}")
    return failed


if __name__ == "__main__":
    sys.exit(main())
