"""The MCP server's engine-version handshake (#946).

``scoutctl mcp serve`` usually runs from an engine of its own (the Mac setup installs one into
``~/.scout-mcp/venv``), so it can drift from the engine the vault was last upgraded with. The vault records
that engine's version as ``plugin.version_at_last_update`` in ``scout-config.yaml`` (bootstrap writes it on
every install and upgrade). At startup the server compares its own ``scout.__version__`` with that stamp, says
in its log whether they match, and writes what it found to a status file outside the vault:
``~/.local/state/scout/mcp-server-<port>.json``, beside the engine pointer. The server writes nothing into the
vault. ``scoutctl bootstrap doctor`` reads every status file whose server is still running and serves the vault
it checks, compares the server's engine with the vault's stamp as it is now (an upgrade after the server started
is the usual way they drift apart), and warns on a mismatch with the command that fixes it. ``scoutctl mcp
status`` lists the same servers, whichever vault they serve (:func:`running_servers`).

Never raises: a status file that can't be written or read is a log line or a doctor note, never a failure.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from scout import paths, safe_write

STATUS_SCHEMA_VERSION = 1
RUNNING_SCHEMA_VERSION = 1  # of `scoutctl mcp status --json`
STATUS_PREFIX = "mcp-server-"
SETUP_SCRIPT_DOC = "docs/mcp-server.md"


@dataclass(frozen=True)
class Handshake:
    """``status`` is ``match``, ``mismatch`` or ``unknown`` (the vault's version can't be read: ``reason``)."""

    status: str
    server_version: str
    vault_version: str | None
    reason: str = ""

    def summary(self) -> str:
        """One line for the server's log."""
        if self.status == "match":
            return f"engine {self.server_version}, the same as the vault's"
        if self.status == "mismatch":
            return f"engine {self.server_version}, but the vault's is {self.vault_version}: {self.fix()}"
        return f"engine {self.server_version}; the vault's engine version is unknown ({self.reason})"

    def fix(self) -> str:
        """The command that brings the two together, or "" when they already match or can't be compared."""
        if self.status != "mismatch" or self.vault_version is None:
            return ""
        if _older(self.server_version, self.vault_version):
            return (
                f"install engine {self.vault_version} in the server's environment and restart it "
                f"(the Mac setup: `SCOUT_REF=v{self.vault_version} sh mac-setup.sh <agent>`, see {SETUP_SCRIPT_DOC})"
            )
        return (
            f"upgrade the vault to engine {self.server_version} (`scoutctl bootstrap upgrade`), "
            f"or install engine {self.vault_version} in the server's environment and restart it"
        )


def _version_key(v: str) -> tuple[tuple[int, ...], int, str] | None:
    """A sortable key: the release numbers, then 1 for a final release or 0 for a pre-release, then its tag.

    A leading ``v`` and build metadata (``+...``) don't count, as in semver. A pre-release does: ``0.18.35-rc.1``
    is older than ``0.18.35``, and not the same engine (the release branch can change after an RC), so a server
    on an RC and a vault on the final release are a mismatch. None when the numbers don't parse."""
    core, _, pre = v.strip().lstrip("v").split("+")[0].partition("-")
    try:
        numbers = tuple(int(p) for p in core.split("."))
    except ValueError:
        return None
    return numbers, 0 if pre else 1, pre


def _same_version(a: str, b: str) -> bool:
    """The same engine: equal strings, or equal keys (:func:`_version_key`; an RC is not its final release)."""
    ka, kb = _version_key(a), _version_key(b)
    return a.strip() == b.strip() or (ka is not None and ka == kb)


def _older(a: str, b: str) -> bool:
    """``a`` is an older release than ``b``. Versions that don't parse compare as not older."""
    ka, kb = _version_key(a), _version_key(b)
    return ka is not None and kb is not None and ka < kb


