"""What ``scoutctl hosted prepare`` and ``finish`` share: the output folder, and the one line each answers with.

A command leaves a hidden record beside its files (``.context.json``, ``.finish.json``) with a hash of each, so that a
file of the same name from anyone else is never taken for its own.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from scout import safe_write
from scout.errors import ScoutError, error_site
from scout.hosted.assemble import UNQUOTABLE

ANOTHER_FOLDER = "choose another folder with --out."
_WRITTEN_BY = "scoutctl hosted prepare"  # the same in every record, `finish`'s too


class HostedError(ScoutError):
    """Why the run can't go on, in one sentence for the agent or the owner."""


def answer(step: str, act: Callable[[], str], *, following: str | None = None) -> dict[str, Any]:
    """Do ``act``, and answer with its message: always one line's worth, ``{"ok", "step", "next", "message"}``."""
    try:
        with contextlib.redirect_stdout(sys.stderr):
            message = act()
    except HostedError as e:
        return {"ok": False, "step": step, "next": None, "message": one_line(str(e))}
    except Exception as e:  # noqa: BLE001 - the agent gets a sentence; the error's own text could quote a note
        message = (
            f"The {step} step stopped on an unexpected error ({error_site(e)}): run it once more, and if it stops "
            "again, end the run and report this message."
        )
        return {"ok": False, "step": step, "next": None, "message": message}
    return {"ok": True, "step": step, "next": following, "message": one_line(message)}


def one_line(text: str) -> str:
    return " ".join(utf8(text).split())


def utf8(text: str) -> str:
    """``text`` as UTF-8 can hold it: a file name on Linux, or a title with half an emoji, can have parts it can't."""
    return text.encode("utf-8", "replace").decode("utf-8")


def as_json(value: object) -> str:
    """JSON with each key and each list entry on a line of its own: short to read, and still easy to page through."""
    if isinstance(value, dict) and value:
        return "{\n" + ",\n".join(f"{_flat(key)}: {as_json(v)}" for key, v in value.items()) + "\n}"
    if isinstance(value, list) and value:
        return "[\n" + ",\n".join(map(_flat, value)) + "\n]"
    return _flat(value)


def _flat(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def checked_folder(out: Path, vault: Path | None) -> Path:
    """``out``, refused when a command can't quote it or when it is inside the notes, ``vault``."""
    if UNQUOTABLE.search(str(out)):
        raise HostedError("Choose another folder with --out, without quotes, dollar signs or backslashes in its path.")
    if vault and any(folder.exists() and vault.exists() and folder.samefile(vault) for folder in (out, *out.parents)):
        raise HostedError("Choose another folder with --out: this one is inside the notes, which a run never changes.")
    return out


@contextlib.contextmanager
def writing(out: Path, advice: str = ANOTHER_FOLDER) -> Iterator[None]:
    """Refuse a write that fails, with ``advice`` on what to do about it."""
    try:
        yield
        if out.is_dir() and not os.access(out, os.W_OK | os.X_OK):
            raise PermissionError
    except OSError:
        raise HostedError(f"{out} can't be written to (not a folder, read-only, or a full disk): {advice}") from None


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def record(out: Path, step: str) -> dict[str, Any]:
    """What ``step`` left beside its files, or {} when there is no record of these commands."""
    path = out / f".{step}.json"
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError):
        return {}
    ours = isinstance(found, dict) and found.get("written_by") == _WRITTEN_BY and isinstance(found.get("files"), dict)
    return found if ours else {}


def write(out: Path, step: str, files: Mapping[str, str], *, advice: str = ANOTHER_FOLDER, **about: object) -> None:
    """Write the step's files, and their record first: a file without one would pass for someone else's."""
    texts = {name: utf8(text) for name, text in files.items()}
    found = {
        "written_by": _WRITTEN_BY,
        **about,
        "files": {name: digest(text.encode("utf-8")) for name, text in texts.items()},
    }
    with writing(out, advice):
        for name, text in {f".{step}.json": utf8(as_json(found) + "\n"), **texts}.items():
            safe_write.atomic_write_text(out / name, text)
