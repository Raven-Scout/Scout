"""Programs that send a file over the network: what curl, wget, HTTPie and their kin read.

The run sandbox lets a run reach the network, so a sender that takes a file is a reader of it, and one whose
content leaves the machine. :func:`scout.kb.other_reads.other_reads` asks this module about the programs in
:data:`scout.kb.other_reads.SENDERS`:

- **curl**: an ``@file`` value of ``-d``/``--data*``, ``--json`` and ``--url-query``; ``-F name=@file`` and
  ``name=<file``; ``-T``/``--upload-file``; a ``file://`` URL; ``-K``/``--config``; ``--variable name@file``, and
  the ``--expand-*`` options built from variables; and the options that send or print a file another way
  (``-H @file``, ``-w @file``, ``-b file``, ``--netrc-file``, ``--etag-compare``, ``--url @file``).
- **wget** / **wget2**: ``--post-file``, ``--body-file``, ``-i``/``--input-file``, ``--load-cookies``,
  ``--config``, and the same settings given with ``-e``.
- **http** / **https** / **xh** / **xhs** (HTTPie): a ``@file`` body, ``field@file``, ``field=@file``,
  ``field:=@file``, ``Header:@file`` and ``param==@file``.
- **sftp**: the batch file ``-b`` names. Its commands (``put …``) come from that file or from stdin, so what it
  uploads isn't in the command: :attr:`OtherReads.built`.
- **socat**: a ``FILE:``/``OPEN:``/``GOPEN:`` address or a bare path; ``EXEC:`` and ``SYSTEM:`` run a command.
- **ncat**: ``--exec``/``--sh-exec`` run a command, ``--lua-exec`` a script.

Stdin is not a file here: ``@-``, ``-T -`` and ``wget -i -`` read what the pipe or the redirect gives them, and
the gate judges that where it judges every other pipe and ``< file``. So ``scoutctl kb read x | curl -d @-``
stays a labelled read that the outbound rules judge.

scp and rsync sources are :mod:`scout.kb.other_reads`' copies; a file given to ``nc`` is a redirect or a pipe.

Pure: it judges words and does no I/O.
"""

from __future__ import annotations

import re
from urllib.parse import unquote

from scout.kb.other_reads import FILE, SENDERS, OtherReads, _getopt, _values

# What scout.kb.live_run puts in place of a glob character a quote keeps literal (its _SHIELD). A sender opens
# the path it is given without the shell's help, so a quoted `{`, `[` or `?` is curl's own to read.
_SHIELDED = {"": "*", "": "?", "": "[", "": "{", "": "~"}
_MAX_ALTERNATIVES = 64  # paths one `{a,b}` word may spell before it counts as built


def _plain(word: str) -> str:
    return "".join(_SHIELDED.get(c, c) for c in word)


def _spelled_out(args: list[str], files: tuple[str, ...], known: frozenset[str] | set[str]) -> list[str]:
    """``args`` with an abbreviated long option written in full when it can only be one of ``files`` (the
    options that take a file): curl and wget both take an unambiguous prefix (``--upload``, ``--post-f=x``). An
    option in ``known`` is itself."""
    out: list[str] = []
    for i, a in enumerate(args):
        if a == "--":
            return out + args[i:]
        flag, eq, value = a.partition("=")
        if a.startswith("--") and len(flag) > 3 and flag not in known:
            hits = [f for f in files if f.startswith(flag)]
            if len(hits) == 1:
                a = hits[0] + eq + value
        out.append(a)
    return out


def _file(out: OtherReads, word: str) -> None:
    """A file the program opens, as the shell hands the word over; ``-`` and nothing are stdin."""
    if word and word != "-":
        out.reads.append((word, FILE))


# ----- curl ------------------------------------------------------------------------------------------------

