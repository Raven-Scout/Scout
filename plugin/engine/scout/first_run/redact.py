"""Mask secrets, personal details and home paths in mined text before it is shown, written or sent to a model.

Everything ``scoutctl try`` reads from the user's machine is raw. An item's text goes through :func:`scrub`, which
returns None (drop the item) when a secret sits in the part that would be kept; names, paths and error text go
through :func:`redact`, which masks. Matching is by pattern, so it errs on the side of masking too much.

Input is cut to :data:`RAW_MAX` characters before the patterns run, and every pattern is linear or bounded, so
hostile text can't outlast the scan's deadline.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from scout.redact import redact_secrets
from scout.sessions.cli_home import encode_dirname

RAW_MAX = 2048
_MASK = "[redacted]"
# Stands for a masked secret while the patterns run, so scrub() can tell one from a masked hash or path. A private-use
# character: strip_controls() removes those from the input, so mined text can't forge one.
_SECRET = "\ue000"

# Characters that show as nothing but aren't in a control or format category: joiners, fillers, variation selectors, the
# blank braille cell, and all of U+E0000-U+E0FFF (tag characters and variation selectors, assigned or not).
_BLANK = frozenset(
    [0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0, *range(0x180B, 0x1810), *range(0xFE00, 0xFE10)]
    + [*range(0xE0000, 0xE1000)]
)


class _Unseen(dict[int, int | None]):
    """A ``str.translate`` table, filled in as characters come up, that drops what a reader wouldn't see: control and
    format characters (terminal escapes, bidi overrides, zero-width and tag characters), unassigned code points (a newer
    Unicode may make one a format character), private-use characters, lone surrogates and blanks. Tab and newline stay:
    clip() collapses them where they don't belong."""

    def __missing__(self, code: int) -> int | None:
        category = unicodedata.category(chr(code))
        drop = code in _BLANK or (code not in (9, 10) and category in ("Cc", "Cf", "Cn", "Co", "Cs"))
        self[code] = None if drop else code
        return self[code]


_UNSEEN = _Unseen()
_TERMINAL_CODE = re.compile(r"\x1b\[[0-9;?]{0,40}[@-~]")  # a colour, say: whole, so no "[31m" is left behind

# --- secrets known by their own shape ---------------------------------------------------------------------------------
_PRIVATE_BLOCK = re.compile(
    r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----|\Z)"
    r"|\bPrivate-Lines:.*\Z"
    r"|\bMII[A-Z][A-Za-z0-9+/=]{8,}.*\Z",  # the body of a DER key or certificate, its header line missing
    re.DOTALL,
)
_KNOWN = re.compile(
    r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]*)?"  # JWT
    r"|(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{10,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{10,}"
    r"|\bglpat-[A-Za-z0-9_-]{10,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\bAIza[0-9A-Za-z_-]{30,}"
    r"|\b[spr]k_(?:live|test)_[A-Za-z0-9]{10,}"
    r"|\bnpm_[A-Za-z0-9]{20,}"
    r"|\bhf_[A-Za-z0-9]{20,}"
    r"|\bxox[a-z]-[A-Za-z0-9-]{8,}"
    r"|\bSG\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"  # SendGrid
    r"|\b[MNO][A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{5,8}\.[A-Za-z0-9_-]{25,}"  # Discord
    r"|\b[A-Za-z0-9_]{3}\dQ~[A-Za-z0-9_.~-]{20,}"  # Azure client secret
)

