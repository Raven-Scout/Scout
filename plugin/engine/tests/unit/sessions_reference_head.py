"""The CLI-only head readers, frozen as the exactness reference for #368.

A verbatim copy of ``_custom_title`` and ``_recorded_cwd`` (with ``_encode_dirname``) from
``scout.sessions.index`` as of f442f306, before the transcript cache took them over. Do not
edit it to make a test pass: a difference from it is a regression. Tests only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_CUSTOM_TITLE_HEAD_LINES = 5
_CWD_HEAD_LINES = 200


def _encode_dirname(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def reference_custom_title(path: Path) -> str | None:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i >= _CUSTOM_TITLE_HEAD_LINES:
                    break
                if '"custom-title"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                title = obj.get("customTitle") if isinstance(obj, dict) else None
                if isinstance(title, str) and title:
                    return title
    except OSError:
        return None
    return None


def reference_recorded_cwd(path: Path) -> str | None:
    first: str | None = None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i >= _CWD_HEAD_LINES:
                    break
                if '"cwd"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                cwd = obj.get("cwd") if isinstance(obj, dict) else None
                if not isinstance(cwd, str) or not cwd:
                    continue
                if _encode_dirname(cwd) == path.parent.name:
                    return cwd
                first = first or cwd
    except OSError:
        return None
    return first
