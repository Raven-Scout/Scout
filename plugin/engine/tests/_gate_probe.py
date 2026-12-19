"""Test helper: make a fake ``claude`` script answer the runners' gate probe like a claude whose hooks load.

The runners run ``scoutctl gates probe`` before each session (spec 2026-11-13 §3.5).
A fake claude that stands for a real, hooked claude must pass it: a call without
``--name`` is the probe (or ``--version``), so the prelude answers the fake
endpoint's scripted Bash call with the kb-read-gate's deny and exits. Put
:data:`HOOKED_CLAUDE_PRELUDE` right after the fake's imports (it needs ``json``,
``os`` and ``sys``). :func:`write_entry` and :func:`write_raw` stand in a cache the runners left.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scout.agent_runtimes import gate_probe

HOOKED_CLAUDE_PRELUDE = """
# Like a real claude, names its provider switches (the probe scans for them): CLAUDE_CODE_USE_BEDROCK
if "--name" not in sys.argv:
    import urllib.request
    if "--version" in sys.argv:
        print("9.9.9 (Claude Code)"); sys.exit(0)
    def _post(body):
        req = urllib.request.Request(os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages", data=json.dumps(body).encode(),
                                     headers={"content-type": "application/json"}, method="POST")
        return json.loads(urllib.request.urlopen(req, timeout=5).read())
    _msgs = [{"role": "user", "content": "probe"}]
    _tools = [{"name": "Bash", "input_schema": {}}]
    _block = _post({"model": "m", "tools": _tools, "messages": _msgs})["content"][0]
    _deny = {"type": "tool_result", "tool_use_id": _block.get("id"), "is_error": True,
             "content": "PreToolUse:Bash hook error: [scout:kb-read-gate] denied"}
    _post({"model": "m", "tools": _tools, "messages": _msgs + [{"role": "assistant", "content": [_block]},
                                                             {"role": "user", "content": [_deny]}]})
    sys.exit(0)
"""


# -- the runners' cache, an owner store (gate_probe.store_path) under the test's home -----------------------------


def write_entry(vault: Path, data: dict[str, Any]) -> None:
    """Record ``data`` as ``vault``'s last probe, as the runners would, field for field (no validation)."""
    path = gate_probe.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    store = {"schema": gate_probe.STORE_SCHEMA, "vaults": {gate_probe.store_key(vault): data}}
    path.write_text(json.dumps(store), encoding="utf-8")


def write_raw(text: str) -> None:
    """Replace the whole store with ``text`` (a corrupt cache)."""
    path = gate_probe.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def runner_state_env(tmp_path: Path) -> dict[str, str]:
    """The environment a test adds when it starts a runner (or any scheduled-run process) on the real engine.

    A run's processes find the owner stores from the account database, never from ``$HOME`` or the test override
    (``hook_paths.account_home``), so without this the runners' gate-probe cache lands in the developer's real
    ``~/.local/state/scout``. ``$SCOUT_STATE_DIR`` keeps it in the test's folder (the eval harness sets it too,
    ``tests/eval/harness/runner_env.py``)."""
    return {"SCOUT_STATE_DIR": str(tmp_path / "owner-state")}
