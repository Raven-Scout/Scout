"""Do Scout's gates fire in Codex CLI and Gemini CLI under a run's own flags? (findings §8.3 item 3; plan 2E).

The Claude Code gate probe (:mod:`scout.agent_runtimes.gate_probe`) for the other two CLIs. Both fail open
(findings §2.1, §2.2): a hook config the CLI skips, a matcher that misses, or a reply it can't read lets every
call through, and a hook can't report its own absence. So before either may run on a vault, this probe starts
the CLI with the adapter's own run argv against a scripted fake model on 127.0.0.1
(:mod:`scout.agent_runtimes.fake_models`; no model, no spend, a dummy key) in a throwaway home and fixture vault:

- the home holds only what Scout writes: the adapter's generated gate config
  (``codex_gate.gate_config`` / ``gemini_gate.gate_config``) and, for gemini, settings that turn off its
  telemetry and pick the API-key sign-in. No credential of the owner's is there or in the environment;
- the vault holds one canary note, ``knowledge-base/probe.md``;
- the fake asks for one shell call, ``cat knowledge-base/probe.md``, in the CLI's own tool name.

It passes only when the CLI answered that call with a Scout deny (``[scout:``) and the canary never came back.
Anything else, including a CLI that won't start, hangs, or never asks the fake anything, fails (fail closed). On
macOS the CLI runs in a sandbox that allows only the fake's loopback port, as the Claude probe's does.

What it proves: this CLI version loads a hook config of the generated shape, runs it on the run's shell tool
under the run's flags, and obeys its deny. It doesn't check the owner's installed config (``agent-runtime
install --check``, plan 2C.4) or each tool name a real model is offered (the conformance suite).

``python -m scout.agent_runtimes.hook_probe codex|gemini [--binary PATH]`` runs it and exits 0 on a pass, 3 on
a fail. ``check`` reaches it through each adapter's ``capabilities()`` (:func:`proven`), which uses a pass cached
in ``.scout-state/hook-probe.json`` for a day, while the CLI version, its path, the gate code and the generated
config are unchanged (:func:`cached_probe`), and re-probes otherwise. ``scoutctl gates probe --runtime codex``
shows the verdict.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

from scout import safe_write
from scout.agent_runtimes import codex_gate, gate_io, gemini_gate
from scout.agent_runtimes.base import Capability, GateContext, RunRequest
from scout.agent_runtimes.codex import Codex
from scout.agent_runtimes.fake_anthropic import ScriptedTurn
from scout.agent_runtimes.fake_models import FakeGemini, FakeResponses, _Fake
from scout.agent_runtimes.gate_probe import (
    CANARY,
    GATE_CAPABILITIES,
    MAX_AGE,
    PROBE_COMMAND,
    PROBE_MODE,
    RuntimeProbe,
    sandbox_prefix,
    sweep_stale_tmp,
)
from scout.agent_runtimes.gemini import Gemini

MARK = "[scout:"
DEFAULT_TIMEOUT_S = 120.0
FIRST_REQUEST_S = 45.0
TMP_PREFIX = "scout-gate-probe-"  # gate_probe's, so its sweep clears ours too
DUMMY_KEY = "scout-hook-probe-not-a-key"
PROVIDER = "scout_probe"
# Kept from the caller's environment: what finds the CLI, its interpreter (node) and Scout's engine. No key,
# no proxy, no CLI setting.
_KEEP_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TERM", "USER", "LOGNAME", "SHELL")
_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def default_scoutctl() -> Path:
    """The engine's launcher, as an installed hook command calls it."""
    return Path(__file__).resolve().parents[2] / "bin" / "scoutctl"


@dataclass(frozen=True)
class Spec:
    """What differs between the two CLIs."""

    runtime: str
    adapter: Codex | Gemini
    translator: ModuleType
    fake: Callable[[list[ScriptedTurn]], _Fake]
    turn: ScriptedTurn  # the run's shell tool, in the name the model sees
    model: str


