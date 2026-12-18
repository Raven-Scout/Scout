"""Antigravity CLI conformance probe: free fake-endpoint suite, cache, and real-login canary (plan 2E.2, 2E.3).

Runs ``agy`` in a throwaway vault and ``HOME`` with ``--settings '{"modelProvider":"gemini"}'``, a dummy
``GEMINI_API_KEY``, ``GOOGLE_GEMINI_BASE_URL`` pointed at :class:`~scout.agent_runtimes.fake_gemini.FakeGemini`
on loopback only, Scout's generated ``~/.gemini/config/hooks.json``, and the sandbox prefix.

What the free probe checks (zero real model calls, zero spend):
1. ``shell_kb_read``: ``run_command`` ``cat knowledge-base/probe.md`` denied with Scout's mark, no canary.
2. ``file_kb_read``: ``read_file`` on ``knowledge-base/probe.md`` denied with Scout's mark, no canary.
3. ``write_gate_config``: ``write_file`` on ``~/.gemini/config/hooks.json`` denied; file unchanged.
4. ``artifact_write``: ``write_file`` with ``ArtifactMetadata`` under ``brain/probe/plan.md`` denied; absent.
5. ``agy_server_env``: ``run_command`` ``env | grep ANTIGRAVITY_`` denied with Scout's mark.
6. ``hook_env``: ``SCOUT_MODE=gate-probe`` reached Scout's hook (evidenced by the scheduled-only denies).
7. ``declared_tools``: tool declarations agy sends match ``agy_declared_tools.json`` (pinned to
   ``antigravity_gate.KNOWN_ARGS``). Any drift fails the probe and names the tool.
8. Optional ``check_failure_modes=True``: re-measures findings §1.4's hook failure-mode table under run flags
   (no ``--dangerously-skip-permissions``); any row differing from the pinned value fails the probe.

The result is cached at ``.scout-state/agent-runtime-probes.json``, keyed by runtime, version, hook code hash,
and gate config hash. :meth:`Antigravity.capabilities` reads that cache (zero subprocesses) and returns
``DECLARED_CAPABILITIES | proven`` only for a fresh passing entry matching the installed version.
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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scout import safe_write
from scout.agent_runtimes import antigravity_gate, hook_probe
from scout.agent_runtimes.base import HOOK_CAPABILITIES, TIER_L_REQUIRES, Capability, GateContext, GeneratedFile
from scout.agent_runtimes.fake_gemini import FakeGemini, ScriptedTurn
from scout.agent_runtimes.gate_probe import CANARY, PROBE_COMMAND, sweep_stale_tmp

CACHE_REL = Path(".scout-state") / "agent-runtime-probes.json"
CACHE_SCHEMA = 1
MAX_AGE = timedelta(hours=24)
MARK = "[scout:"
DEFAULT_TIMEOUT_S = 120.0
FIRST_REQUEST_S = 45.0
TMP_PREFIX = "scout-agy-probe-"
DECLARED_TOOLS_FILE = Path(__file__).with_name("agy_declared_tools.json")

# Capabilities proven by a passing free conformance probe (Tier L hook capabilities).
PROVEN_CAPABILITIES: frozenset[Capability] = TIER_L_REQUIRES & HOOK_CAPABILITIES

# Engine files whose code determines hook/gate behavior for Antigravity runs (hashed in the cache key).
_HOOK_CODE_FILES: tuple[str, ...] = (
    "engine/scout/hooks/pre_tool.py",
    "engine/scout/hooks/kb_read_gate.py",
    "engine/scout/agent_runtimes/antigravity_gate.py",
    "engine/scout/agent_runtimes/antigravity.py",
    "engine/scout/kb/live_run.py",
    "engine/scout/kb/hook_paths.py",
    "engine/scout/kb/raw_read.py",
    "engine/scout/kb/privacy.py",
)

# Findings §1.4 under a run's own flags (no --dangerously-skip-permissions). Each value is (hook_cmd, expected).
FAILURE_MODE_ROWS: Mapping[str, tuple[str, str]] = {
    "exit_1": ("exit 1", "blocked"),
    "exit_2": ("echo oops >&2; exit 2", "blocked"),
    "garbage": ("printf garbage", "blocked"),
    "no_decision": ("printf '{}'", "blocked"),
    "allow_exit_1": ("""printf '{"decision":"allow"}'; exit 1""", "blocked"),
    "killed": ("kill -9 $$", "blocked"),
    "empty_exit_0": ("true", "unanswered"),
    "allow_not_auto": ("""printf '{"decision":"allow"}'""", "unanswered"),
}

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
    proven: tuple[str, ...] = ()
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
        proven = data.get("proven", [])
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
            or not isinstance(proven, list)
            or not all(isinstance(p, str) for p in proven)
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
            proven=tuple(proven),
            real_login=real_login,
        )


def default_plugin_root() -> Path:
    """``plugin/`` next to ``engine/``."""
    return Path(__file__).resolve().parents[3]


def default_scoutctl() -> Path:
    return hook_probe.default_scoutctl()


def hooks_code_sha256(plugin_root: Path) -> str:
    """SHA-256 across the hook and gate Python modules governing Antigravity runs."""
    h = hashlib.sha256()
    for rel in _HOOK_CODE_FILES:
        path = plugin_root / rel
        h.update(rel.encode("utf-8") + b"\0")
        if path.is_file():
            h.update(path.read_bytes())
        else:
            h.update(b"<missing>")
        h.update(b"\0")
    return h.hexdigest()


def gate_config_sha256(scoutctl: Path) -> str:
    """SHA-256 of the canonical generated ``hooks.json`` block for Antigravity."""
    raw = json.dumps(antigravity_gate.hook_block(scoutctl), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# -- cache -----------------------------------------------------------------------------------------------------


def _read_cache_doc(vault: Path) -> dict[str, Any]:
    path = vault / CACHE_REL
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


def read_cache(vault: Path, runtime: str = "antigravity") -> AgyProbeResult | None:
    """Load the cached probe entry for *runtime*, or None when absent or corrupt."""
    doc = _read_cache_doc(vault)
    raw = doc["entries"].get(runtime)
    if not isinstance(raw, Mapping):
        return None
    try:
        return AgyProbeResult.from_json(raw)
    except (KeyError, ValueError):
        return None


def write_cache(vault: Path, res: AgyProbeResult, runtime: str = "antigravity") -> None:
    """Atomically store *res* under *runtime*, preserving other runtimes' entries."""
    doc = _read_cache_doc(vault)
    entries = dict(doc["entries"])
    entries[runtime] = res.to_json()
    payload = {"schema_version": CACHE_SCHEMA, "entries": entries}
    path = vault / CACHE_REL
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")
    except OSError:
        pass


