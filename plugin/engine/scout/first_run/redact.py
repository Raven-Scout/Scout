"""Mask secrets, emails and home paths in mined text before it is shown, written or sent to a model.

Everything ``scoutctl try`` reads from the user's machine is raw. Pass it through :func:`redact` and
:func:`clip` before any output. Builds on :func:`scout.redact.redact_secrets` (Telegram, Slack, Bearer).
"""

from __future__ import annotations

import re
from pathlib import Path

from scout.redact import redact_secrets

_MASK = "<redacted>"

_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
_PROVIDER_KEYS = re.compile(
    r"sk-ant-[A-Za-z0-9_-]{10,}"
    r"|sk-[A-Za-z0-9_-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{16,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|\b[spr]k_(?:live|test)_[A-Za-z0-9]{10,}"
    r"|\bnpm_[A-Za-z0-9]{20,}"
)
# password=..., "api_key": "...", token: ... (value quoted or bare).
_KEY_VALUE = re.compile(
    r"""(?ix)
    ((?:pass(?:word|wd)?|secret|token|api[_-]?key|access[_-]?key|auth|credential)s?["']?\s*[:=]\s*)
    (?:"[^"\n]*"|'[^'\n]*'|[^\s"',;&]+)
    """
)
_URL_USERINFO = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@", re.IGNORECASE)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_OS_HOME = re.compile(r"(/Users|/home)/(?!<user>)[^/\s]+")
_OPAQUE = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{32,}(?![A-Za-z0-9+/=_-])")


def _looks_opaque(token: str) -> bool:
    """True when ``token`` mixes at least two of digits, upper and lower case (and is long enough)."""
    classes = sum(
        (
            any(c.isdigit() for c in token),
            any(c.isupper() for c in token),
            any(c.islower() for c in token),
        )
    )
    return len(token) >= 32 and " " not in token and classes >= 2


def redact(text: str, *, home: Path) -> str:
    """``text`` with secrets, emails and the user's home path masked."""
    text = redact_secrets(text)
    text = _PEM.sub(_MASK, text)
    text = _JWT.sub(_MASK, text)
    text = _PROVIDER_KEYS.sub(_MASK, text)
    text = _URL_USERINFO.sub(rf"\1{_MASK}@", text)
    text = _KEY_VALUE.sub(rf"\1{_MASK}", text)
    text = _EMAIL.sub("[email]", text)
    home_str = str(home).rstrip("/")
    if home_str:
        text = re.sub(re.escape(home_str) + r"(?=/|\s|$|[\"'),:;])", "~", text)
    text = _OS_HOME.sub(lambda m: f"{m.group(1)}/<user>", text)
    return _OPAQUE.sub(lambda m: _MASK if _looks_opaque(m.group(0)) else m.group(0), text)


def clip(text: str, limit: int = 200) -> str:
    """Collapse whitespace and cut to ``limit`` characters on a word boundary, appending ``…``."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    boundary = cut.rfind(" ")
    if boundary > 0:
        cut = cut[:boundary]
    return cut.rstrip() + "…"