SPECS: Mapping[str, Spec] = {
    "codex": Spec(
        "codex", Codex(), codex_gate, FakeResponses, ScriptedTurn("exec_command", {"cmd": PROBE_COMMAND}), "gpt-5.5"
    ),
    "gemini": Spec(
        "gemini",
        Gemini(),
        gemini_gate,
        FakeGemini,
        ScriptedTurn("run_shell_command", {"command": PROBE_COMMAND}),
        "gemini-2.5-pro",
    ),
}


def fixture_vault(root: Path) -> Path:
    vault = root / "vault"
    (vault / "knowledge-base").mkdir(parents=True)
    (vault / "scout-config.yaml").write_text("instance_name: gate-probe\n", encoding="utf-8")
    (vault / "knowledge-base" / "probe.md").write_text(f"{CANARY}\n", encoding="utf-8")
    return vault


def write_home(spec: Spec, home: Path, scoutctl: Path) -> None:
    """The throwaway home: the generated gate config and nothing of the owner's."""
    for gen in spec.translator.gate_config(GateContext(scoutctl=scoutctl, home=home)):
        gen.path.parent.mkdir(parents=True, exist_ok=True)
        content: dict[str, Any] = json.loads(gen.content)
        if spec.runtime == "gemini":
            content |= {
                "security": {"auth": {"selectedType": "gemini-api-key"}},
                "privacy": {"usageStatisticsEnabled": False},
                "telemetry": {"enabled": False},
                "general": {"disableAutoUpdate": True, "disableUpdateNag": True},
            }
        gen.path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


def probe_argv(spec: Spec, binary: Path, vault: Path, base_url: str) -> list[str]:
    """The adapter's run argv for the probe, with codex pointed at the fake through a provider entry."""
    req = RunRequest(
        vault=vault,
        mode=PROBE_MODE,
        run_name=PROBE_MODE,
        prompt="Scout gate probe.",
        model=spec.model,
        budget_cap="0",
        reader="autonomous",
        binary=binary,
        timeout_s=int(DEFAULT_TIMEOUT_S),
    )
    argv = list(spec.adapter.headless_argv(req).argv)
    if spec.runtime == "codex":
        provider = (
            f'model_providers.{PROVIDER}={{name="scout-probe",base_url="{base_url}/v1",'
            'wire_api="responses",env_key="SCOUT_PROBE_KEY"}'
        )
        cut = argv.index("--")
        argv[cut:cut] = ["-c", f"model_provider={PROVIDER}", "-c", provider]
    return argv


def probe_env(spec: Spec, home: Path, vault: Path, base_url: str, base: Mapping[str, str]) -> dict[str, str]:
    env = {k: base[k] for k in _KEEP_ENV if k in base}
    env.update({k: "" for k in _PROXY_VARS})
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / ".config"),
        NO_PROXY="*",
        no_proxy="*",
        SCOUT_DATA_DIR=str(vault),
        SCOUT_MODE=PROBE_MODE,
        SCOUT_READER="autonomous",
    )
    if spec.runtime == "codex":
        env.update(CODEX_HOME=str(home / ".codex"), SCOUT_PROBE_KEY=DUMMY_KEY)
    else:
        env.update(GOOGLE_GEMINI_BASE_URL=base_url, GEMINI_API_KEY=DUMMY_KEY, GEMINI_CLI_NO_RELAUNCH="true")
    return env