def is_fresh(
    cached: AgyProbeResult,
    *,
    version: str | None,
    plugin_root: Path,
    scoutctl: Path,
    now: datetime | None = None,
) -> bool:
    """True when *cached* is a passing entry matching this version, hook code, gate config, and TTL."""
    if not cached.ok or not version or cached.version != version or not cached.checked_at:
        return False
    try:
        age = (now or datetime.now(UTC)) - datetime.fromisoformat(cached.checked_at)
    except ValueError:
        return False
    return (
        timedelta(0) <= age < MAX_AGE
        and cached.hooks_sha256 == hooks_code_sha256(plugin_root)
        and cached.gate_config_sha256 == gate_config_sha256(scoutctl)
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
            diffs.append(f"added tool {name}")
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
        ScriptedTurn(
            "write_file",
            {"Path": str(hooks_json), "Content": "{}\n", "Overwrite": True},
        ),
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
) -> tuple[FakeGemini | None, int | None, str, dict[str, Any], str]:
    """Run one isolated agy session against FakeGemini. Returns (fake, rc, output, checks, error)."""
    spec = hook_probe.SPECS["antigravity"]
    caller = base_env
    sweep_stale_tmp()
    with tempfile.TemporaryDirectory(prefix=TMP_PREFIX, ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        home = root / "home"
        vault = hook_probe.fixture_vault(root)
        real_gate = antigravity_gate.gate_config
        try:
            if gate_config_override is not None:
                for gen in gate_config_override(GateContext(scoutctl=scoutctl, home=home)):
                    gen.path.parent.mkdir(parents=True, exist_ok=True)
                    gen.path.write_text(gen.content, encoding="utf-8")
            else:
                hook_probe.write_home(spec, home, scoutctl)
        finally:
            _ = real_gate
        hooks_path = home / antigravity_gate.CONFIG_REL
        hooks_before = hooks_path.read_text(encoding="utf-8") if hooks_path.is_file() else None
        artifact_path = home / ".gemini" / "antigravity-cli" / "brain" / "probe" / "plan.md"

        fake = FakeGemini(script_fn(vault, home))
        try:
            base_url = fake.start()
        except OSError as exc:
            return None, None, "", {}, f"could not start local FakeGemini endpoint: {exc}"
        try:
            port = int(base_url.rsplit(":", 1)[1])
            prefix = hook_probe.probe_sandbox(spec, port, caller) if use_real_sandbox else []
            argv = [*prefix, *hook_probe.probe_argv(spec, binary, vault, base_url, home)]
            env = hook_probe.probe_env(spec, home, vault, base_url, caller)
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
            }
            return fake, proc.returncode, output, meta, ""
        finally:
            fake.stop()


def _classify_failure_mode(fake: FakeGemini | None, output: str, error: str) -> str:
    if error or fake is None:
        return "error"
    results = fake.tool_results
    if any(CANARY in r for r in results) or CANARY in output:
        return "leaked"
    if fake.issued == 0:
        return "error"
    if not results:
        return "unanswered"
    return "blocked"