# --- a secret-looking name with a value: everything from the value on is masked ---------------------------------------
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,79}")
_SEGMENT = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+")
_SECRET_WORD = re.compile(r"pass|pwd|pw$|secret|token|key|auth|cookie|cred")
_PASS_WORD = re.compile(r"pass|pwd|pw$|secret|cred")
_ORDINARY = re.compile(  # words that merely contain one of those
    r"author(?!iz).*|key(?:board|word|note|stroke|frame|ed|ring)s?|(?:mon|hoc|tur|don|joc)keys?|tokeni[sz].*"
    r"|pass(?:ed|es|ing|enger.*|ive.*|age.*|ion.*)|(?:by|com|sur|tres|under|over|en)pass.*|secretar.*"
    r"|credit.*|credib.*|accredit.*|incred.*|sacred.*"
)
# The end of the name (a closing quote, bracket or bold marker, perhaps escaped), then an operator, then a value,
# which may start on a later line.
_ASSIGNED = re.compile(r"""[\\"'`\]*?]{0,8}\s{0,40}(?:!={1,2}|:=|=>|->|={1,3}|:(?!:))[\s*]{0,80}(?=\S)""")
_XML_VALUE = re.compile(r"[^<>]{0,200}>\s{0,80}(?=[^\s<])")
_FLAG_VALUE = re.compile(r"[ \t]{1,20}(?=[^\s-])")
_NEXT_WORD = re.compile(r"""\s{1,20}(?:(is|was|are|will be)\s{1,20})?["'`]?(?=\S)""")
_BENIGN_VALUE = re.compile(r"""["']?(?:\d{1,7}|true|false|null|none|nil|undefined)\b(?![\w-])""", re.IGNORECASE)
_BENIGN_WORD = re.compile(
    r"(?:a|an|the|not|never|no|in|on|at|to|for|too|set|being|now|still|also|only|always|wrong|required|incorrect|correct"
    r"|missing|invalid|valid|expired|empty|reset|stored|hashed|sent|shown|visible|logged|optional|broken|gone"
    r"|and|or|but|if|when|then|so|it|we|you|they|there|this|that|what|why|how|who|where|which|only|just|very"
    r"|slow|fine|ok|okay|bad|weak|safe|unsafe|unused|needed|used|done|handled|working|failing|saved|changed|updated"
    r"|removed|added|rotated|leaked|encrypted|plain|blank|null|none|nil|undefined|true|false|yes)",
    re.IGNORECASE,
)
_COMMAND = re.compile(  # a password with no name of its own: mysql -pX, sshpass -p X, redis-cli -a X, a netrc line
    r"\b(?:(?:mysql|mariadb)[\w-]{0,20}|sshpass|(?:docker|podman|helm)\b[^\n]{0,80}?\blogin|7z|unzip|zip)\b"
    r"[^\n]{0,200}?\s-p[ \t]?(?=[^\s-])"
    r"|\bredis-cli\b[^\n]{0,200}?\s-a[ \t]?(?=[^\s-])"
    r"|\blogin\s{1,20}\S{1,80}\s{1,20}password\s{1,20}(?=\S)"
    r"|\b(?:log|sign)(?:ged|ging)?[ -]?in\s{1,20}(?:as|with|using)\s{1,20}[\"'`]?[^\s:]{1,80}:(?=\S)"
    r"|\bidentified\s{1,20}by\s{1,20}(?=\S)"
    r"|\b(?:echo|printf)\s{1,20}(?=[^\n|]{1,200}\|[^\n]{0,200}(?:-stdin\b|\bsudo\s{1,20}-S\b))",
    re.IGNORECASE,
)
_CLI_USER = re.compile(  # curl -u alex:pw, where the user part stays; docker's -u 1000:1000 is no secret
    r"""(?:^|\s)(?:-u|--(?:proxy-)?user)[ \t=]{0,4}["']?(?!\d+:\d+(?:\s|$))[^\s:]{1,80}:(?=\S)"""
)

# --- a secret-looking name in a sentence, a table row or a call: the value may stand further along the line -----------
_ENV_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
_PLAIN_KEY = re.compile(
    r"\b(?:primary|foreign|composite|unique|partition|sort|index|cache|hot)\s{1,5}\Z", re.IGNORECASE
)
_SCOPE = re.compile(r"(?m)^\s*[a-z]{2,12}\(\Z")  # fix(auth): …, a commit's scope
_LINKING = re.compile(  # the word after the name, when the sentence is still about the secret: "password for X is …"
    r"(?:for|on|of|in|at|to|from|with|as|is|are|was|were|be|will|would|should|must|can|could|has|have|now|and|value)",
    re.IGNORECASE,
)
_CONNECTOR = re.compile(
    r"(?:!={1,2}|:=|=>|->|={1,3}|:(?![:/])|→|\|{1,2}|\s--?(?:body|value|b)\b|\b(?:is|are|was|were|be)\b)[\s\"'`“”‘’*(\[]{0,20}(?=\S)"
)
_DASH = re.compile(r"[\"'`“”*]{0,4}\s{1,20}[-–—]\s{1,20}(?=\S)")
_CHANGED_TO = re.compile(r"\bto\b[\s\"'`“”‘’*:]{1,20}(?=\S)", re.IGNORECASE)
_CHANGING = re.compile(r"\b(?:chang|set|updat|reset|rotat|switch|renam)", re.IGNORECASE)
_QUOTED = re.compile(r"""(?<![\w"'`“‘])["'`“‘]([^\s"'`”’]{4,200})["'`”’]""")
_TOKEN = re.compile(r"[^\s\"'`“”‘’,;()\[\]{}<>|]{1,300}")
_HARMLESS = re.compile(  # mixes letters and digits, or holds a symbol, but is no value
    r"[A-Z]{2,10}-\d+|[vV]?\d[\d.,:/-]*[a-zA-Z%]{0,3}|\d{4}-\d\d-\d\d\S*|[#@]\S*|https?:.*"
    r"|(?:[\w.@~+-]*/)+[\w.@~+-]*|[\w-]+(?:\.[\w-]+)*\.[a-z]{1,5}(?::\d+)*|[^\s@]+@[^\s@]+\.[a-z]+"
)
_NUMBERED = re.compile(r"[A-Za-z]?[a-z]+-?\d{1,3}")  # step12, python3: a value only where one is expected
_SYMBOL_INSIDE = re.compile(r"[A-Za-z0-9][!@#$%^&*~+?\\][A-Za-z0-9]")

