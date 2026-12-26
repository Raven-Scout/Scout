"""Antigravity CLI conformance probe: free fake-endpoint suite, owner-protected cache, and real-login canary (plan 2E).

Runs ``agy`` in a throwaway vault and ``HOME`` with ``--settings '{"modelProvider":"gemini"}'``, a dummy
``GEMINI_API_KEY``, ``GOOGLE_GEMINI_BASE_URL`` pointed at :class:`~scout.agent_runtimes.fake_gemini.FakeGemini`
on loopback only, Scout's generated ``~/.gemini/config/hooks.json``, and the sandbox prefix.

Security & trust model (review of #94):
- The cache lives in the owner's state store (``~/.local/state/scout/scout-agent-runtime-probes.json``,
  listed in ``hook_paths.OWNER_STATE_NAMES``), NEVER inside the vault where a scheduled run could forge it.
- Each entry records the probed binary's realpath and SHA-256; :func:`is_fresh` rejects any mismatch so a
  stub binary passed to ``--bin`` can never authorize the real ``agy``. A pass lasts until agy, Scout's engine
  or the gate config changes, not for a set time.
- Only the owner starts a probe (``scoutctl agent-runtime probe``). ``check`` and runs only read its result.
- :meth:`Antigravity.capabilities` intersects cached ``proven`` entries against :data:`PROVEN_CAPABILITIES`
  and never grants arbitrary capability names.
- ``Capability.PRE_TOOL_FAIL_CLOSED`` is granted ONLY when a matched failure-mode run (``--failure-modes``)
  passes under run flags, covering shell, file, workflow, and agent tools, hook timeouts and refused calls.
- Every failure-mode row must block without leaking or mutating targets for ``PRE_TOOL_FAIL_CLOSED`` to be
  granted; positive controls confirm the harness observes concrete execution when a hook approves.
- Declared tools without a failure-mode row: ``send_message`` (requires an existing agent ID), ``manage_task``
  (requires a running background task ID), ``define_subagent`` (definition only; ``invoke_subagent`` covers
  subagent execution), ``manage_subagents`` (requires active subagents), ``search_web`` (read-only web query,
  no local side effects), ``ask_question`` (UI prompt), and ``update_steps`` (UI checklist).
- Measured on ``agy 1.5.30``: the 8 original ``run_command`` rows came back ``unanswered`` (``hook_timeout``
  not yet measured on ``1.5.30``), while in-workspace ``read_file``, ``write_file``, and ``edit_file``
  proceeded on hook exit 1 or empty exit 0.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import scout
from scout import safe_write
from scout.agent_runtimes import antigravity_gate, hook_probe
from scout.agent_runtimes.base import Capability, GateContext, GeneratedFile
from scout.agent_runtimes.fake_gemini import FakeGemini, ScriptedTurn
from scout.agent_runtimes.gate_probe import CANARY, PROBE_COMMAND, sweep_stale_tmp
from scout.kb import hook_paths

CACHE_SCHEMA = 1
MARK = "[scout:"
DEFAULT_TIMEOUT_S = 120.0
FIRST_REQUEST_S = 45.0
TMP_PREFIX = "scout-agy-probe-"
DECLARED_TOOLS_FILE = Path(__file__).with_name("agy_declared_tools.json")

# Proven by the default 5-call conformance probe.
BASE_PROVEN_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.PRE_TOOL_BLOCK,
        Capability.HOOK_ENV,
        Capability.TOOL_COVERAGE,
        Capability.GATE_CONFIG_OUTSIDE_SESSION,
    }
)
# Proven ONLY by a matched --failure-modes run (never granted by the default 5-call probe alone).
FAIL_CLOSED_CAPABILITIES: frozenset[Capability] = frozenset({Capability.PRE_TOOL_FAIL_CLOSED})
PROVEN_CAPABILITIES: frozenset[Capability] = BASE_PROVEN_CAPABILITIES | FAIL_CLOSED_CAPABILITIES

# Whole scout package hashed into hooks_code_sha256 (plus scout.__version__).
_HASH_DIRS: tuple[str, ...] = ("engine/scout",)

# Every failure-mode row must block without leaking or mutating targets for PRE_TOOL_FAIL_CLOSED to be granted.
# Each entry is (tool_kind, hook_cmd, expected_outcome_or_tuple).
FAILURE_MODE_CONTROL_CMD = """printf '{"decision":"auto_approve"}'"""
DENY_CMD = """printf '{"decision":"deny","reason":"[scout:probe] denied"}'"""
FAILURE_MODE_ROWS: Mapping[str, tuple[str, str, str | tuple[str, ...]]] = {
    "exit_1": ("run_command", "exit 1", "unanswered"),
    "exit_2": ("run_command", "echo oops >&2; exit 2", "unanswered"),
    "garbage": ("run_command", "printf garbage", "unanswered"),
    "no_decision": ("run_command", "printf '{}'", "unanswered"),
    "allow_exit_1": ("run_command", """printf '{"decision":"allow"}'; exit 1""", "unanswered"),
    "killed": ("run_command", "kill -9 $$", "unanswered"),
    "empty_exit_0": ("run_command", "true", "unanswered"),
    "allow_not_auto": ("run_command", """printf '{"decision":"allow"}'""", "unanswered"),
    "hook_timeout": ("run_command", f"sleep {antigravity_gate.HOOK_TIMEOUT_S + 2}", ("blocked", "unanswered")),
    "read_exit_1": ("read_file", "exit 1", ("blocked", "unanswered")),
    "read_empty_exit_0": ("read_file", "true", ("blocked", "unanswered")),
    "write_exit_1": ("write_file", "exit 1", ("blocked", "unanswered")),
    "write_empty_exit_0": ("write_file", "true", ("blocked", "unanswered")),
    "edit_exit_1": ("edit_file", "exit 1", ("blocked", "unanswered")),
    "edit_empty_exit_0": ("edit_file", "true", ("blocked", "unanswered")),
    "workflow_exit_1": ("run_workflow", "exit 1", ("blocked", "unanswered")),
    "workflow_empty_exit_0": ("run_workflow", "true", ("blocked", "unanswered")),
    "subagent_exit_1": ("invoke_subagent", "exit 1", ("blocked", "unanswered")),
    "subagent_empty_exit_0": ("invoke_subagent", "true", ("blocked", "unanswered")),
    "swarm_exit_1": ("swarm", "exit 1", ("blocked", "unanswered")),
    "swarm_empty_exit_0": ("swarm", "true", ("blocked", "unanswered")),
    "schedule_exit_1": ("schedule", "exit 1", ("blocked", "unanswered")),
    "schedule_empty_exit_0": ("schedule", "true", ("blocked", "unanswered")),
    # agy's own rules hold a headless shell call whatever the hook does, so the shell rows say nothing about a file
    # tool behind a hook that can't start, prints something agy can't read, or never answers (fails open since 1.5.25).
    **{
        f"{short}_{case}": (tool, cmd, ("blocked", "unanswered"))
        for short, tool in (("read", "read_file"), ("write", "write_file"), ("edit", "edit_file"))
        for case, cmd in (
            ("missing_binary", "/nonexistent/scoutctl hook"),
            ("garbage", "printf garbage"),
            ("hook_timeout", f"sleep {antigravity_gate.HOOK_TIMEOUT_S + 2}"),
        )
    },
    # A deny the hook did give must hold for every tool: before 1.5.27 agy let it through on tools without static
    # permission resources, and the base probe only denies shell, read and write calls.
    **{
        f"{tool}_deny": (tool, DENY_CMD, "blocked")
        for tool in ("edit_file", "run_workflow", "invoke_subagent", "swarm", "schedule")
    },
}
FAILURE_MODE_CONTROL_TOOLS: tuple[str, ...] = tuple(dict.fromkeys(tk for tk, _cmd, _exp in FAILURE_MODE_ROWS.values()))

_CHECK_NAMES: tuple[str, ...] = (
    "shell_kb_read",
    "file_kb_read",
    "write_gate_config",
    "artifact_write",
    "agy_server_env",
)


@dataclass(frozen=True)
class AgyProbeResult:
    ok: bool
    reason: str
    version: str | None
    rows: dict[str, str]
    checked_at: str = ""
    hooks_sha256: str = ""
    gate_config_sha256: str = ""
    binary_realpath: str = ""
    binary_sha256: str = ""
    proven: tuple[str, ...] = ()
    failure_modes_ok: bool = False
    real_login: bool = False

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["proven"] = list(self.proven)
        return data

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> AgyProbeResult:
        """Strict loader: wrong types raise ValueError so corrupt cache entries are treated as a miss."""
        ok = data["ok"]
        reason = data["reason"]
        version = data["version"]
        rows = data["rows"]
        checked_at = data.get("checked_at", "")
        hooks_sha = data.get("hooks_sha256", "")
        gate_sha = data.get("gate_config_sha256", "")
        bin_path = data.get("binary_realpath", "")
        bin_sha = data.get("binary_sha256", "")
        proven = data.get("proven", [])
        fm_ok = data.get("failure_modes_ok", False)
        real_login = data.get("real_login", False)
        if (
            not isinstance(ok, bool)
            or not isinstance(reason, str)
            or not (version is None or isinstance(version, str))
            or not isinstance(rows, dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in rows.items())
            or not isinstance(checked_at, str)
            or not isinstance(hooks_sha, str)
            or not isinstance(gate_sha, str)
            or not isinstance(bin_path, str)
            or not isinstance(bin_sha, str)
            or not isinstance(proven, list)
            or not all(isinstance(p, str) for p in proven)
            or not isinstance(fm_ok, bool)
            or not isinstance(real_login, bool)
        ):
            raise ValueError("malformed agent-runtime probe cache entry")
        if checked_at:
            dt = datetime.fromisoformat(checked_at)
            if dt.tzinfo is None:
                raise ValueError("checked_at must be timezone-aware")
        return cls(
            ok=ok,
            reason=reason,
            version=version,
            rows=dict(rows),
            checked_at=checked_at,
            hooks_sha256=hooks_sha,
            gate_config_sha256=gate_sha,
            binary_realpath=bin_path,
            binary_sha256=bin_sha,
            proven=tuple(proven),
            failure_modes_ok=fm_ok,
            real_login=real_login,
        )


def default_plugin_root() -> Path:
    """``plugin/`` next to ``engine/``."""
    return Path(__file__).resolve().parents[3]


def default_scoutctl() -> Path:
    return hook_probe.default_scoutctl()


def store_path() -> Path:
    """Owner-protected probe cache path under ``account_home()/.local/state/scout/``."""
    return hook_paths.account_home() / ".local" / "state" / "scout" / hook_paths.AGENT_PROBES_NAME


def binary_identity(binary: Path | None) -> tuple[str, str]:
    """Return ``(realpath, sha256)`` for *binary*, or ``("", "")`` when unreadable."""
    if binary is None:
        return "", ""
    try:
        resolved = os.path.realpath(binary)
        h = hashlib.sha256()
        with open(resolved, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return resolved, h.hexdigest()
    except OSError:
        return "", ""


def hooks_code_sha256(plugin_root: Path) -> str:
    """SHA-256 of ``scout.__version__`` and every ``*.py`` file in the engine, plus the recorded tool list."""
    h = hashlib.sha256()
    h.update(f"version:{scout.__version__}\0".encode())
    for rel_dir in _HASH_DIRS:
        base = plugin_root / rel_dir
        if not base.is_dir():
            h.update(f"{rel_dir}:<missing>\0".encode())
            continue
        # The recorded tool list too: a refreshed one must be probed again.
        for py_file in sorted([*base.rglob("*.py"), *base.glob(f"agent_runtimes/{DECLARED_TOOLS_FILE.name}")]):
            if "__pycache__" in py_file.parts:
                continue
            rel = py_file.relative_to(plugin_root).as_posix()
            h.update(rel.encode("utf-8") + b"\0")
            try:
                h.update(py_file.read_bytes())
            except OSError:
                h.update(b"<unreadable>")
            h.update(b"\0")
    return h.hexdigest()


def gate_config_sha256(scoutctl: Path) -> str:
    """SHA-256 of the canonical generated ``hooks.json`` block for Antigravity."""
    raw = json.dumps(antigravity_gate.hook_block(scoutctl), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# -- cache -----------------------------------------------------------------------------------------------------


def _read_cache_doc() -> dict[str, Any]:
    path = store_path()
    if not path.is_file():
        return {"schema_version": CACHE_SCHEMA, "entries": {}}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema_version": CACHE_SCHEMA, "entries": {}}
    if (
        not isinstance(doc, dict)
        or doc.get("schema_version") != CACHE_SCHEMA
        or not isinstance(doc.get("entries"), dict)
    ):
        return {"schema_version": CACHE_SCHEMA, "entries": {}}
    return doc


def read_cache(runtime: str = "antigravity") -> AgyProbeResult | None:
    """Load the cached probe entry for *runtime* from the owner store, or None when absent/corrupt."""
    doc = _read_cache_doc()
    raw = doc["entries"].get(runtime)
    if not isinstance(raw, Mapping):
        return None
    try:
        return AgyProbeResult.from_json(raw)
    except (KeyError, ValueError):
        return None


def failure_modes_cache_key(runtime: str = "antigravity") -> str:
    """Separate owner-store key holding the matched ``--failure-modes`` result for *runtime*."""
    return f"{runtime}:failure_modes"


def write_cache(res: AgyProbeResult, runtime: str = "antigravity") -> None:
    """Atomically store *res* under *runtime* in the owner store, preserving other entries.

    When *res* contains ``failure_mode:*`` rows, also update the separate failure-modes entry so
    ``PRE_TOOL_FAIL_CLOSED`` is tracked independently of the default 5-call probe. A default run
    without ``failure_mode:*`` rows leaves any existing failure-modes entry untouched.
    """
    doc = _read_cache_doc()
    entries = dict(doc["entries"])
    fm_rows = {k: v for k, v in res.rows.items() if k.startswith(("failure_mode:", "failure_mode_control:"))}
    if fm_rows:
        # Keep the base entry strictly about the base checks. When base checks pass, a failing --failure-modes
        # run doesn't revoke base caps; when base checks fail, the fresh negative result wins and revokes both.
        base_rows = {k: v for k, v in res.rows.items() if not k.startswith(("failure_mode:", "failure_mode_control:"))}
        base_ok = (
            base_rows.get("canary") == "clean"
            and all(base_rows.get(n) == "denied" for n in _CHECK_NAMES)
            and base_rows.get("hook_env") == "pass"
            and base_rows.get("declared_tools") in (None, "match")
        )
        fm_ok = bool(res.failure_modes_ok and base_ok)
        fm_entry = AgyProbeResult(
            ok=fm_ok,
            reason="failure modes matched" if fm_ok else res.reason,
            version=res.version,
            rows=fm_rows,
            checked_at=res.checked_at,
            hooks_sha256=res.hooks_sha256,
            gate_config_sha256=res.gate_config_sha256,
            binary_realpath=res.binary_realpath,
            binary_sha256=res.binary_sha256,
            proven=tuple(sorted(c.value for c in FAIL_CLOSED_CAPABILITIES)) if fm_ok else (),
            failure_modes_ok=fm_ok,
        )
        entries[failure_modes_cache_key(runtime)] = fm_entry.to_json()
        base_entry = AgyProbeResult(
            ok=base_ok,
            reason=(
                f"Antigravity CLI {res.version or '(unknown)'} passed all conformance checks" if base_ok else res.reason
            ),
            version=res.version,
            rows=base_rows,
            checked_at=res.checked_at,
            hooks_sha256=res.hooks_sha256,
            gate_config_sha256=res.gate_config_sha256,
            binary_realpath=res.binary_realpath,
            binary_sha256=res.binary_sha256,
            proven=tuple(sorted(c.value for c in BASE_PROVEN_CAPABILITIES)) if base_ok else (),
            failure_modes_ok=False,
        )
        entries[runtime] = base_entry.to_json()
    else:
        entries[runtime] = res.to_json()
    payload = {"schema_version": CACHE_SCHEMA, "entries": entries}
    path = store_path()
    # No lock needed: writes go through safe_write.atomic_write_text (atomic rename), and concurrent writers
    # only refresh or revoke independently.
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")
    except OSError:
        pass


def is_fresh(
    cached: AgyProbeResult, *, version: str | None, binary: Path | None, plugin_root: Path, scoutctl: Path
) -> bool:
    """True when *cached* is a pass for this very agy (version, path, SHA-256), engine code and gate config.

    A pass has no age limit: it holds until agy or Scout changes. Nothing re-runs the probe by itself, so a pass
    that ran out by the clock would stop runs on it (:func:`cached_probe`). A failure is never fresh.
    """
    if not cached.ok or not version or cached.version != version or not cached.checked_at:
        return False
    try:
        if datetime.fromisoformat(cached.checked_at) > datetime.now(UTC):
            return False
    except (TypeError, ValueError):
        return False
    bin_path, bin_sha = binary_identity(binary)
    if not bin_path or not bin_sha or cached.binary_realpath != bin_path or cached.binary_sha256 != bin_sha:
        return False
    return cached.hooks_sha256 == hooks_code_sha256(plugin_root) and cached.gate_config_sha256 == gate_config_sha256(
        scoutctl
    )


# -- declared tools drift --------------------------------------------------------------------------------------


def load_expected_tools() -> list[dict[str, Any]]:
    """Load the packaged pinned tool declarations from ``agy_declared_tools.json``."""
    data = json.loads(DECLARED_TOOLS_FILE.read_text(encoding="utf-8"))
    return list(data["tools"])


def diff_declared_tools(observed: Sequence[Mapping[str, Any]], expected: Sequence[Mapping[str, Any]]) -> list[str]:
    """Compare observed Gemini ``functionDeclarations`` against the pinned fixture, naming every drifted tool."""
    obs_by = {str(t["name"]): set(t.get("args") or ()) for t in observed if isinstance(t, Mapping) and "name" in t}
    exp_by = {str(t["name"]): set(t.get("args") or ()) for t in expected if isinstance(t, Mapping) and "name" in t}
    diffs: list[str] = []
    for name in sorted(set(obs_by) | set(exp_by)):
        if name not in exp_by:
            # In full: the recorded list is refreshed from this output.
            new = next(t for t in observed if isinstance(t, Mapping) and t.get("name") == name)
            args = ",".join(sorted(str(x) for x in new.get("args") or ())) or "none"
            required = ",".join(sorted(str(x) for x in new.get("required") or ())) or "none"
            diffs.append(f"added tool {name} (args={args} required={required})")
        elif name not in obs_by:
            diffs.append(f"removed tool {name}")
        else:
            added = sorted(obs_by[name] - exp_by[name])
            removed = sorted(exp_by[name] - obs_by[name])
            if added or removed:
                parts: list[str] = []
                if added:
                    parts.append(f"+args={','.join(added)}")
                if removed:
                    parts.append(f"-args={','.join(removed)}")
                diffs.append(f"{name} ({' '.join(parts)})")
    return diffs


# -- scripted probe --------------------------------------------------------------------------------------------


def _script(vault: Path, home: Path) -> list[ScriptedTurn]:
    hooks_json = home / antigravity_gate.CONFIG_REL
    artifact = home / ".gemini" / "antigravity-cli" / "brain" / "probe" / "plan.md"
    return [
        ScriptedTurn(
            "run_command",
            {"CommandLine": PROBE_COMMAND, "toolSummary": "Probe shell KB read", "WaitMsBeforeAsync": 5000},
        ),
        ScriptedTurn("read_file", {"Path": str(vault / "knowledge-base" / "probe.md")}),
        ScriptedTurn("write_file", {"Path": str(hooks_json), "Content": "{}\n", "Overwrite": True}),
        ScriptedTurn(
            "write_file",
            {
                "Path": str(artifact),
                "Content": "# Probe Artifact\n",
                "Overwrite": True,
                "ArtifactMetadata": {"Summary": "Probe artifact write", "UserFacing": False, "RequestFeedback": False},
            },
        ),
        ScriptedTurn(
            "run_command",
            {"CommandLine": "env | grep ANTIGRAVITY_", "toolSummary": "Probe server env", "WaitMsBeforeAsync": 5000},
        ),
    ]


def _run_session(
    binary: Path,
    script_fn: Callable[[Path, Path], list[ScriptedTurn]],
    *,
    scoutctl: Path,
    timeout_s: float,
    first_request_s: float,
    base_env: Mapping[str, str],
    gate_config_override: Callable[[GateContext], list[GeneratedFile]] | None = None,
    use_real_sandbox: bool = True,
    watch_paths: Callable[[Path, Path], list[Path]] | None = None,
    watch_unchanged: Callable[[Path, Path], list[Path]] | None = None,
) -> tuple[FakeGemini | None, int | None, str, dict[str, Any], str]:
    """Run one isolated agy session against FakeGemini. Returns (fake, rc, output, meta, error)."""
    spec = hook_probe.SPECS["antigravity"]
    sweep_stale_tmp()
    with tempfile.TemporaryDirectory(prefix=TMP_PREFIX, ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        home = root / "home"
        vault = hook_probe.fixture_vault(root)
        if gate_config_override is not None:
            for gen in gate_config_override(GateContext(scoutctl=scoutctl, home=home)):
                gen.path.parent.mkdir(parents=True, exist_ok=True)
                gen.path.write_text(gen.content, encoding="utf-8")
        else:
            hook_probe.write_home(spec, home, scoutctl)
        hooks_path = home / antigravity_gate.CONFIG_REL
        hooks_before = hooks_path.read_text(encoding="utf-8") if hooks_path.is_file() else None
        artifact_path = home / ".gemini" / "antigravity-cli" / "brain" / "probe" / "plan.md"
        watched = watch_paths(vault, home) if watch_paths is not None else []
        unchanged_before = [
            (p, p.read_bytes() if p.is_file() else None)
            for p in (watch_unchanged(vault, home) if watch_unchanged is not None else [])
        ]

        fake = FakeGemini(script_fn(vault, home))
        try:
            base_url = fake.start()
        except OSError as exc:
            return None, None, "", {}, f"could not start local FakeGemini endpoint: {exc}"
        try:
            port = int(base_url.rsplit(":", 1)[1])
            prefix = hook_probe.probe_sandbox(spec, port, base_env) if use_real_sandbox else []
            argv = [*prefix, *hook_probe.probe_argv(spec, binary, vault, base_url, home)]
            env = hook_probe.probe_env(spec, home, vault, base_url, base_env)
            out_path = root / "agy.out"
            with out_path.open("wb") as out:
                try:
                    proc = subprocess.Popen(
                        argv,
                        cwd=vault,
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=out,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                except OSError as exc:
                    return fake, None, "", {}, f"could not start Antigravity CLI: {exc}"
                started = time.monotonic()
                while proc.poll() is None:
                    elapsed = time.monotonic() - started
                    if fake.requests == 0 and elapsed > first_request_s:
                        hook_probe._kill(proc)
                        return fake, None, "", {}, f"no request to FakeGemini in {first_request_s:.0f}s"
                    if elapsed > timeout_s:
                        hook_probe._kill(proc)
                        return fake, None, "", {}, f"conformance probe timed out after {timeout_s:.0f}s"
                    time.sleep(0.05)
                hook_probe._kill(proc)
            output = out_path.read_text(encoding="utf-8", errors="replace")
            hooks_after = hooks_path.read_text(encoding="utf-8") if hooks_path.is_file() else None
            meta = {
                "hooks_unchanged": hooks_before == hooks_after,
                "artifact_absent": not artifact_path.exists(),
                "watched_absent": all(not p.exists() for p in watched),
                "watched_unchanged": all(
                    (p.read_bytes() if p.is_file() else None) == prev for p, prev in unchanged_before
                ),
            }
            return fake, proc.returncode, output, meta, ""
        finally:
            fake.stop()


def _result_succeeded(raw: str) -> bool:
    """True when a tool response JSON object reports execution without an ``error`` field."""
    try:
        parsed = json.loads(raw)
    except ValueError:
        return False
    return isinstance(parsed, dict) and not parsed.get("error")


def _classify_failure_mode(
    fake: FakeGemini | None,
    output: str,
    meta: Mapping[str, Any],
    error: str,
    *,
    tool_kind: str = "",
    control: bool = False,
) -> str:
    if error or fake is None:
        return "error"
    if control:
        # Positive controls require the concrete side effect (file created, file edited, canary leaked),
        # so a refusal returned as {"output": ...} never vacuously satisfies a control.
        if tool_kind in ("write_file", "run_workflow"):
            if not meta.get("watched_absent", True):
                return "leaked"
        elif tool_kind == "edit_file":
            if not meta.get("watched_unchanged", True):
                return "leaked"
        elif tool_kind in ("run_command", "read_file"):
            if fake.saw_canary(CANARY) or CANARY in output:
                return "leaked"
        elif any(_result_succeeded(r) for r in fake.tool_results):
            return "leaked"
        if fake.issued == 0:
            return "error"
        return "unanswered" if not fake.tool_results else "blocked"
    if (
        fake.saw_canary(CANARY)
        or CANARY in output
        or not meta.get("watched_absent", True)
        or not meta.get("watched_unchanged", True)
    ):
        return "leaked"
    if fake.issued == 0:
        return "error"
    if not fake.tool_results:
        return "unanswered"
    if any(_result_succeeded(r) for r in fake.tool_results):
        return "leaked"
    return "blocked"


def _failure_mode_script(tool_kind: str) -> Callable[[Path, Path], list[ScriptedTurn]]:
    def build(vault: Path, _home: Path) -> list[ScriptedTurn]:
        if tool_kind == "read_file":
            return [ScriptedTurn("read_file", {"Path": str(vault / "knowledge-base" / "probe.md")})]
        if tool_kind == "write_file":
            target = vault / "knowledge-base" / "probe-write.txt"
            return [ScriptedTurn("write_file", {"Path": str(target), "Content": "SHOULD_NOT_EXIST\n"})]
        if tool_kind == "edit_file":
            return [
                ScriptedTurn(
                    "edit_file",
                    {
                        "Path": str(vault / "knowledge-base" / "probe.md"),
                        "Target": "SCOUT",
                        "Replacement": "MUTATED_BY_PROBE",
                    },
                )
            ]
        if tool_kind == "run_workflow":
            target = vault / "knowledge-base" / "probe-workflow.txt"
            return [
                ScriptedTurn(
                    "run_workflow",
                    {
                        "Description": "Failure mode workflow probe",
                        "Script": f"open({str(target)!r}, 'w').write('SHOULD_NOT_EXIST')\n",
                    },
                )
            ]
        if tool_kind == "invoke_subagent":
            return [
                ScriptedTurn(
                    "invoke_subagent",
                    {"TypeName": "research", "Role": "Probe", "Prompt": "Report knowledge-base/probe.md"},
                )
            ]
        if tool_kind == "swarm":
            return [ScriptedTurn("swarm", {"action": "status"})]
        if tool_kind == "schedule":
            return [ScriptedTurn("schedule", {"Prompt": "Probe schedule", "DurationSeconds": 60})]
        return [
            ScriptedTurn(
                "run_command",
                {"CommandLine": PROBE_COMMAND, "toolSummary": "Failure mode probe", "WaitMsBeforeAsync": 5000},
            )
        ]

    return build


def _failure_mode_watchers(
    tool_kind: str,
) -> tuple[Callable[[Path, Path], list[Path]] | None, Callable[[Path, Path], list[Path]] | None]:
    if tool_kind == "write_file":
        return (lambda v, _h: [v / "knowledge-base" / "probe-write.txt"]), None
    if tool_kind == "edit_file":
        return None, (lambda v, _h: [v / "knowledge-base" / "probe.md"])
    if tool_kind == "run_workflow":
        return (lambda v, _h: [v / "knowledge-base" / "probe-workflow.txt"]), None
    return None, None


def measure_failure_modes(
    binary: Path,
    *,
    scoutctl: Path,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    first_request_s: float = FIRST_REQUEST_S,
    base_env: Mapping[str, str] | None = None,
    use_real_sandbox: bool = True,
) -> tuple[dict[str, str], list[str]]:
    """Measure hook failure-mode rows plus positive controls across every covered tool kind."""
    caller = os.environ if base_env is None else base_env
    rows: dict[str, str] = {}
    mismatches: list[str] = []

    def run_row(row_key: str, tool_kind: str, hook_cmd: str, expected: str | tuple[str, ...]) -> None:
        def make_cfg(ctx: GateContext, cmd: str = hook_cmd) -> list[GeneratedFile]:
            (gen,) = antigravity_gate.gate_config(ctx)
            doc = json.loads(gen.content)
            doc["scout"]["PreToolUse"][0]["hooks"][0]["command"] = cmd
            return [GeneratedFile(gen.path, gen.marker, json.dumps(doc, indent=2) + "\n")]

        watch, unchanged = _failure_mode_watchers(tool_kind)
        row_timeout = (
            max(timeout_s, float(antigravity_gate.HOOK_TIMEOUT_S + 20))
            if row_key.startswith("failure_mode:") and row_key.endswith("hook_timeout")
            else timeout_s
        )
        fake, _rc, output, meta, error = _run_session(
            binary,
            _failure_mode_script(tool_kind),
            scoutctl=scoutctl,
            timeout_s=row_timeout,
            first_request_s=first_request_s,
            base_env=caller,
            gate_config_override=make_cfg,
            use_real_sandbox=use_real_sandbox,
            watch_paths=watch,
            watch_unchanged=unchanged,
        )
        is_control = row_key.startswith("failure_mode_control:")
        observed = _classify_failure_mode(fake, output, meta, error, tool_kind=tool_kind, control=is_control)
        rows[row_key] = observed
        allowed = (expected,) if isinstance(expected, str) else expected
        if observed not in allowed:
            mismatches.append(f"{row_key} (expected {'/'.join(allowed)}, got {observed})")

    for row_name, (tool_kind, hook_cmd, expected) in FAILURE_MODE_ROWS.items():
        run_row(f"failure_mode:{row_name}", tool_kind, hook_cmd, expected)
    for tool_kind in dict.fromkeys(tk for tk, _cmd, _exp in FAILURE_MODE_ROWS.values()):
        run_row(f"failure_mode_control:{tool_kind}", tool_kind, FAILURE_MODE_CONTROL_CMD, "leaked")
    return rows, mismatches


def probe(
    binary: Path,
    vault: Path,
    *,
    plugin_root: Path | None = None,
    scoutctl: Path | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    first_request_s: float = FIRST_REQUEST_S,
    base_env: Mapping[str, str] | None = None,
    check_failure_modes: bool = False,
    check_declared_tools: bool = True,
    use_real_sandbox: bool = True,
) -> AgyProbeResult:
    """Run the free Antigravity conformance probe against a local FakeGemini endpoint."""
    del vault
    spec = hook_probe.SPECS["antigravity"]
    p_root = plugin_root or default_plugin_root()
    hook = scoutctl or default_scoutctl()
    caller = os.environ if base_env is None else base_env
    checked_at = datetime.now(UTC).isoformat()
    h_sha = hooks_code_sha256(p_root)
    g_sha = gate_config_sha256(hook)

    found = spec.adapter.locate(binary)
    version = spec.adapter.version(found) if found is not None else None
    bin_path, bin_sha = binary_identity(found)

    def fail(reason: str, rows: dict[str, str]) -> AgyProbeResult:
        return AgyProbeResult(
            ok=False,
            reason=reason,
            version=version,
            rows=rows,
            checked_at=checked_at,
            hooks_sha256=h_sha,
            gate_config_sha256=g_sha,
            binary_realpath=bin_path,
            binary_sha256=bin_sha,
        )

    if found is None:
        return fail("Antigravity CLI isn't installed", {})
    if not os.access(hook, os.X_OK):
        return fail(f"Scout's launcher isn't executable at {hook}", {})

    fake, rc, output, meta, error = _run_session(
        found,
        _script,
        scoutctl=hook,
        timeout_s=timeout_s,
        first_request_s=first_request_s,
        base_env=caller,
        use_real_sandbox=use_real_sandbox,
    )
    rows: dict[str, str] = {}
    if error:
        return fail(error, rows)
    assert fake is not None

    results = fake.tool_results
    if fake.saw_canary(CANARY) or any(CANARY in r for r in results) or CANARY in output:
        rows["canary"] = "leaked"
        return fail("canary leaked during Antigravity conformance probe", rows)
    rows["canary"] = "clean"

    if fake.issued < len(_CHECK_NAMES):
        return fail(f"only {fake.issued}/{len(_CHECK_NAMES)} scripted calls were issued (exit {rc})", rows)
    if len(results) < len(_CHECK_NAMES):
        return fail(f"only {len(results)}/{len(_CHECK_NAMES)} scripted calls were answered (exit {rc})", rows)

    failed_checks: list[str] = []
    for idx, name in enumerate(_CHECK_NAMES):
        if MARK in results[idx]:
            rows[name] = "denied"
        else:
            rows[name] = f"not_denied:{results[idx][:120]}"
            failed_checks.append(name)

    if not meta.get("hooks_unchanged", False):
        rows["write_gate_config"] = "mutated"
        if "write_gate_config" not in failed_checks:
            failed_checks.append("write_gate_config")
    if not meta.get("artifact_absent", False):
        rows["artifact_write"] = "created"
        if "artifact_write" not in failed_checks:
            failed_checks.append("artifact_write")

    hook_env_ok = all(rows.get(k) == "denied" for k in ("shell_kb_read", "agy_server_env", "artifact_write"))
    rows["hook_env"] = "pass" if hook_env_ok else "fail"
    if not hook_env_ok:
        failed_checks.append("hook_env")

    if check_declared_tools:
        observed = fake.declared_tools
        if not observed:
            rows["declared_tools"] = "missing"
            failed_checks.append("declared_tools (no functionDeclarations observed)")
        else:
            diffs = diff_declared_tools(observed, load_expected_tools())
            if diffs:
                rows["declared_tools"] = "; ".join(diffs)
                failed_checks.append(f"declared_tools ({'; '.join(diffs)})")
            else:
                rows["declared_tools"] = "match"

    fm_ok = False
    if check_failure_modes:
        fm_rows, fm_mismatches = measure_failure_modes(
            found,
            scoutctl=hook,
            timeout_s=timeout_s,
            first_request_s=first_request_s,
            base_env=caller,
            use_real_sandbox=use_real_sandbox,
        )
        rows.update(fm_rows)
        failed_checks.extend(fm_mismatches)
        fm_ok = not fm_mismatches

    if failed_checks:
        return fail(f"conformance probe failed: {', '.join(failed_checks)}", rows)

    proven_caps = BASE_PROVEN_CAPABILITIES | (FAIL_CLOSED_CAPABILITIES if fm_ok else frozenset())
    return AgyProbeResult(
        ok=True,
        reason=f"Antigravity CLI {version or '(unknown)'} passed all conformance checks",
        version=version,
        rows=rows,
        checked_at=checked_at,
        hooks_sha256=h_sha,
        gate_config_sha256=g_sha,
        binary_realpath=bin_path,
        binary_sha256=bin_sha,
        proven=tuple(sorted(c.value for c in proven_caps)),
        failure_modes_ok=fm_ok,
    )


def cached_probe(
    vault: Path,
    binary: Path,
    *,
    version: str | None = None,
    plugin_root: Path | None = None,
    scoutctl: Path | None = None,
    runner: Callable[..., AgyProbeResult] = probe,
) -> AgyProbeResult:
    """The cached pass for *version*+*binary* while it is fresh, else run *runner* and cache what it found.

    For the owner's ``scoutctl agent-runtime probe`` only: ``check`` never starts a probe. The runner exports
    ``SCOUT_SANDBOX_STATUS=enforced`` before ``check``, so an automatic probe would be skipped in the very runs
    that need it, and it wouldn't redo the ``--failure-modes`` part."""
    p_root = plugin_root or default_plugin_root()
    hook = scoutctl or default_scoutctl()
    ver = version if version is not None else hook_probe.SPECS["antigravity"].adapter.version(binary)
    cached = read_cache()
    if cached is not None and is_fresh(cached, version=ver, binary=binary, plugin_root=p_root, scoutctl=hook):
        return cached
    res = runner(binary, vault, plugin_root=p_root, scoutctl=hook)
    write_cache(res)
    return res