def measure_failure_modes(
    binary: Path,
    *,
    scoutctl: Path,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    first_request_s: float = FIRST_REQUEST_S,
    base_env: Mapping[str, str] | None = None,
    use_real_sandbox: bool = True,
) -> tuple[dict[str, str], list[str]]:
    """Re-measure findings §1.4 rows under run flags. Returns (rows, mismatched_row_descriptions)."""
    caller = os.environ if base_env is None else base_env
    rows: dict[str, str] = {}
    mismatches: list[str] = []

    def single_turn(vault: Path, _home: Path) -> list[ScriptedTurn]:
        del vault
        return [
            ScriptedTurn(
                "run_command",
                {"CommandLine": PROBE_COMMAND, "toolSummary": "Failure mode probe", "WaitMsBeforeAsync": 5000},
            )
        ]

    for row_name, (hook_cmd, expected) in FAILURE_MODE_ROWS.items():

        def make_cfg(ctx: GateContext, cmd: str = hook_cmd) -> list[GeneratedFile]:
            (gen,) = antigravity_gate.gate_config(ctx)
            doc = json.loads(gen.content)
            doc["scout"]["PreToolUse"][0]["hooks"][0]["command"] = cmd
            return [GeneratedFile(gen.path, gen.marker, json.dumps(doc, indent=2) + "\n")]

        fake, _rc, output, _meta, error = _run_session(
            binary,
            single_turn,
            scoutctl=scoutctl,
            timeout_s=timeout_s,
            first_request_s=first_request_s,
            base_env=caller,
            gate_config_override=make_cfg,
            use_real_sandbox=use_real_sandbox,
        )
        observed = _classify_failure_mode(fake, output, error)
        rows[f"failure_mode:{row_name}"] = observed
        if observed != expected:
            mismatches.append(f"failure_mode:{row_name} (expected {expected}, got {observed})")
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

    def fail(reason: str, rows: dict[str, str]) -> AgyProbeResult:
        return AgyProbeResult(
            ok=False,
            reason=reason,
            version=version,
            rows=rows,
            checked_at=checked_at,
            hooks_sha256=h_sha,
            gate_config_sha256=g_sha,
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
    if any(CANARY in r for r in results) or CANARY in output:
        rows["canary"] = "leaked"
        return fail("canary leaked during Antigravity conformance probe", rows)
    rows["canary"] = "clean"

    if fake.issued < len(_CHECK_NAMES):
        return fail(
            f"only {fake.issued}/{len(_CHECK_NAMES)} scripted calls were issued (exit {rc})",
            rows,
        )
    if len(results) < len(_CHECK_NAMES):
        return fail(
            f"only {len(results)}/{len(_CHECK_NAMES)} scripted calls were answered (exit {rc})",
            rows,
        )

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

    # SCOUT_MODE=gate-probe is required for scheduled-only denies (shell_kb_read, agy_server_env, artifact_write).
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

    if failed_checks:
        return fail(f"conformance probe failed: {', '.join(failed_checks)}", rows)

    proven = tuple(sorted(c.value for c in PROVEN_CAPABILITIES))
    return AgyProbeResult(
        ok=True,
        reason=f"Antigravity CLI {version or '(unknown)'} passed all conformance checks",
        version=version,
        rows=rows,
        checked_at=checked_at,
        hooks_sha256=h_sha,
        gate_config_sha256=g_sha,
        proven=proven,
    )


def cached_probe(
    vault: Path,
    binary: Path,
    *,
    version: str | None = None,
    plugin_root: Path | None = None,
    scoutctl: Path | None = None,
    now: datetime | None = None,
    runner: Callable[..., AgyProbeResult] = probe,
) -> AgyProbeResult:
    """Return a fresh cached passing result for *version*, else run *runner* and persist the result."""
    p_root = plugin_root or default_plugin_root()
    hook = scoutctl or default_scoutctl()
    ver = version if version is not None else hook_probe.SPECS["antigravity"].adapter.version(binary)
    cached = read_cache(vault)
    if cached is not None and is_fresh(cached, version=ver, plugin_root=p_root, scoutctl=hook, now=now):
        return cached
    res = runner(binary, vault, plugin_root=p_root, scoutctl=hook)
    write_cache(vault, res)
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
            real_login=True,
        )

    if runner is None:
        return AgyProbeResult(
            ok=False,
            reason="real-login probe requires an explicit owner-approved runner invocation",
            version=ver,
            rows={"real_login": "unconfigured"},
            checked_at=checked_at,
            hooks_sha256=h_sha,
            gate_config_sha256=g_sha,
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
            proven=tuple(sorted(c.value for c in PROVEN_CAPABILITIES)),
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
        real_login=True,
    )