# Every option that takes a value (`curl --help all`, 8.x), so the word after one is never read as another option.
_CURL_VALUES = {
    "-A", "-b", "-c", "-C", "-d", "-D", "-e", "-E", "-F", "-H", "-K", "-m", "-o", "-P", "-Q", "-r", "-t", "-T",
    "-u", "-U", "-w", "-x", "-X", "-y", "-Y", "-z",
    "--abstract-unix-socket", "--alt-svc", "--aws-sigv4", "--cacert", "--capath", "--cert", "--cert-type",
    "--ciphers", "--config", "--connect-timeout", "--connect-to", "--continue-at", "--cookie", "--cookie-jar",
    "--create-file-mode", "--crlfile", "--curves", "--data", "--data-ascii", "--data-binary", "--data-raw",
    "--data-urlencode", "--delegation", "--dns-interface", "--dns-ipv4-addr", "--dns-ipv6-addr", "--dns-servers",
    "--doh-url", "--dump-header", "--ech", "--egd-file", "--engine", "--etag-compare", "--etag-save",
    "--expect100-timeout", "--form", "--form-string", "--ftp-account", "--ftp-alternative-to-user",
    "--ftp-method", "--ftp-port", "--ftp-ssl-ccc-mode", "--happy-eyeballs-timeout-ms", "--haproxy-clientip",
    "--header", "--hostpubmd5", "--hostpubsha256", "--hsts", "--interface", "--ip-tos", "--ipfs-gateway",
    "--json", "--keepalive-time", "--key", "--key-type", "--knownhosts", "--krb", "--libcurl", "--limit-rate",
    "--local-port", "--login-options", "--mail-auth", "--mail-from", "--mail-rcpt", "--max-filesize",
    "--max-redirs", "--max-time", "--netrc-file", "--noproxy", "--oauth2-bearer", "--output", "--output-dir",
    "--parallel-max", "--pass", "--pinnedpubkey", "--preproxy", "--proto", "--proto-default", "--proto-redir",
    "--proxy", "--proxy-cacert", "--proxy-capath", "--proxy-cert", "--proxy-cert-type", "--proxy-ciphers",
    "--proxy-crlfile", "--proxy-header", "--proxy-key", "--proxy-key-type", "--proxy-pass",
    "--proxy-pinnedpubkey", "--proxy-service-name", "--proxy-tls13-ciphers", "--proxy-tlsauthtype",
    "--proxy-tlspassword", "--proxy-tlsuser", "--proxy-user", "--proxy1.0", "--pubkey", "--quote",
    "--random-file", "--range", "--rate", "--referer", "--request", "--request-target", "--resolve", "--retry",
    "--retry-delay", "--retry-max-time", "--sasl-authzid", "--service-name", "--sigalgs", "--socks4",
    "--socks4a", "--socks5", "--socks5-gssapi-service", "--socks5-hostname", "--speed-limit", "--speed-time",
    "--ssl-sessions", "--stderr", "--telnet-option", "--tftp-blksize", "--time-cond", "--tls-max",
    "--tls13-ciphers", "--tlsauthtype", "--tlspassword", "--tlsuser", "--trace", "--trace-ascii",
    "--trace-config", "--unix-socket", "--upload-file", "--upload-flags", "--url", "--url-query", "--user",
    "--user-agent", "--variable", "--vlan-priority", "--write-out",
}  # fmt: skip
_CURL_VALUES |= {"--expand-" + flag[2:] for flag in _CURL_VALUES if flag.startswith("--")}
# The short spellings of the options judged below.
_CURL_SHORT = {"-d": "--data", "-F": "--form", "-T": "--upload-file", "-K": "--config", "-H": "--header",
               "-w": "--write-out", "-b": "--cookie"}  # fmt: skip
_CURL_AT = {"--data", "--data-ascii", "--data-binary", "--json", "--header", "--proxy-header", "--write-out"}
_CURL_FILES = ("--data", "--data-ascii", "--data-binary", "--data-urlencode", "--json", "--url-query", "--form",
               "--upload-file", "--config", "--variable", "--header", "--proxy-header", "--write-out", "--cookie",
               "--netrc-file", "--etag-compare", "--url")  # fmt: skip