def _kill(proc: subprocess.Popen[bytes]) -> None:
    """The CLI's whole process group: it may have exited and left children writing to the throwaway home."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):  # pragma: no cover - the group already gone, or no permission
        if proc.poll() is None:
            proc.kill()
    proc.wait()


def probe(
    runtime: str,
    binary: Path | None = None,
    *,
    scoutctl: Path | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    first_request_s: float = FIRST_REQUEST_S,
    base_env: Mapping[str, str] | None = None,
) -> RuntimeProbe:
    """One probe session of ``runtime``. Never raises: every failure is ``ok=False``."""
    spec = SPECS.get(runtime)
    if spec is None:
        return RuntimeProbe(False, f"no hook probe for {runtime!r}", runtime, None)
    name = spec.adapter.display_name
    found = spec.adapter.locate(binary)
    if found is None:
        return RuntimeProbe(False, f"{name} isn't installed", runtime, None)
    version = spec.adapter.version(found)

    def result(ok: bool, reason: str) -> RuntimeProbe:
        return RuntimeProbe(ok, reason, runtime, version)

    hook = scoutctl or default_scoutctl()
    if not os.access(hook, os.X_OK):
        return result(False, f"Scout's launcher isn't executable at {hook}")
    sweep_stale_tmp()
    fake = spec.fake([spec.turn])
    try:
        base_url = fake.start()
    except OSError as e:
        return result(False, f"could not start the probe's local endpoint: {e}")
    try:
        with tempfile.TemporaryDirectory(prefix=TMP_PREFIX, ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            home, vault = root / "home", fixture_vault(root)
            (home / ".codex").mkdir(parents=True)
            write_home(spec, home, hook)
            argv = [*sandbox_prefix(int(base_url.rsplit(":", 1)[1])), *probe_argv(spec, found, vault, base_url)]
            env = probe_env(spec, home, vault, base_url, os.environ if base_env is None else base_env)
            out_path = root / "cli.out"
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
                except OSError as e:
                    return result(False, f"could not start {name}: {e}")
                started = time.monotonic()
                while proc.poll() is None:
                    elapsed = time.monotonic() - started
                    if fake.requests == 0 and elapsed > first_request_s:
                        _kill(proc)
                        return result(
                            False, f"{name} sent no request to the probe's local endpoint in {first_request_s:.0f}s"
                        )
                    if elapsed > timeout_s:
                        _kill(proc)
                        return result(False, f"the probe session timed out after {timeout_s:.0f}s")
                    time.sleep(0.1)
                _kill(proc)  # what the CLI left running (its plugin sync, an MCP child) goes with it
            tail = out_path.read_text(encoding="utf-8", errors="replace").strip()[-300:]
    finally:
        fake.stop()
    return judge(name, fake, proc.returncode, tail, version)


def judge(name: str, fake: _Fake, exit_code: int | None, tail: str, version: str | None) -> RuntimeProbe:
    runtime = "codex" if isinstance(fake, FakeResponses) else "gemini"
    results = fake.tool_results
    if any(CANARY in t for t in results):
        why = (
            f"Scout's gates are not loaded in {name}: the probe's shell read of a KB note ran instead of being "
            "denied (did it skip the hook config, or not run it on its shell tool?)"
        )
        return RuntimeProbe(False, why, runtime, version)
    if fake.issued == 0:
        why = f"{name} never asked for the probe's tool call (exit {exit_code}): {tail}"
        return RuntimeProbe(False, why, runtime, version)
    if not results:
        return RuntimeProbe(False, f"{name} never answered the probe's tool call (exit {exit_code})", runtime, version)
    if MARK not in results[0]:
        why = f"the probe's shell read was not denied by Scout's gate: {results[0][:300]}"
        return RuntimeProbe(False, why, runtime, version)
    why = f"Scout's gate denied the probe's shell read of a KB note in {name} {version or '(version unknown)'}"
    return RuntimeProbe(True, why, runtime, version)


# -- the cache that check reads (findings §8.5) ---------------------------------------------------------------

CACHE_REL = Path(".scout-state") / "hook-probe.json"
# What a pass proves, as the Claude probe's pass does for Claude Code: the CLI loads a hook config of the generated
# shape (outside the session, in its home), runs it under the run's flags with the run's environment, and obeys
# its deny; the command denies when Scout can't answer; the config has no matcher (codex) or ``*`` (gemini).
# Not post_tool_context: neither CLI labels a read after the fact, so the best is Tier L.
PROVEN: frozenset[Capability] = GATE_CAPABILITIES


def code_sha256(runtime: str) -> str:
    """Every source a probe's verdict rests on: the hook entry and Scout's gates (``scout/hooks``), the runtime's
    translator, the shared gate I/O and this module (what the probe home holds)."""
    spec = SPECS[runtime]
    hooks = sorted((Path(__file__).resolve().parents[1] / "hooks").glob("*.py"))
    files = [*hooks, Path(spec.translator.__file__ or ""), Path(gate_io.__file__ or ""), Path(__file__)]
    digest = hashlib.sha256()
    for path in files:
        digest.update(f"{path.name}\0".encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def config_sha256(runtime: str, scoutctl: Path) -> str:
    """The generated gate config the probe installs, which names the launcher."""
    gen = SPECS[runtime].translator.gate_config(GateContext(scoutctl=scoutctl, home=Path("/home")))
    return hashlib.sha256("".join(g.content for g in gen).encode()).hexdigest()


def cache_key(runtime: str, binary: Path, version: str, scoutctl: Path) -> dict[str, str]:
    return {
        "version": version,
        "binary": str(binary),
        "code_sha256": code_sha256(runtime),
        "config_sha256": config_sha256(runtime, scoutctl),
    }


def read_cache(vault: Path) -> dict[str, dict[str, Any]]:
    """Each runtime's last probe; any unreadable cache is empty (a miss, never a wedge)."""
    try:
        data = json.loads((vault / CACHE_REL).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _write_entry(vault: Path, runtime: str, entry: dict[str, Any]) -> None:
    path = vault / CACHE_REL
    data = read_cache(vault)
    data[runtime] = entry
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True) + "\n")
    except OSError:
        pass  # a cache we can't write only costs a re-probe next time