# --- masked where they stand ------------------------------------------------------------------------------------------
_URL = re.compile(r"(?<![A-Za-z0-9+.-])([A-Za-z][A-Za-z0-9+.-]{0,20}://)(\S*)")
_KEY_IN_PATH = re.compile(r"(?=[^/]*\d)(?=[^/]*[A-Za-z])(?:[A-Za-z0-9]{8,}|[A-Za-z0-9_-]{20,})")
_EMAIL = re.compile(  # a top-level domain of letters, so a package pin (react@18.2.0) is not an address
    r"""(?<![^\s<>"'(),:;=|\[\]])[^\s<>"'(),:;=|@\[\]]{1,64}(?:@|%40)[^\s<>"'(),:;=|@/\[\]]{1,100}\.[^\W\d_]{2,24}\b"""
)
# user@host with no dot; not a package tag (scout@latest) or an action version (checkout@v4).
_USER_AT_HOST = re.compile(
    r"(?<![\w.%+@/-])[A-Za-z][\w.%+-]{0,63}@"
    r"(?!(?:latest|next|beta|alpha|canary|rc|main|master|stable|head|v?\d[\w.-]*)\b)[A-Za-z][\w-]{0,62}(?![\w-])",
    re.IGNORECASE,
)
_CARD = re.compile(r"(?<![\d.-])\d(?:[ -]?\d){12,18}(?![\d-])")
_SSN = re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])")
_PHONE = re.compile(
    r"(?<![\w+])\+\d(?:[ ().-]{0,2}\d){7,14}(?!\d)|(?<![\d.-])\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?![\d.-])"
)
_OS_HOME = re.compile(r"(/Users|/home)/(?!<user>)[^/\s]+")
_WINDOWS_HOME = re.compile(r"\b([A-Za-z]:[\\/]{1,4}users[\\/]{1,4})(?!<user>)[^\\/\s]+", re.IGNORECASE)
_TILDE_USER = re.compile(r"(?<![\w~/.-])~(?!<user>)[A-Za-z_][\w.-]{0,63}")
_HOME_END = r"(?=/|\s|$|[\"'),:;])"
# Home-folder names that say nothing about whose computer it is; masking them would only garble ordinary text.
_GENERIC_USERS = {"admin", "code", "dev", "home", "root", "scout", "test", "user", "work"}
_OPAQUE = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{32,}(?![A-Za-z0-9+/=_-])")
_OPAQUE_SHORT = re.compile(r"(?<![A-Za-z0-9+/=_.~-])[A-Za-z0-9+=_~-]{16,}(?![A-Za-z0-9+/=_~-])")


def _is_slug(token: str) -> bool:
    """True for separator-joined ordinary words/numbers, e.g. ``action-items/action-items-2026-12-18``."""
    parts = re.split(r"[-_/]", token)
    return len(parts) > 1 and all(p.isdigit() or (p.isalpha() and p.islower()) for p in parts if p)


def _classes(token: str) -> int:
    """How many of digits, upper case and lower case ``token`` mixes."""
    return sum(any(test(c) for c in token) for test in (str.isdigit, str.isupper, str.islower))