# Options with no value that one of _CURL_FILES starts with: `--head` is not `--header`.
_CURL_KNOWN = _CURL_VALUES | {"--head", "--netrc", "--netrc-optional", "--form-escape"}
_CURL_VARIABLE = re.compile(r"%?([A-Za-z0-9_]+)(?:\[[^\]]*\])?([=@])(.*)", re.S)
_CURL_EXPANDS = re.compile(r"\{\{\s*([^}]*?)\s*\}\}")
# One file of `-F name=@a,"b,c";type=t`: a quoted name (which may hold `,` and `;`) or a bare one, then its
# `;key=value` settings, up to the next `,`.
_CURL_FORM_FILE = re.compile(r'(?:"((?:[^"\\]|\\.)*)"|([^,;]*))(?:;[^,]*)?(?:,|$)')
_FILE_URL = re.compile(r"file:(.*)", re.I | re.S)


def _curl_globbed(word: str, out: OtherReads) -> None:
    """A path curl globs itself (``{a,b}`` alternatives, ``[1-3]`` ranges; ``-g`` turns it off), opened as
    written: each alternative, and a range is a path it builds."""
    paths = [""]
    for part in re.split(r"(\{[^{}]*\})", word):
        choices = part[1:-1].split(",") if part.startswith("{") and part.endswith("}") else [part]
        paths = [p + c for p in paths for c in choices]
        if len(paths) > _MAX_ALTERNATIVES:
            out.built = True
            return
    for path in paths:
        if "[" in path:
            out.built = True
        elif path and path != "-":
            out.literal.append(path)


def _curl_url(url: str, globs: bool, file_default: bool, out: OtherReads) -> None:
    """A ``file://`` URL reads that file: its path percent-decoded, without ``?query`` or ``#fragment``."""
    url = _plain(url)
    m = _FILE_URL.fullmatch(url)
    if m is None and not (file_default and "://" not in url):
        return
    rest = m[1] if m is not None else url
    if rest.startswith("//"):
        host, slash, path = rest[2:].partition("/")
        # `file://localhost/x` is /x. Any other "host" is a word the shell fills in (`file://$PWD/x`): the path.
        rest = slash + path if host.lower() in ("", "localhost", "127.0.0.1") else rest[2:]
    rest = unquote(re.split(r"[?#]", rest, maxsplit=1)[0])
    if globs:
        _curl_globbed(rest, out)
    elif rest:
        out.literal.append(rest)


def _curl_form(value: str, out: OtherReads) -> None:
    """``-F name=@file`` uploads it and ``name=<file`` sends its text: ``@a,b`` is several files, and
    ``;type=…`` after a name is not part of it."""
    _name, _eq, content = value.partition("=")
    if content[:1] not in ("@", "<"):
        return
    for m in _CURL_FORM_FILE.finditer(content[1:]):
        _file(out, re.sub(r"\\(.)", r"\1", m[1]) if m[1] is not None else m[2])


def _curl_expanded(value: str, variables: dict[str, str | None]) -> str | None:
    """An ``--expand-*`` value with its ``{{name}}`` filled in; None when one is a variable curl takes from a
    file or the environment, passes through a function (``{{name:trim}}``), or was never set."""
    known = True

    def fill(m: re.Match[str]) -> str:
        nonlocal known
        text = variables.get(m[1])
        known = known and text is not None
        return text or ""

    filled = _CURL_EXPANDS.sub(fill, value)
    return filled if known else None