def vault_engine_version(vault: Path) -> tuple[str | None, str]:
    """The vault's ``plugin.version_at_last_update``, or (None, why it can't be read). Reads nothing else."""
    config = paths.config_path(vault)
    try:
        data = yaml.safe_load(config.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, f"{config} is missing"
    except (OSError, ValueError) as e:  # ValueError: not UTF-8, a path holding a NUL, or a date YAML can't make
        return None, f"{config} can't be read ({type(e).__name__})"
    except yaml.YAMLError:
        return None, f"{config} isn't valid YAML"
    plugin = data.get("plugin") if isinstance(data, dict) else None
    version = plugin.get("version_at_last_update") if isinstance(plugin, dict) else None
    if not isinstance(version, str) or not version.strip():
        return None, f"{config} has no plugin.version_at_last_update"
    return version.strip(), ""


def handshake(vault: Path, server_version: str | None = None) -> Handshake:
    """Compare ``server_version`` (default: this engine's) with the vault's engine version."""
    from scout import __version__

    mine = __version__ if server_version is None else server_version
    found, why = vault_engine_version(vault)
    if found is None:
        return Handshake("unknown", mine, None, why)
    return Handshake("match" if _same_version(found, mine) else "mismatch", mine, found)


def status_path(home: Path, port: int) -> Path:
    from scout.scripts.engine_pointer import state_dir

    return state_dir(home) / f"{STATUS_PREFIX}{port}.json"


def write_status(
    home: Path, *, vault: Path, port: int, result: Handshake, pid: int | None = None, now: _dt.datetime | None = None
) -> tuple[Path | None, str]:
    """Record what a starting server found, as (path, "") or (None, why not). Never raises."""
    import sys

    stamp = (now or _dt.datetime.now(_dt.UTC)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    doc = {
        "schema_version": STATUS_SCHEMA_VERSION,
        "engine_version": result.server_version,
        "python": str(Path(sys.executable).absolute()),
        "vault": str(vault),
        "vault_engine_version": result.vault_version,
        "status": result.status,
        "pid": os.getpid() if pid is None else pid,
        "port": port,
        "started_at": stamp,
    }
    target = status_path(home, port)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(target, json.dumps(doc, indent=2, sort_keys=True) + "\n")
    except OSError as e:
        return None, f"can't write {target} ({type(e).__name__})"
    return target, ""


def remove_status(home: Path, port: int, pid: int | None = None) -> None:
    """Delete the status file of a server that is stopping, if it is still this process's. Never raises.

    A server that stops cleanly leaves no file behind, so its pid can't be reused into a false warning."""
    target = status_path(home, port)
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and doc.get("pid") == (os.getpid() if pid is None else pid):
            target.unlink()
    except (OSError, UnicodeDecodeError, ValueError):
        pass


def _pid_alive(pid: object) -> bool:
    """Whether a process ``pid`` is running. Only a positive int counts (``kill(0)`` signals the caller's own
    process group, and ``True`` is an int).

    Not whether it is still the server: a server that crashed leaves its file, and a later process given the same
    pid makes this True. We accept that risk rather than read process start times: a crash is rare (launchd restarts
    the server, which rewrites the file), a clean stop removes the file (:func:`remove_status`), and the warning
    names the port, so a stale one is easy to tell and goes on the next restart."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # alive, someone else's
        return True
    except (OSError, OverflowError, ValueError):
        return False
    return True


def _same(a: Path, b: Path) -> bool:
    try:
        return paths.resolve_path(a) == paths.resolve_path(b)
    except (OSError, RuntimeError, ValueError):  # ValueError: a path holding a NUL
        return a == b


def _running(home: Path, alive: Callable[[int], bool]) -> tuple[list[dict[str, Any]], list[str]]:
    """(the status files of the servers still running, notes on the files that can't be used), in file-name order.

    A file whose process is gone is a server that stopped without cleaning up: it is left out without a note."""
    from scout.scripts.engine_pointer import state_dir

    docs: list[dict[str, Any]] = []
    notes: list[str] = []
    try:
        files = sorted(state_dir(home).glob(f"{STATUS_PREFIX}*.json"))
    except OSError:
        return [], []
    for f in files:
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except FileNotFoundError:  # the server stopped cleanly since the folder was listed
            continue
        except (OSError, ValueError):
            notes.append(f"MCP server: can't read its status file {f}; restart the server to rewrite it")
            continue
        if not isinstance(doc, dict) or doc.get("schema_version") != STATUS_SCHEMA_VERSION:
            notes.append(f"MCP server: its status file {f} isn't one this engine reads; restart the server")
            continue
        pid = doc.get("pid")
        if not isinstance(pid, int) or not all(isinstance(doc.get(k), str) for k in ("vault", "engine_version")):
            notes.append(f"MCP server: its status file {f} is missing fields; restart the server")
            continue
        if alive(pid):
            docs.append(doc)
    return docs, notes


def doctor_check(*, home: Path, vault: Path, alive: Callable[[int], bool] = _pid_alive) -> tuple[list[str], list[str]]:
    """(warnings, notes) about the MCP servers running on this machine for ``vault``.

    Nothing when no server ever ran here, or none that is still running serves ``vault``. A server whose engine
    isn't the vault's is a warning naming the fix; a status file or vault stamp that can't be read is a note."""
    warnings: list[str] = []
    docs, notes = _running(home, alive)
    for doc in docs:
        engine = doc["engine_version"]
        if not _same(Path(doc["vault"]), vault):
            continue
        port = doc.get("port")
        where = f"the MCP server on port {port}" if isinstance(port, int) else "the MCP server"
        result = handshake(vault, engine)
        if result.status == "mismatch":
            warnings.append(f"{where} runs engine {engine} but the vault's is {result.vault_version}: {result.fix()}")
        elif result.status == "unknown":
            notes.append(f"{where} runs engine {engine}; can't compare it with the vault's ({result.reason})")
    return warnings, notes


def running_servers(home: Path, alive: Callable[[int], bool] = _pid_alive) -> dict[str, Any]:
    """What ``scoutctl mcp status --json`` prints: every running server that wrote a status file, by port.

    Each server's engine is compared with its vault's stamp as it is now, not as it was at startup. Only the fields
    named here are copied out of a status file, so nothing else that ends up in one is ever shown."""
    docs, notes = _running(home, alive)
    servers: list[dict[str, Any]] = []
    for doc in docs:
        port, started = doc.get("port"), doc.get("started_at")
        result = handshake(Path(doc["vault"]), doc["engine_version"])
        servers.append(
            {
                "port": port if isinstance(port, int) else None,
                "pid": doc["pid"],
                "vault": doc["vault"],
                "started_at": started if isinstance(started, str) else None,
                "engine_version": result.server_version,
                "vault_engine_version": result.vault_version,
                "engine_check": result.status,
                "reason": result.reason,
                "fix": result.fix(),
            }
        )
    servers.sort(key=lambda s: (s["port"] is None, s["port"] or 0))
    return {"schema_version": RUNNING_SCHEMA_VERSION, "servers": servers, "notes": notes}


def running_text(report: dict[str, Any]) -> str:
    """:func:`running_servers` for a person."""
    lines: list[str] = []
    for s in report["servers"]:
        where = "unknown port" if s["port"] is None else f"port {s['port']}"
        since = f", since {s['started_at']}" if s["started_at"] else ""
        shake = Handshake(s["engine_check"], s["engine_version"], s["vault_engine_version"], s["reason"])
        lines += [f"{where}: {s['vault']} (pid {s['pid']}{since})", f"  {shake.summary()}"]
    if not lines:
        lines.append("No running MCP server found (one started with --accounts isn't listed).")
    return "\n".join(lines + report["notes"])