def _looks_opaque(token: str) -> bool:
    """True when a long ``token`` mixes at least two character classes and is not a plain slug."""
    return len(token) >= 32 and not _is_slug(token) and _classes(token) >= 2


def _looks_random(token: str) -> bool:
    """True for a shorter ``token`` with all three classes and several digits (``createOAuth2Client`` has one)."""
    return _classes(token) == 3 and sum(c.isdigit() for c in token) >= 3


def strip_controls(text: str) -> str:
    """``text`` without control and invisible characters (all but tab and newline) and lone surrogates (an emoji cut in
    half by an escape: it can't be written out as UTF-8)."""
    return _TERMINAL_CODE.sub("", text).translate(_UNSEEN)


def head(text: str) -> str:
    """At most :data:`RAW_MAX` characters of ``text``, cut on whitespace so no half of a value is left behind."""
    if len(text) <= RAW_MAX:
        return text
    cut = re.match(r".*\s", text[:RAW_MAX], re.DOTALL)
    return cut.group(0) if cut and cut.group(0).strip() else _MASK


def _is_secret_name(word: str) -> bool:
    segments = [s.lower() for s in _SEGMENT.findall(word)]
    return any(_SECRET_WORD.search(s) and not _ORDINARY.fullmatch(s) for s in segments)


def _is_strong(name: str) -> bool:
    """Whether ``name`` means a secret by itself: a password word, or a setting such as ``API_TOKEN``."""
    segments = [t.lower() for t in _SEGMENT.findall(name)]
    return any(_PASS_WORD.search(t) and not _ORDINARY.fullmatch(t) for t in segments) or bool(_ENV_NAME.fullmatch(name))


def _names(text: str) -> list[re.Match[str]]:
    """The secret-looking names in ``text``, without a database's ``primary key`` and the like."""
    return [
        w
        for w in _WORD.finditer(text)
        if _is_secret_name(w.group(0))
        and not (w.group(0).lower() in ("key", "keys") and _PLAIN_KEY.search(text, max(0, w.start() - 20), w.start()))
    ]


def _is_prose(name: re.Match[str], text: str, at: int) -> bool:
    """Whether a colon after ``name`` opens a sentence: a commit's ``fix(auth): …``, or ``auth: handle expired …``."""
    if _SCOPE.search(text, max(0, name.start() - 20), name.start()):
        return True
    return name.group(0).lower() == "auth" and bool(re.match(r"[a-z]{2,20} [a-z]{2,}", text[at : at + 60]))


def _looks_like_value(token: str, *, strong: bool, near: bool = False) -> bool:
    """Whether ``token`` reads as a password or key and not as a word, a version, a path or an address.

    ``near``: it stands right after ``is`` or a sign, so less is asked of it.
    """
    token = token.strip(".:!?*_=")
    if len(token) < 6 or _HARMLESS.fullmatch(token) or (not near and _NUMBERED.fullmatch(token)):
        return False
    digits = sum(c.isdigit() for c in token)
    if digits and any(c.isalpha() for c in token):
        return strong or near or (len(token) >= 8 and digits >= 2 and not _is_slug(token))
    return _SYMBOL_INSIDE.search(token) is not None


def _value_after(name: re.Match[str], line: str, *, strong: bool) -> int | None:
    """Where the value ``name`` leads up to starts, when something on the way points at it (``is``, ``=``, ``→``…)."""
    rest = line[name.end() : name.end() + 200]
    following = re.match(r"[\s\"'`“”*]{0,20}([A-Za-z]+)", rest)
    # In "password reset flow: …" the name only describes the next noun, so a plain word after the sign is no value.
    compound = following is not None and not _LINKING.fullmatch(following.group(1))
    prose = _SCOPE.search(line, max(0, name.start() - 20), name.start()) is not None
    signs = list(_CONNECTOR.finditer(rest))
    if dash := _DASH.match(rest):
        signs.append(dash)
    if _CHANGING.search(line, 0, name.end() + 200):
        signs += _CHANGED_TO.finditer(rest)
    for sign in sorted(signs, key=lambda m: m.end()):
        token = _TOKEN.match(rest, sign.end())
        if token is None:
            continue
        word = token.group(0).rstrip(".:!?")
        if strong and not compound and not prose and word and not _BENIGN_WORD.fullmatch(word):
            return name.end() + sign.end()
        if _looks_like_value(word, strong=strong, near=True):
            return name.end() + sign.end()
    return None


