"""The suite's two parts: the gate tests, and the rest (#933).

CI runs each Ubuntu leg of ``plugin-test`` as two jobs, ``pytest tests/
--suite-part=gate`` and ``--suite-part=rest`` (``tests/conftest.py``), so a gate
change gets its gate tests' answer without waiting on the rest of the suite,
and the reverse. The two parts are a partition by file name: every test file is
in exactly one, so the two jobs together run what one job ran before. A file
whose name matches no pattern here is in ``rest``, so a gate test file that
gets a new name still runs, just in the other job.

"The gate tests" are the KB read gate, the write gate, the run gate and the
other PreToolUse gates (outbound, MCP tool, session tokens), the shell parser
they judge commands with (``scout/kb/live_run.py``, ``shell_syntax.py``,
``hook_paths.py``), and the probes and evals that drive them.
``tests/unit/test_suite_parts.py`` checks every pattern still names a file.
"""

from __future__ import annotations

import fnmatch
from pathlib import PurePath

PARTS = ("gate", "rest")

GATE_PATTERNS = (
    "test_kb_read_gate*.py",
    "test_*write_gate*.py",
    "test_copy_*_gate.py",
    "test_secret_*.py",
    "test_run_gate*.py",
    "test_hooks_kb_read_gate.py",
    "test_hooks_kb_pre_filter.py",
    "test_hooks_outbound_gate*.py",
    "test_hooks_session_tokens*.py",
    "test_mcp_tool_gate*.py",
    "test_pre_tool_hook.py",
    "test_kb_live_run.py",
    "test_kb_hook*.py",
    "test_hook_paths_*.py",
    "test_hook_prefilter_differential.py",
    "test_prefilter_payload_cwd.py",
    "test_shell_syntax.py",
    "test_gate_probe.py",
    "test_eval_kb_gate.py",
    "test_agent_runtime_gate_translate.py",
    "test_agy_gate_translation.py",
)


def part_of(path: str | PurePath) -> str:
    """``gate`` or ``rest``: the part a test file is in, by its name alone."""
    name = PurePath(path).name
    return "gate" if any(fnmatch.fnmatchcase(name, p) for p in GATE_PATTERNS) else "rest"
