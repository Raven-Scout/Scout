"""Mask secrets, emails and home paths in mined text before it is shown, written or sent to a model.

Everything ``scoutctl try`` reads from the user's machine is raw. Pass it through :func:`redact` and
:func:`clip` before any output. Builds on :func:`scout.redact.redact_secrets` (Telegram, Slack, Bearer).
"""

from __future__ import annotations

import re
from pathlib import Path

from scout.redact import redact_secrets
from scout.sessions.cli_home import encode_dirname

_MASK = "[redacted]"

_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
_PROVIDER_KEYS = re.compile(
    r"sk-ant-[A-Za-z0-9_-]{10,}"
    r"|(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{16,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|\b[spr]k_(?:live|test)_[A-Za-z0-9]{10,}"
    r"|\bnpm_[A-Za-z0-9]{20,}"
)
# Terminal escapes (ESC, OSC, CSI and every other C0/C1 control) and bidi overrides, which could rewrite the user's
# terminal or disguise text in the vault. Tab and newline stay: clip() collapses them where they don't belong.
_CONTROLS = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
# password: correct horse battery staple — a passphrase can hold spaces, so the value runs to the end of the clause.
_PASSWORD_VALUE = re.compile(
    r"""(?ix)
    ((?<![a-z0-9])(?:[a-z0-9]*[_-])?(?:pass(?:word|wd|phrase)?|pwd)s?["']?[ \t]*[:=][ \t]*)
    (?:"[^"\n]*"|'[^'\n]*'|[^\n,;]*[^\s,;])
    """
)
# "api_key": "...", token: ... (value quoted or bare).
_KEY_VALUE = re.compile(
    r"""(?ix)
    ((?:secret[_-]?key|private[_-]?key|secret|token|api[_-]?key|access[_-]?key|auth|credential)s?["']?\s*[:=]\s*)
    (?:"[^"\n]*"|'[^'\n]*'|[^\s"',;&]+)
    """
)
_AUTH_HEADER = re.compile(r"(?i)(\bauthorization:[ \t]*(?:basic|digest|token|bearer)[ \t]+)\S+")
_CLI_USER = re.compile(r"((?:^|\s)(?:-u|--user)(?:[ \t]+|=)[^\s:]+:)\S+")  # curl -u alex:pw — the user part stays
_URL_USERINFO = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@", re.IGNORECASE)
_URL_TAIL = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s?#]*)[?#]\S*", re.IGNORECASE)
# An alphabetic top-level domain, so a package pin (react@18.2.0) is not an address.
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_OS_HOME = re.compile(r"(/Users|/home)/(?!<user>)[^/\s]+")
_HOME_END = r"(?=/|\s|$|[\"'),:;])"
_OPAQUE = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{32,}(?![A-Za-z0-9+/=_-])")


def _is_slug(token: str) -> bool:
    """True for separator-joined ordinary words/numbers, e.g. ``action-items/action-items-2026-12-18``."""
    parts = re.split(r"[-_/]", token)
    return len(parts) > 1 and all(p.isdigit() or (p.isalpha() and p.islower()) for p in parts if p)


def _looks_opaque(token: str) -> bool:
    """True when ``token`` mixes at least two of digits, upper and lower case, and is not a plain slug."""
    if _is_slug(token):
        return False
    classes = sum(
        (
            any(c.isdigit() for c in token),
            any(c.isupper() for c in token),
            any(c.islower() for c in token),
        )
    )
    return len(token) >= 32 and " " not in token and classes >= 2


def strip_controls(text: str) -> str:
    """``text`` without terminal control sequences' bytes (C0/C1 controls except tab and newline) or bidi controls."""
    return _CONTROLS.sub("", text)


def mask_encoded_home(text: str, *, home: Path) -> str:
    """Claude Code's encoded project-dir form of the home (``-Users-alex-code-app``) as ``-~`` (``-~-code-app``).

    The encoded form spells the username, as the plain path does.
    """
    encoded = encode_dirname(str(home).rstrip("/"))
    if not encoded.strip("-"):
        return text
    return re.sub(re.escape(encoded) + r"(?=[-/]|\s|$|[\"'),:;])", "-~", text)


def redact(text: str, *, home: Path) -> str:
    """``text`` with control characters stripped and secrets, emails and the user's home path masked."""
    text = strip_controls(text)
    text = redact_secrets(text)
    text = _PEM.sub(_MASK, text)
    text = _JWT.sub(_MASK, text)
    text = _PROVIDER_KEYS.sub(_MASK, text)
    text = _AUTH_HEADER.sub(rf"\1{_MASK}", text)
    text = _CLI_USER.sub(rf"\1{_MASK}", text)
    text = _URL_USERINFO.sub(rf"\1{_MASK}@", text)
    text = _URL_TAIL.sub(r"\1", text)
    text = _PASSWORD_VALUE.sub(rf"\1{_MASK}", text)
    text = _KEY_VALUE.sub(rf"\1{_MASK}", text)
    text = _EMAIL.sub("[email]", text)
    home_str = str(home).rstrip("/")
    if home_str:
        text = re.sub(re.escape(home_str) + _HOME_END, "~", text)
    text = mask_encoded_home(text, home=home)
    text = _OS_HOME.sub(lambda m: f"{m.group(1)}/<user>", text)
    text = _OPAQUE.sub(lambda m: _MASK if _looks_opaque(m.group(0)) else m.group(0), text)
    return text.replace("<redacted>", _MASK)


def clip(text: str, limit: int = 200) -> str:
    """Collapse whitespace and cut to ``limit`` characters on a word boundary, appending ``…``."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    boundary = cut.rfind(" ")
    if boundary > 0:
        cut = cut[:boundary]
    return cut.rstrip() + "…"