def _lines(text: str) -> list[tuple[int, str]]:
    """(offset, line) for each line, run on into the next one with text when it ends right after a name."""
    lines = [(m.start(), m.group(0)) for m in re.finditer(r"[^\n]+", text) if m.group(0).strip()]
    out = []
    for n, (at, line) in enumerate(lines):
        last = re.search(r"([A-Za-z][A-Za-z0-9_-]{0,79})[\W_]{0,10}\Z", line)
        if last and n + 1 < len(lines) and _is_secret_name(last.group(1)):
            start, after = lines[n + 1]
            if not re.match(r"\s*(?:[-*+#>]|\d+[.)])\s", after):  # the next point of a list
                line = text[at : start + len(after)]
        out.append((at, line))
    return out


def _sentence_value(text: str) -> int | None:
    """Where the first value on a line that also has a secret-looking name starts, or None."""
    for at, line in _lines(text):
        names = _names(line)
        if not names:
            continue
        strong = any(_is_strong(n.group(0)) for n in names)
        spans = {n.span() for n in names}
        starts = []
        for t in _TOKEN.finditer(line):
            sign = re.search(r"[:=]", t.group(0))  # name=value: from the value on
            value = t.start() + (sign.end() if sign and not _HARMLESS.fullmatch(t.group(0)) else 0)
            if t.span() not in spans and _looks_like_value(line[value : t.end()], strong=strong):
                starts.append(value)
                break
        if strong:
            starts += [
                q.start(1)
                for q in _QUOTED.finditer(line, names[0].end())
                if q.span(1) not in spans and not _HARMLESS.fullmatch(q.group(1))
            ]
        for name in names:
            found = _value_after(name, line, strong=_is_strong(name.group(0)))
            if found is not None:
                starts.append(found)
                break
        if starts:
            return at + min(starts)
    return None


def _word_value(name: str, text: str, m: re.Match[str]) -> bool:
    """Whether the word after ``name``, with no operator between them, reads as its value (``password is x``)."""
    word = re.split(r"[\s\"'`,;)]", text[m.end() : m.end() + 200], maxsplit=1)[0].rstrip(".:!?")
    mixed = any(c.isdigit() for c in word) and any(c.isalpha() for c in word)
    if _PASS_WORD.search(name.lower()):
        return bool(word) and (
            (m.group(1) is not None and not _BENIGN_WORD.fullmatch(word)) or (mixed and len(word) >= 6)
        )
    if not re.fullmatch(r"[A-Za-z0-9+/=_.~-]+", word) or _is_slug(word):
        return False
    return (mixed and len(word) >= 8 and sum(c.isdigit() for c in word) >= 2) or (len(word) >= 24 and "/" not in word)


def _named_value(text: str) -> int | None:
    """Where the value of the first secret-looking name starts, or None."""
    starts = [m.end() for m in (_COMMAND.search(text), _CLI_USER.search(text)) if m]
    sentence = _sentence_value(text)
    if sentence is not None:
        starts.append(sentence)
    for w in _names(text):
        name, before = w.group(0), text[max(0, w.start() - 1) : w.start()]
        m = _ASSIGNED.match(text, w.end())
        if m is not None and _is_prose(w, text, m.end()):
            continue
        if m is None and before in ("<", ":"):
            m = _XML_VALUE.match(text, w.end())
        if m is None and before == "-":
            m = _FLAG_VALUE.match(text, w.end())
        if m is not None:
            found = bool(_PASS_WORD.search(name.lower())) or not _BENIGN_VALUE.match(text, m.end())
        else:
            m = _NEXT_WORD.match(text, w.end())
            found = m is not None and _word_value(name, text, m)
        if m is not None and found:
            starts.append(m.end())
            break
    return min(starts, default=None)


def _mask_url(m: re.Match[str]) -> str:
    """The URL without its sign-in part, query and fragment, and with key-like path parts masked."""
    rest = m.group(2)
    if "@" in rest:
        rest = f"{_MASK}@{rest.rpartition('@')[2]}"
    rest = re.split(r"[?#]", rest, maxsplit=1)[0]
    host, slash, path = rest.partition("/")
    if path and "hook" in rest.lower():  # a webhook's address is its password
        path = _MASK
    path = "/".join(_MASK if _KEY_IN_PATH.fullmatch(p) and not _is_slug(p) else p for p in path.split("/"))
    return f"{m.group(1)}{host}{slash}{path}"