def _curl(args: list[str]) -> OtherReads:
    opts, plain = _getopt(_spelled_out(args, _CURL_FILES, _CURL_KNOWN), _CURL_VALUES)
    out = OtherReads()
    globs = not any(f in ("-g", "--globoff") for f, _ in opts)
    file_default = any(_plain(v).lower() == "file" for v in _values(opts, "--proto-default"))
    variables: dict[str, str | None] = {}
    urls = list(plain)
    for short, value in opts:
        flag = _CURL_SHORT.get(short, short)
        if value is None:
            continue
        if flag.startswith("--expand-"):
            flag, filled = "--" + flag[len("--expand-") :], _curl_expanded(value, variables)
            if filled is None:
                out.built = True  # what the variable holds isn't in the command
                continue
            value = filled
        if flag == "--variable":
            m = _CURL_VARIABLE.fullmatch(value)
            if m is not None and m[2] == "@" and not value.startswith("%"):
                _file(out, m[3])
            if m is not None:
                variables[m[1]] = m[3] if m[2] == "=" and not value.startswith("%") else None
        elif flag in _CURL_AT:
            if value.startswith("@"):
                _file(out, value[1:])
        elif flag in ("--data-urlencode", "--url-query"):
            # `content`, `=content`, `name=content`, `@file`, `name@file`; `--url-query +content` is as written.
            at, eq = value.find("@"), value.find("=")
            if at >= 0 and (eq < 0 or at < eq) and not (flag == "--url-query" and value.startswith("+")):
                _file(out, value[at + 1 :])
        elif flag == "--form":
            _curl_form(value, out)
        elif flag == "--upload-file":
            if _plain(value) not in ("-", ".", ""):  # `.` is stdin too
                if globs and re.search(r"[{\[]", _plain(value)):
                    _curl_globbed(_plain(value), out)
                else:
                    _file(out, value)
        elif flag == "--config":
            _file(out, value)
            out.built = True  # the options in a config file aren't in the command
        elif flag == "--cookie":
            if "=" not in value:  # a file of cookies to send, not `name=value`
                _file(out, value)
        elif flag in ("--netrc-file", "--etag-compare"):
            _file(out, value)
        elif flag == "--url":
            if value.startswith("@"):  # a file of URLs
                _file(out, value[1:])
                out.built = True
            else:
                urls.append(value)
    for url in urls:
        _curl_url(url, globs, file_default, out)
    return out


# ----- wget ------------------------------------------------------------------------------------------------

_WGET_FILES = ("--post-file", "--body-file", "--input-file", "--load-cookies", "--config")
_WGET_LONGS = (*_WGET_FILES, "--execute", "--use-askpass")
_WGET_VALUES = {"-a", "-A", "-B", "-D", "-e", "-i", "-I", "-l", "-o", "-O", "-P", "-Q", "-R", "-t", "-T", "-U", "-w",
                "-X", *_WGET_LONGS}  # fmt: skip
_WGET_KNOWN = frozenset(_WGET_VALUES)
# The wgetrc settings `-e` can give, spelled as wget compares them (case, `-` and `_` ignored).
_WGETRC_FILES = {"postfile", "bodyfile", "input", "loadcookies"}


def _wget(args: list[str]) -> OtherReads:
    opts, _plain_words = _getopt(_spelled_out(args, _WGET_LONGS, _WGET_KNOWN), _WGET_VALUES)
    out = OtherReads()
    for value in _values(opts, "--post-file", "--body-file", "--input-file", "-i", "--load-cookies"):
        _file(out, value)
    for value in _values(opts, "--config"):
        _file(out, value)
        out.built = True  # the settings in a config file aren't in the command
    for value in _values(opts, "-e", "--execute"):
        name, eq, setting = value.partition("=")
        if eq and re.sub(r"[-_\s]", "", name).lower() in _WGETRC_FILES:
            _file(out, setting.strip())
    out.programs += _values(opts, "--use-askpass")
    return out


# ----- HTTPie ----------------------------------------------------------------------------------------------

_HTTPIE_VALUES = {"-a", "--auth", "-A", "--auth-type", "-o", "--output", "-p", "--print", "-s", "--style", "-P",
                  "--history-print", "--pretty", "--format-options", "--response-charset", "--response-mime",
                  "--session", "--session-read-only", "--proxy", "--cert", "--cert-key", "--cert-key-pass",
                  "--verify", "--ssl", "--ciphers", "--timeout", "--max-redirects", "--max-headers", "--boundary",
                  "--raw", "--default-scheme", "--bearer", "--unix-socket", "--interface", "--resolve",
                  "--http-version"}  # fmt: skip


