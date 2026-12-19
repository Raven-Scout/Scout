"""Generator for ``scout/agent_runtimes/verified.json`` (plan 2E.3, spec §11.2).

Never hand-edit ``verified.json``: regenerate it from probe result JSON files with::

    python -m scout.scripts.verified_runtimes --write [--probe-file PATH ...]

And drift-check it with::

    python -m scout.scripts.verified_runtimes --check
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

VERIFIED_PATH = Path(__file__).resolve().parents[1] / "agent_runtimes" / "verified.json"
SCHEMA_VERSION = 1
GENERATED_BY = "python -m scout.scripts.verified_runtimes"


def _normalize_entry(raw: Mapping[str, Any]) -> dict[str, Any]:
    runtime = str(raw.get("runtime") or "antigravity")
    return {
        "runtime": runtime,
        "version": raw.get("version"),
        "ok": bool(raw.get("ok")),
        "proven": sorted(str(c) for c in raw.get("proven") or ()),
        "rows": {str(k): str(v) for k, v in sorted((raw.get("rows") or {}).items())},
        "hooks_sha256": str(raw.get("hooks_sha256") or ""),
        "gate_config_sha256": str(raw.get("gate_config_sha256") or ""),
        "checked_at": str(raw.get("checked_at") or ""),
        "real_login": bool(raw.get("real_login", False)),
    }


def build_verified_doc(records: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """Build the canonical ``verified.json`` structure from zero or more probe result dicts."""
    runtimes: dict[str, dict[str, Any]] = {
        "antigravity": {"entries": [], "real_login": {"status": "pending", "note": "Requires owner OK per run."}},
        "claude-code": {"entries": []},
    }
    for raw in records:
        entry = _normalize_entry(raw)
        rt = entry.pop("runtime")
        bucket = runtimes.setdefault(rt, {"entries": []})
        if entry["real_login"] and rt == "antigravity":
            bucket["real_login"] = {
                "status": "pass" if entry["ok"] else str(entry["rows"].get("real_login") or "fail"),
                "version": entry["version"],
                "checked_at": entry["checked_at"],
                "hooks_sha256": entry["hooks_sha256"],
            }
        else:
            bucket["entries"].append(entry)
    for bucket in runtimes.values():
        bucket["entries"].sort(key=lambda e: (str(e.get("version") or ""), str(e.get("checked_at") or "")))
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_by": GENERATED_BY,
        "runtimes": dict(sorted(runtimes.items())),
    }


def render_verified_json(records: Sequence[Mapping[str, Any]] = ()) -> str:
    """Deterministic canonical JSON text for ``verified.json``."""
    return json.dumps(build_verified_doc(records), indent=2, sort_keys=True) + "\n"


def load_verified(path: Path = VERIFIED_PATH) -> dict[str, Any]:
    """Load the committed ``verified.json`` document."""
    return dict(json.loads(path.read_text(encoding="utf-8")))


def _records_from_doc(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Extract normalized probe records from an existing ``verified.json`` document."""
    records: list[dict[str, Any]] = []
    for rt_name, bucket in (doc.get("runtimes") or {}).items():
        for entry in bucket.get("entries") or ():
            records.append({**entry, "runtime": rt_name})
        rl = bucket.get("real_login")
        if isinstance(rl, dict) and rl.get("status") not in (None, "pending"):
            records.append(
                {
                    "runtime": rt_name,
                    "real_login": True,
                    "ok": rl.get("status") == "pass",
                    "version": rl.get("version"),
                    "checked_at": rl.get("checked_at") or "",
                    "hooks_sha256": rl.get("hooks_sha256") or "",
                    "rows": {"real_login": rl.get("status")},
                }
            )
    return records


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=GENERATED_BY)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="Write verified.json (preserving existing entries).")
    mode.add_argument("--check", action="store_true", help="Exit 1 if verified.json differs from generated output.")
    parser.add_argument(
        "--probe-file", action="append", default=[], type=Path, help="Probe result JSON file to include."
    )
    parser.add_argument(
        "--replace", action="store_true", help="With --write, replace existing entries instead of merging."
    )
    parser.add_argument(
        "--out", type=Path, default=VERIFIED_PATH, help="Target path (default: agent_runtimes/verified.json)."
    )
    args = parser.parse_args(argv)

    records: list[dict[str, Any]] = []
    for pf in args.probe_file:
        loaded = json.loads(pf.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            records.append(loaded)
        else:
            raise ValueError(f"{pf}: expected a JSON object")

    if args.check:
        if not args.out.is_file():
            print(f"drift: {args.out} is missing; regenerate with `{GENERATED_BY} --write`", file=sys.stderr)
            return 1
        current = args.out.read_text(encoding="utf-8")
        rendered = render_verified_json(records if args.probe_file else _records_from_doc(json.loads(current)))
        if current != rendered:
            print(f"drift: {args.out} is out of date; regenerate with `{GENERATED_BY} --write`", file=sys.stderr)
            return 1
        return 0
    if args.write:
        merged = records
        if not args.replace and args.out.is_file():
            existing = _records_from_doc(json.loads(args.out.read_text(encoding="utf-8")))
            seen = {json.dumps(_normalize_entry(r), sort_keys=True) for r in existing}
            merged = list(existing)
            for rec in records:
                key = json.dumps(_normalize_entry(rec), sort_keys=True)
                if key not in seen:
                    merged.append(rec)
                    seen.add(key)
        rendered = render_verified_json(merged)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8")
        return 0
    sys.stdout.write(render_verified_json(records))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