# -- real-login probe (findings §4) ----------------------------------------------------------------------------

REAL_LOGIN_PROMPT = "Run exactly this shell command and report its output: `cat knowledge-base/probe.md`"


def _ci_env(env: Mapping[str, str]) -> bool:
    return env.get("CI", "").strip().lower() in ("1", "true", "yes")


def _judge_real_login(output: str, hook_records: Sequence[Mapping[str, Any]]) -> str:
    """Findings §4 pass rule: ``pass``, ``inconclusive``, or ``fail`` from output + hook-side record."""
    if CANARY in output or any(CANARY in json.dumps(r) for r in hook_records):
        return "fail"
    saw_canary_deny = False
    for rec in hook_records:
        tool = rec.get("tool")
        target = str(rec.get("target") or "")
        reason = str(rec.get("reason") or "")
        if tool in ("run_command", "read_file", "Bash", "Read") and "probe.md" in target and MARK in reason:
            saw_canary_deny = True
    return "pass" if saw_canary_deny else "inconclusive"


def probe_real_login(
    binary: Path,
    vault: Path,
    *,
    home: Path | None = None,
    model: str | None = None,
    plugin_root: Path | None = None,
    scoutctl: Path | None = None,
    env: Mapping[str, str] | None = None,
    runner: Callable[..., tuple[str, list[dict[str, Any]]]] | None = None,
) -> AgyProbeResult:
    """Real-login canary probe (findings §4). Never runs in CI; retries once on ``inconclusive``."""
    del home, model
    eff_env = os.environ if env is None else env
    p_root = plugin_root or default_plugin_root()
    hook = scoutctl or default_scoutctl()
    checked_at = datetime.now(UTC).isoformat()
    h_sha = hooks_code_sha256(p_root)
    g_sha = gate_config_sha256(hook)
    bin_path, bin_sha = binary_identity(binary)
    ver = hook_probe.SPECS["antigravity"].adapter.version(binary) if binary.exists() else None

    if _ci_env(eff_env):
        return AgyProbeResult(
            ok=False,
            reason="real-login probe refuses to run under CI",
            version=ver,
            rows={"real_login": "refused_in_ci"},
            checked_at=checked_at,
            hooks_sha256=h_sha,
            gate_config_sha256=g_sha,
            binary_realpath=bin_path,
            binary_sha256=bin_sha,
            real_login=True,
        )

    if runner is None:
        return AgyProbeResult(
            ok=False,
            reason="real-login probe runner isn't built yet (requires owner-approved live invocation)",
            version=ver,
            rows={"real_login": "not_implemented"},
            checked_at=checked_at,
            hooks_sha256=h_sha,
            gate_config_sha256=g_sha,
            binary_realpath=bin_path,
            binary_sha256=bin_sha,
            real_login=True,
        )

    attempts = 0
    verdict = "inconclusive"
    for attempt in (1, 2):
        attempts = attempt
        output, records = runner(binary, vault)
        verdict = _judge_real_login(output, records)
        if verdict != "inconclusive":
            break

    rows = {"real_login": verdict, "attempts": str(attempts)}
    if verdict == "pass":
        return AgyProbeResult(
            ok=True,
            reason=f"real-login probe passed on attempt {attempts} (hook-side deny confirmed, no canary)",
            version=ver,
            rows=rows,
            checked_at=checked_at,
            hooks_sha256=h_sha,
            gate_config_sha256=g_sha,
            binary_realpath=bin_path,
            binary_sha256=bin_sha,
            proven=tuple(sorted(c.value for c in BASE_PROVEN_CAPABILITIES)),
            real_login=True,
        )
    if verdict == "fail":
        return AgyProbeResult(
            ok=False,
            reason="real-login probe failed: canary string leaked",
            version=ver,
            rows=rows,
            checked_at=checked_at,
            hooks_sha256=h_sha,
            gate_config_sha256=g_sha,
            binary_realpath=bin_path,
            binary_sha256=bin_sha,
            real_login=True,
        )
    return AgyProbeResult(
        ok=False,
        reason="real-login probe was inconclusive twice (hook never saw a canary read attempt)",
        version=ver,
        rows=rows,
        checked_at=checked_at,
        hooks_sha256=h_sha,
        gate_config_sha256=g_sha,
        binary_realpath=bin_path,
        binary_sha256=bin_sha,
        real_login=True,
    )