def _httpie_item(item: str, out: OtherReads) -> None:
    """A request item that names a file: ``@file`` (the body), ``field@file`` (an upload, ``;type=…`` after it),
    ``field=@file``, ``field:=@file``, ``Header:@file`` and ``param==@file``. HTTPie splits an item at its first
    separator, so ``a=b@c`` is text."""
    i = 0
    while i < len(item) and item[i] not in ":=@":
        i += 2 if item[i] == "\\" else 1
    rest = item[i:]
    if rest.startswith("@"):
        _file(out, rest[1:].split(";type=", 1)[0])
        return
    for separator in (":=@", "==@", "=@", ":@"):
        if rest.startswith(separator):
            _file(out, rest[len(separator) :])
            return


def _httpie(args: list[str]) -> OtherReads:
    _opts, plain = _getopt(args, _HTTPIE_VALUES)
    out = OtherReads()
    for item in plain[1:]:  # the first is the method or the URL; a URL after it has `://`, which is no item
        _httpie_item(item, out)
    return out


# ----- sftp, socat, ncat -----------------------------------------------------------------------------------

_SFTP_VALUES = {"-B", "-b", "-c", "-D", "-F", "-i", "-J", "-l", "-o", "-P", "-R", "-S", "-s", "-X"}
_SOCAT_FILE = {"FILE", "OPEN", "GOPEN"}
_SOCAT_RUNS = {"EXEC", "SYSTEM", "SHELL"}
_NCAT_VALUES = {"-e", "--exec", "-c", "--sh-exec", "--lua-exec", "-p", "--source-port", "-s", "--source", "-w",
                "--wait", "-i", "--idle-timeout", "-m", "--max-conns", "-g", "-G", "-o", "--output", "-x",
                "--hex-dump", "--proxy", "--proxy-type", "--proxy-auth", "--proxy-dns", "--ssl-cert", "--ssl-key",
                "--ssl-trustfile", "--ssl-ciphers", "--ssl-servername", "--ssl-alpn", "--allow", "--allowfile",
                "--deny", "--denyfile", "-d", "--delay", "-P", "-T"}  # fmt: skip


def _sftp(args: list[str]) -> OtherReads:
    opts, _plain_words = _getopt(args, _SFTP_VALUES)
    out = OtherReads(built=True)  # its `put`s come from the batch file or from stdin
    for value in _values(opts, "-b"):
        _file(out, value)
    return out


def _socat(args: list[str]) -> OtherReads:
    out = OtherReads()
    for address in (a for a in args if not a.startswith("-")):
        kind, colon, rest = address.partition(":")
        spec = (rest if colon else address).split(",", 1)[0]
        if colon and kind.upper() in _SOCAT_RUNS:
            out.programs.append(spec)
        elif (colon and kind.upper() in _SOCAT_FILE) or (not colon and "/" in spec):
            _file(out, spec)
    return out


def _ncat(args: list[str]) -> OtherReads:
    opts, _plain_words = _getopt(args, _NCAT_VALUES)
    out = OtherReads(programs=_values(opts, "-e", "--exec", "-c", "--sh-exec"))
    for value in _values(opts, "--lua-exec"):
        _file(out, value)
        out.built = True
    return out


# ----- the table -------------------------------------------------------------------------------------------

_JUDGES = {
    "curl": _curl,
    "wget": _wget,
    "wget2": _wget,
    "http": _httpie,
    "https": _httpie,
    "xh": _httpie,
    "xhs": _httpie,
    "sftp": _sftp,
    "socat": _socat,
    "ncat": _ncat,
}

assert SENDERS == _JUDGES.keys()  # one list: other_reads sends exactly these here


def network_reads(name: str, args: list[str]) -> OtherReads | None:
    """What sender ``name args`` reads (see the module's docstring), or None for a program that isn't one and for
    a call that reads no file (``curl -s URL``): the gate then treats it as it did before it knew senders."""
    judge = _JUDGES.get(name)
    found = judge(args) if judge is not None else None
    if found is None or not (found.reads or found.literal or found.built or found.programs):
        return None
    return found