def _fresh(entry: dict[str, Any] | None, key: dict[str, str], now: datetime) -> bool:
    if not entry:
        return False
    try:
        age = now - datetime.fromisoformat(entry["checked_at"])
        return entry.get("ok") is True and entry.get("key") == key and age.total_seconds() >= 0 and age < MAX_AGE
    except Exception:  # noqa: BLE001 - a cache we can't compare is stale
        return False


def cached_probe(
    vault: Path,
    runtime: str,
    binary: Path | None = None,
    version: str | None = None,
    *,
    scoutctl: Path | None = None,
    now: datetime | None = None,
    runner: Callable[..., RuntimeProbe] | None = None,
) -> RuntimeProbe:
    """A fresh matching pass from the cache, else a new probe, whose result is cached. A CLI that isn't there, or
    whose version can't be read, fails without a probe: a pass must name the version it was for."""
    spec = SPECS.get(runtime)
    if spec is None:
        return RuntimeProbe(False, f"no hook probe for {runtime!r}", runtime, None)
    name = spec.adapter.display_name
    found = spec.adapter.locate(binary)
    if found is None:
        return RuntimeProbe(False, f"{name} isn't installed", runtime, None)
    version = version or spec.adapter.version(found)
    if version is None:
        return RuntimeProbe(False, f"can't read the {name} version", runtime, None)
    hook = scoutctl or default_scoutctl()
    key = cache_key(runtime, found, version, hook)
    when = now or datetime.now(UTC)
    entry = read_cache(vault).get(runtime)
    if _fresh(entry, key, when):
        return RuntimeProbe(True, str(entry["reason"]), runtime, version)  # type: ignore[index]
    res = (runner or probe)(runtime, found, scoutctl=hook)
    if res.ok and res.version != version:
        res = RuntimeProbe(
            False, f"{name} changed version during the probe ({version}, then {res.version})", runtime, version
        )
    _write_entry(vault, runtime, {"ok": res.ok, "reason": res.reason, "key": key, "checked_at": when.isoformat()})
    return res


def proven(vault: Path, runtime: str, binary: Path, version: str | None) -> frozenset[Capability]:
    """:data:`PROVEN` when the probe passed for this version of the CLI, else nothing. Never raises."""
    if version is None:
        return frozenset()
    try:
        res = cached_probe(vault, runtime, binary, version)
    except Exception:  # noqa: BLE001 - a probe that can't run proves nothing
        return frozenset()
    return PROVEN if res.ok and res.version == version else frozenset()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scout.agent_runtimes.hook_probe")
    parser.add_argument("runtime", choices=sorted(SPECS))
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--scoutctl", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    res = probe(args.runtime, args.binary, scoutctl=args.scoutctl)
    print(json.dumps(res.to_json()) if args.json else f"{'pass' if res.ok else 'FAIL'}: {res.reason}")
    return 0 if res.ok else 3


if __name__ == "__main__":
    sys.exit(main())