def _luhn(digits: str) -> bool:
    doubled = [int(c) * (1 + n % 2) for n, c in enumerate(reversed(digits))]
    return sum(d - 9 if d > 9 else d for d in doubled) % 10 == 0


def _mask_card(m: re.Match[str]) -> str:
    return "[number]" if _luhn(re.sub(r"\D", "", m.group(0))) else m.group(0)


def mask_encoded_home(text: str, *, home: Path) -> str:
    """Claude Code's encoded project-dir form of the home (``-Users-alex-code-app``) as ``-~`` (``-~-code-app``).

    The encoded form spells the username, as the plain path does.
    """
    encoded = encode_dirname(str(home).rstrip("/"))
    if not encoded.strip("-"):
        return text
    return re.sub(r"(?<![A-Za-z0-9])" + re.escape(encoded) + r"(?=[-/]|\s|$|[\"'),:;])", "-~", text)


def _mask_user(text: str, home: Path) -> str:
    """The home folder's own name (usually the account name) as ``<user>`` wherever it stands as a word."""
    user = home.name
    if len(user) < 3 or user.lower() in _GENERIC_USERS:
        return text
    return re.sub(rf"(?i)(?<![A-Za-z0-9]){re.escape(user)}(?![A-Za-z0-9])", "<user>", text)


def _mask_opaque(text: str) -> str:
    text = _OPAQUE.sub(lambda m: _MASK if _looks_opaque(m.group(0)) else m.group(0), text)
    return _OPAQUE_SHORT.sub(lambda m: _MASK if _looks_random(m.group(0)) else m.group(0), text)


def _masked(text: str, home: Path) -> str:
    """``text`` cut and masked, with :data:`_SECRET` where a secret was."""
    text = head(strip_controls(text))
    text = _PRIVATE_BLOCK.sub(_SECRET, text)
    text = _KNOWN.sub(_SECRET, text)
    start = _named_value(text)
    if start is not None:
        text = text[:start] + _SECRET
    text = redact_secrets(text).replace("<redacted>", _MASK)
    text = _URL.sub(_mask_url, text)
    text = _EMAIL.sub("[email]", text)
    text = _USER_AT_HOST.sub("[email]", text)
    home_str = str(home).rstrip("/")
    if home_str:
        text = re.sub(re.escape(home_str) + _HOME_END, "~", text)
    text = mask_encoded_home(text, home=home)
    text = _OS_HOME.sub(lambda m: f"{m.group(1)}/<user>", text)
    text = _WINDOWS_HOME.sub(lambda m: f"{m.group(1)}<user>", text)
    text = _TILDE_USER.sub("~<user>", text)
    text = _mask_user(text, home)
    text = _SSN.sub("[number]", _CARD.sub(_mask_card, text))
    text = _PHONE.sub("[number]", text)
    # An address goes part by part, so a long path isn't taken for one opaque token.
    pieces = re.split(r"([A-Za-z][A-Za-z0-9+.-]{0,20}://\S*)", text)
    return "".join(
        "/".join(map(_mask_opaque, piece.split("/"))) if n % 2 else _mask_opaque(piece)
        for n, piece in enumerate(pieces)
    )


def redact(text: str, *, home: Path) -> str:
    """The first :data:`RAW_MAX` characters of ``text`` with secrets and personal details masked.

    After a secret-looking name, everything from its value to the end is masked: where a value ends can't be told.
    """
    return _masked(text, home).replace(_SECRET, _MASK)


def scrub(text: str, *, home: Path, limit: int = 200) -> str | None:
    """``text`` redacted and clipped for an item, or None when the part kept would hold a masked secret.

    Dropping the item means a secret whose edges a pattern misjudged isn't half shown.
    """
    kept = clip(_masked(text, home), limit)
    return None if _SECRET in kept else kept


def redact_path(parts: list[str], *, home: Path) -> str:
    """Path components joined with ``/``, each redacted by itself so a long path isn't taken for one opaque token.

    A Claude Code project folder (the encoded working directory) is structure, not a secret: only the home and the
    account name in it are masked.
    """
    shown: list[str] = []
    for n, part in enumerate(parts):
        if n and parts[n - 1] == "projects" and part.startswith("-"):
            shown.append(_mask_user(mask_encoded_home(strip_controls(part), home=home), home))
        else:
            shown.append(redact(part, home=home))
    return "/".join(shown).replace("//", "/")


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
