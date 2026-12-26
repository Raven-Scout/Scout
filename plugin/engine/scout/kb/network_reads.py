"""Programs that send a file over the network: what curl, wget, HTTPie and their kin read.

The run sandbox lets a run reach the network, so a sender that takes a file is a reader of it, and one whose
content leaves the machine. :func:`scout.kb.other_reads.other_reads` asks this module about the programs in
:data:`scout.kb.other_reads.SENDERS`:

- **curl** (and **curlie**): an ``@file`` value of ``-d``/``--data*``, ``--json`` and ``--url-query``; ``-F
  name=@file``, ``name=<file`` and a part's ``;headers=@file``; ``-T``/``--upload-file``; a ``file://`` URL, once
  curl's own globbing has spelled it (``fil{e}://``, ``[f-f]ile://``); ``-K``/``--config``; ``--variable
  name@file`` (``%name@file`` too), and the ``--expand-*`` options built from variables; and the options that
  send or print a file another way (``-H @file``, ``-w @file``, ``-b file``, ``--netrc-file``,
  ``--etag-compare``, ``--url @file``).
- **wget** / **wget2**: ``--post-file``, ``--body-file``, ``-i``/``--input-file``, ``--load-cookies``,
  ``--config``, and the same settings given with ``-e``.
- **http** / **https** / **xh** / **xhs** (HTTPie): a ``@file`` body, ``field@file``, ``field=@file``,
  ``field:=@file``, ``Header:@file`` and ``param==@file``.
- **sftp**: the batch file ``-b`` names, whose ``put``s aren't in the command (:attr:`OtherReads.built`), and
  the command ``-o ProxyCommand=`` runs.
- **socat**: a ``FILE:``/``OPEN:``/``GOPEN:``/``PIPE:``/``CREATE:`` address or a bare path; ``EXEC:`` and
  ``SYSTEM:`` run a command.
- **ncat**, **nc**, **netcat**: ``--exec``/``--sh-exec`` (``-e``, ``-c``) run a command, ``--lua-exec`` a script.
- **gh**: ``gist create FILE``, ``api --input FILE`` and ``-F key=@FILE``, ``release create|upload TAG FILE``,
  ``-F``/``--body-file``/``--notes-file FILE``, ``workflow run -F key=@FILE``, ``ssh-key``/``gpg-key add FILE``
  and ``codespace cp FILE remote:…``.

Three more things are judged here for programs that aren't senders: the senders ``find -exec`` runs
(:func:`find_exec`), ``python -m http.server``, which serves a folder (:func:`http_server`), and the text a
command feeds a sender that takes its orders from stdin (``curl -K -``, an sftp session: :func:`fed_reads`).

Stdin is not a file here: ``@-``, ``-T -`` and ``wget -i -`` read what the pipe or the redirect gives them, and
the gate judges that where it judges every other pipe and ``< file``. So ``scoutctl kb read x | curl -d @-``
stays a labelled read that the outbound rules judge.

scp and rsync sources are :mod:`scout.kb.other_reads`' copies; a file given to ``nc`` is a redirect or a pipe.

Not judged: files a program reads but doesn't send (``--cert``, ``--key``, ``--cacert``, ``--hsts``,
``--alt-svc``, wget's certificate options), and aws, gsutil, mail, mutt, lftp, ftp,
tftp and aria2c.

Pure: it judges words and does no I/O.
"""

from __future__ import annotations

import base64
import json
import posixpath
import re
import shlex
from urllib.parse import quote, unquote

from scout.kb.other_reads import COVERS, FILE, SENDERS, OtherReads, _getopt, _values

# What scout.kb.live_run puts in place of a glob character a quote keeps literal (its _SHIELD). A sender opens
# the path it is given without the shell's help, so a quoted `{`, `[` or `?` is curl's own to read.
_SHIELDED = {"": "*", "": "?", "": "[", "": "{", "": "~", "\ue007": "\\"}
_MAX_ALTERNATIVES = 64  # paths one `{a,b}` word may spell before it counts as built


def _plain(word: str) -> str:
    return "".join(_SHIELDED.get(c, c) for c in word)


def _plainly(match: re.Pattern[str], word: str) -> re.Match[str] | None:
    """``match`` against ``word`` as the program gets it: a quote's shield stands for one character, so the
    match's spans are ``word``'s own."""
    return match.fullmatch(_plain(word))


def _spelled_out(args: list[str], files: tuple[str, ...], known: frozenset[str] | set[str]) -> list[str]:
    """``args`` with an abbreviated long option written in full when it starts one of ``files`` (the options
    that take a file): curl and wget both take an unambiguous prefix (``--upload``, ``--post-f=x``). An option
    in ``known`` is itself."""
    out: list[str] = []
    for i, a in enumerate(args):
        if a == "--":
            return out + args[i:]
        flag, eq, value = a.partition("=")
        if a.startswith("--") and len(flag) > 3 and flag not in known:
            hits = sorted((f for f in files if f.startswith(flag)), key=len)
            if hits:  # several: the shortest (`--dat` is `--data`), which reads no less than its kin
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
# What an abbreviated long option may stand for: the options judged here, as written and as `--expand-…`.
_CURL_LONGS = (*_CURL_FILES, "--proto-default", *("--expand-" + f[2:] for f in _CURL_FILES))
# Options with no value that one of _CURL_FILES starts with: `--head` is not `--header`.
_CURL_KNOWN = _CURL_VALUES | {"--head", "--netrc", "--netrc-optional", "--form-escape"}
_CURL_VARIABLE = re.compile(r"%?([A-Za-z0-9_]+)(?:\[[^\]]*\])?([=@])(.*)", re.S)
_CURL_EXPANDS = re.compile(r"\{\{\s*([^}:]*?)\s*((?::[^}:]*)*)\}\}")
# One file of `-F name=@a,"b,c";type=t`: a quoted name (which may hold `,` and `;`) or a bare one, then its
# `;key=value` settings, up to the next `,`.
_CURL_FORM_FILE = re.compile(r'(?:"((?:[^"\\]|\\.)*)"|([^,;]*))(?:;[^,]*)?(?:,|$)')
# A part's `;headers=@file` or `;headers=<file`: curl reads that part's header lines from the file, whatever the
# part's content is (`k=v;headers=@f`). The name quoted or bare; curl reads a modifier in any case (`HEADERS=`).
_CURL_FORM_HEADERS = re.compile(r';\s*headers\s*=\s*[@<]\s*(?:"((?:[^"\\]|\\.)*)"|([^;,]*))', re.I)
_FILE_URL = re.compile(r"file:(.*)", re.I | re.S)
_CURL_RANGE = re.compile(r"\[(?:([A-Za-z])-([A-Za-z])|(\d+)-(\d+))(?::(\d+))?\]")


def _curl_range(m: re.Match[str]) -> list[str] | None:
    """The spellings of one ``[a-c]`` or ``[01-10:2]`` range; None for more than _MAX_ALTERNATIVES."""
    step = max(int(m[5] or 1), 1)
    if m[1] is not None:
        first, last = ord(m[1]), ord(m[2])
        if last < first:
            return [m[0]]  # no range: curl refuses it
        return [chr(c) for c in range(first, last + 1, step)][: _MAX_ALTERNATIVES + 1]
    first, last = int(m[3]), int(m[4])
    if last < first:
        return [m[0]]
    if (last - first) // step >= _MAX_ALTERNATIVES:
        return None
    width = len(m[3]) if m[3].startswith("0") and len(m[3]) > 1 else 0
    return [str(n).zfill(width) for n in range(first, last + 1, step)]


def _curl_glob(word: str) -> list[str] | None:
    """What curl's own globbing makes of ``word`` (``{a,b}`` alternatives, ``[1-3]`` and ``[a-c]`` ranges; ``-g``
    turns it off): each spelling, or None for more than _MAX_ALTERNATIVES. ``{}`` and a bracket that is no
    range are text."""
    out = [""]
    for part in re.split(r"(\{[^{}]+\}|\[[^\[\]]*\])", word):
        choices: list[str] | None = [part]
        if part.startswith("{") and part.endswith("}") and len(part) > 2:
            choices = part[1:-1].split(",")
        elif (m := _CURL_RANGE.fullmatch(part)) is not None:
            choices = _curl_range(m)
        if choices is None:
            return None
        out = [p + c for p in out for c in choices]
        if len(out) > _MAX_ALTERNATIVES:
            return None
    return out


def _file_url_path(url: str, file_default: bool) -> str | None:
    """The file a ``file://`` URL reads: its path percent-decoded, without ``?query`` or ``#fragment``. None for
    any other URL."""
    m = _FILE_URL.fullmatch(url)
    if m is None and not (file_default and "://" not in url):
        return None
    rest = m[1] if m is not None else url
    if rest.startswith("//"):
        host, slash, path = rest[2:].partition("/")
        # `file://localhost/x` is /x. Any other "host" is a word the shell fills in (`file://$PWD/x`): the path.
        rest = slash + path if host.lower() in ("", "localhost", "127.0.0.1") else rest[2:]
    return unquote(re.split(r"[?#]", rest, maxsplit=1)[0]) or None


def _glob_folder(path: str, out: OtherReads) -> None:
    """A path with more spellings than are judged: every file under the folder its text before the first ``{``
    or ``[`` names (``knowledge-base/{…}.md`` is any file in ``knowledge-base``), and the spellings unjudged."""
    prefix = re.split(r"[{\[]", path, maxsplit=1)[0]
    folder = (prefix.rsplit("/", 1)[0] or "/") if "/" in prefix else "."
    out.reads.append((folder, COVERS))
    out.built = True


def _curl_url(url: str, file_default: bool, out: OtherReads) -> None:
    """A URL that reads a file, once curl's globbing has spelled it: ``fil{e}://x``, ``[f-f]ile://x`` and
    ``{file://x,https://y}`` are ``file://x``. ``-g`` turns the globbing off, but only up to the next ``--next``
    (or ``--no-globoff``), so the URL is judged both as written and as globbed."""
    url = _plain(url)
    spellings = _curl_glob(url)
    if spellings is None:
        # More spellings than are judged. A URL whose scheme is written out and isn't `file` reads none.
        scheme = url.split("://", 1)[0] if "://" in url else None
        plain_scheme = scheme is not None and re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*", scheme) is not None
        path = _file_url_path(re.split(r"[{\[]", url, maxsplit=1)[0], file_default) if plain_scheme else None
        if path is not None:  # `file:///notes/{…}`: the files under the folder written out
            _glob_folder(path, out)
        elif scheme is None:
            out.built = out.built or file_default or url.lower().startswith("file:")
        elif not plain_scheme or scheme.lower() == "file":
            out.built = True
        spellings = []
    for spelling in dict.fromkeys([url, *spellings]):
        path = _file_url_path(spelling, file_default)
        if path is not None:
            out.literal.append(path)


def _curl_form(value: str, out: OtherReads) -> None:
    """``-F name=@file`` uploads it and ``name=<file`` sends its text: ``@a,b`` is several files, and
    ``;type=…`` after a name is not part of it. ``;headers=@file`` reads a file whatever the content is."""
    _name, _eq, content = value.partition("=")
    for m in _CURL_FORM_HEADERS.finditer(content):
        _file(out, re.sub(r"\\(.)", r"\1", m[1]) if m[1] is not None else m[2].strip())
    if content[:1] not in ("@", "<"):
        return
    for m in _CURL_FORM_FILE.finditer(content[1:]):
        _file(out, re.sub(r"\\(.)", r"\1", m[1]) if m[1] is not None else m[2])


def _curl_function(text: str, function: str) -> str | None:
    """What one of curl's ``{{name:function}}`` functions makes of ``text``; None for one it doesn't know."""
    if function == "trim":
        return text.strip()
    if function == "json":
        return json.dumps(text)[1:-1]
    if function == "url":
        return quote(text, safe="-._~")
    if function == "b64":
        return base64.b64encode(text.encode()).decode()
    if function == "64dec":
        try:
            return base64.b64decode(text.encode(), validate=True).decode()
        except (ValueError, UnicodeDecodeError):
            return "[64dec-fail]"
    return None


def _curl_expanded(value: str, variables: dict[str, str | None]) -> str | None:
    """An ``--expand-*`` value with its ``{{name}}`` filled in, quoted or not, and its functions applied
    (``{{name:trim:json}}``); None when one is a variable curl takes from a file or the environment, a function
    it has no model of, or a name never set."""
    plain = _plain(value)
    parts: list[str] = []
    last = 0
    for m in _CURL_EXPANDS.finditer(plain):
        text = variables.get(m[1])
        for function in (f.strip() for f in m[2].split(":")[1:]):
            text = _curl_function(text, function) if text is not None else None
        if text is None:
            return None
        parts += [value[last : m.start()], text]
        last = m.end()
    return "".join([*parts, value[last:]])


def _curl(args: list[str]) -> OtherReads:
    opts, plain = _getopt(_spelled_out(args, _CURL_LONGS, _CURL_KNOWN), _CURL_VALUES)
    out = OtherReads()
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
            m = _plainly(_CURL_VARIABLE, value)
            if m is not None:
                text, from_env = value[m.start(3) :], _plain(value).startswith("%")
                if m[2] == "@":  # `%name@file` too: curl reads the file when the environment has no such name
                    _file(out, text)
                variables[m[1]] = text if m[2] == "=" and not from_env else None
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
            word = _plain(value)
            if word in ("-", ".", ""):  # `.` is stdin too
                continue
            _file(out, value)  # as written: under `-g`, which lasts only to the next `--next`
            if re.search(r"[{\[]", word):
                paths = _curl_glob(word)
                if paths is None:
                    _glob_folder(word, out)
                out.literal += [p for p in paths or [] if p not in ("", "-", word)]
        elif flag == "--config":
            if _plain(value) not in _STDIN_FILES:  # stdin's text is the gate's to find (fed_reads)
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
        _curl_url(url, file_default, out)
    return out


def _curl_config_args(text: str) -> list[str]:
    """A curl config file's lines as the options they stand for: ``upload-file = "x"``, ``-T x``, ``--data @x``."""
    args: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        m = re.match(r"(-{0,2})([^\s=:]+)\s*[=:]?\s*(.*)", line, re.S)
        if not line or line.startswith("#") or m is None:
            continue
        value = m[3].strip()
        if value.startswith('"'):
            quoted = re.match(r'"((?:[^"\\]|\\.)*)"', value)
            value = re.sub(r"\\(.)", r"\1", quoted[1]) if quoted is not None else value[1:]
        args.append((m[1] or "--") + m[2])
        if value:
            args.append(value)
    return args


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


# ----- sftp, socat, ncat, nc -------------------------------------------------------------------------------

_SFTP_VALUES = {"-B", "-b", "-c", "-D", "-F", "-i", "-J", "-l", "-o", "-P", "-R", "-S", "-s", "-X"}
_STDIN_FILES = ("-", "/dev/stdin", "/dev/fd/0")
_SOCAT_FILE = {"FILE", "OPEN", "GOPEN", "PIPE", "CREATE", "CREAT"}
_SOCAT_RUNS = {"EXEC", "SYSTEM", "SHELL"}
_NCAT_RUNS = ("--exec", "--sh-exec", "--lua-exec")
_NCAT_VALUES = {"-e", "--exec", "-c", "--sh-exec", "--lua-exec", "-p", "--source-port", "-s", "--source", "-w",
                "--wait", "-i", "--idle-timeout", "-m", "--max-conns", "-g", "-G", "-o", "--output", "-x",
                "--hex-dump", "--proxy", "--proxy-type", "--proxy-auth", "--proxy-dns", "--ssl-cert", "--ssl-key",
                "--ssl-trustfile", "--ssl-ciphers", "--ssl-servername", "--ssl-alpn", "--allow", "--allowfile",
                "--deny", "--denyfile", "-d", "--delay", "-P", "-T"}  # fmt: skip
_PROXY_COMMAND = re.compile(r"\s*proxycommand\s*[= ]\s*(.*)", re.I | re.S)


def _sftp(args: list[str]) -> OtherReads:
    """Its batch file (``-b``), whose ``put``s aren't in the command, and the command ``-o ProxyCommand=`` runs.
    A session's own commands come from stdin: :func:`fed_reads`."""
    opts, _plain_words = _getopt(args, _SFTP_VALUES)
    out = OtherReads()
    for value in _values(opts, "-b"):
        if value not in _STDIN_FILES:
            _file(out, value)
            out.built = True
    for value in _values(opts, "-o"):
        m = _PROXY_COMMAND.fullmatch(value)
        if m is not None:
            out.programs.append(m[1])
    return out


def _sftp_session(args: list[str]) -> bool:
    """Whether ``sftp args`` takes its commands from stdin: ``-b -``; else no batch file and one destination
    (a host, a ``host:folder``, an ``sftp://`` URI). ``host:path`` alone may name a folder to start in or a
    file to fetch, which only the server knows, so it counts as a session; ``host:path local`` fetches."""
    opts, plain = _getopt(args, _SFTP_VALUES)
    batches = _values(opts, "-b")
    if batches:
        return any(value in _STDIN_FILES for value in batches)
    return len(plain) == 1


def _sftp_batch(text: str) -> OtherReads:
    """The local files an sftp session's commands upload (``put``, ``mput``, ``reput``; from the folder ``lcd``
    moved to; ``-r`` a whole folder) and the shell commands its ``!`` lines run."""
    out = OtherReads()
    local = ""
    for line in text.splitlines():
        line = line.strip().lstrip("-@")  # `-put x`: go on if it fails
        if line.startswith("!"):
            out.programs.append(line[1:])
            continue
        try:
            words = shlex.split(line)
        except ValueError:
            words = line.split()
        command = words[0].lower() if words else ""
        operands = [w for w in words[1:] if not w.startswith("-")]
        if command == "lcd" and operands:
            local = posixpath.join(local, operands[0])
        elif command in ("put", "mput", "reput") and operands and operands[0] != "-":
            path = posixpath.join(local, operands[0])
            recursive = any(re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*", w) for w in words[1:])
            out.reads.append((path, COVERS) if recursive else (path, FILE))
    return out


def _socat(args: list[str]) -> OtherReads:
    out = OtherReads()
    for word in (a for a in args if not a.startswith("-")):
        for address in word.split("!!"):  # `a!!b`: one address to read from, one to write to
            kind, colon, rest = address.partition(":")
            spec = (rest if colon else address).split(",", 1)[0]
            if colon and kind.upper() in _SOCAT_RUNS:
                out.programs.append(spec)
            elif (colon and kind.upper() in _SOCAT_FILE) or (not colon and "/" in spec):
                _file(out, spec)
    return out


def _ncat(args: list[str]) -> OtherReads:
    opts, _plain_words = _getopt(_spelled_out(args, _NCAT_RUNS, _NCAT_VALUES), _NCAT_VALUES)
    out = OtherReads(programs=_values(opts, "-e", "--exec", "-c", "--sh-exec"))
    for value in _values(opts, "--lua-exec"):
        _file(out, value)
        out.built = True
    return out


def _nc(args: list[str]) -> OtherReads:
    """``nc -e CMD`` and ``-c 'CMD …'`` (netcat-traditional, GNU netcat, ncat installed as nc) run a command.
    macOS's ``nc -c`` takes no value, so only a ``-c`` word with a space in it is a command."""
    out = OtherReads()
    for flag, value in zip(args, args[1:], strict=False):
        if flag == "-e" or (flag == "-c" and re.search(r"\s", value)):
            out.programs.append(value)
    return out


# ----- gh --------------------------------------------------------------------------------------------------

_GH_API_VALUES = {"-F", "--field", "-f", "--raw-field", "--input", "-H", "--header", "-X", "--method", "-q", "--jq",
                  "-t", "--template", "--hostname", "--cache", "-p", "--preview"}  # fmt: skip
_GH_GIST_VALUES = {"-d", "--desc", "-f", "--filename", "-a", "--add", "-r", "--remove"}
_GH_RELEASE_VALUES = {"-n", "--notes", "-F", "--notes-file", "-t", "--title", "--target", "-R", "--repo",
                      "--discussion-category", "--notes-start-tag", "--generate-notes-from"}  # fmt: skip
# The options of an issue, a pull request, a release, a variable or a workflow run that take a value: none
# swallows the word after it unless it does (`pr create -f` is --fill), and `-Fnote` is `-F note`.
_GH_VALUES = {"-F", "--body-file", "--notes-file", "--field", "--raw-field", "--env-file", "-t", "--title",
              "-b", "--body", "-a", "--assignee", "-l", "--label", "-m", "--milestone", "-p", "--project", "-R",
              "--repo", "-B", "--base", "-H", "--head", "-T", "--template", "-r", "--reviewer", "-n", "--notes",
              "--tag", "--ref", "--env", "-o", "--org", "-v", "--visibility", "--repos", "-c", "--codespace",
              "--app", "-u", "--user"}  # fmt: skip


def _gh_flat_files(args: list[str], shorts: str, longs: tuple[str, ...]) -> list[str]:
    """The words after every literal file option, whatever came before it. Which short options take a value
    differs by subcommand (``pr review -c`` is --comment, ``pr merge -m`` is --merge), so a switch the parser
    took for a value option must not hide the ``-F`` after it: ``-F x``, ``-Fx``, ``-cF x``, ``--body-file x``
    and ``--body-file=x`` are all judged. No word is skipped as some option's value: which one eats the next word
    is the subcommand's to say (`pr merge --subject -b -F x` posts x), so a body or title that is the word ``-F``
    followed by a note's name is judged too, which is harmless."""
    found: list[str] = []
    for i, word in enumerate(args):
        following = args[i + 1] if i + 1 < len(args) else None
        name, eq, value = word.partition("=")
        if word.startswith("--"):
            if name in longs:
                if eq:
                    found.append(value)
                elif following is not None:
                    found.append(following)
            continue
        if not word.startswith("-") or word == "-":
            continue
        at = next((k for k, c in enumerate(word[1:], 1) if c in shorts), None)
        if at is None:
            continue
        if word[at + 1 :]:
            found.append(word[at + 1 :])
        elif following is not None:
            found.append(following)
    return found


def _gh(args: list[str]) -> OtherReads:
    """The files gh posts: ``gist create FILE…``, ``api --input FILE`` and ``-F/-f key=@FILE``, ``release
    create|upload TAG FILE…``, and ``-F``/``--body-file``/``--notes-file FILE`` on an issue, a pull request, a
    release or a variable (``secret``/``variable set -f FILE`` too)."""
    _opts, lead = _getopt(args, {"-R", "--repo"})
    group = tuple(w.lower() for w in lead[:2])
    out = OtherReads()
    if group[:1] == ("api",):
        opts, _plain_words = _getopt(args, _GH_API_VALUES)
        for value in _values(opts, "--input"):
            _file(out, value)
        for value in _values(opts, "-F", "--field", "-f", "--raw-field"):
            _key, _eq, content = value.partition("=")
            if content.startswith("@"):
                _file(out, content[1:])
    elif group in (("gist", "create"), ("gist", "edit")):
        opts, plain = _getopt(args, _GH_GIST_VALUES)
        for word in [*plain[2 if group[1] == "create" else 3 :], *_values(opts, "-a", "--add")]:
            _file(out, word)
    elif group in (("release", "create"), ("release", "upload")):
        opts, plain = _getopt(args, _GH_RELEASE_VALUES)
        for word in [*_values(opts, "-F", "--notes-file"), *(w.split("#", 1)[0] for w in plain[3:])]:
            _file(out, word)
    elif group in (("ssh-key", "add"), ("gpg-key", "add")):
        _opts, plain = _getopt(args, {"-t", "--title", "--type"})
        for word in plain[2:3]:
            _file(out, word)
    elif group == ("codespace", "cp"):
        _opts, plain = _getopt(args, _GH_VALUES)
        if len(plain) > 3 and plain[-1].startswith("remote:"):  # local sources, then a remote destination
            for word in plain[2:-1]:
                if not word.startswith("remote:"):
                    _file(out, word)
    else:
        setting = group[1:] == ("set",)  # `secret set -f FILE`; elsewhere `-f` is a switch (`pr create -f`)
        opts, _plain_words = _getopt(args, _GH_VALUES | ({"-f"} if setting else set()))
        if group == ("workflow", "run"):  # `-F key=@file` reads it, as `api -F` does; `-f` is raw
            for value in _values(opts, "-F", "--field"):
                _key, _eq, content = value.partition("=")
                if content.startswith("@"):
                    _file(out, content[1:])
            return out
        files: tuple[str, ...] = ("-F", "--body-file", "--notes-file")
        shorts = "F"
        longs: tuple[str, ...] = ("--body-file", "--notes-file")
        if setting:
            files += ("-f", "--env-file")
            shorts, longs = "Ff", (*longs, "--env-file")
        if group == ("pr", "create"):  # `-T FILE`: the template file it starts the body from
            files += ("-T", "--template")
            shorts, longs = shorts + "T", (*longs, "--template")
        for value in dict.fromkeys([*_values(opts, *files), *_gh_flat_files(args, shorts, longs)]):
            _file(out, value)
    return out


# ----- what serves or sends without being a sender ---------------------------------------------------------


def _python_module(args: list[str]) -> tuple[str, list[str]] | None:
    """The module ``python args`` runs and the words it gets (``-m mod``, ``-mmod``, ``-um mod``); None when it
    runs a script or ``-c`` text first."""
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "-" or a == "--" or not a.startswith("-"):
            return None
        if a.startswith("--"):
            i += a in ("--check-hash-based-pycs",)  # the one long option with a value
            continue
        for j, ch in enumerate(a[1:], 1):
            if ch == "c":
                return None
            if ch in "mWX":
                value = a[j + 1 :]
                if not value and i < len(args):
                    value, i = args[i], i + 1
                if ch == "m":
                    return value, args[i:]
                break
    return None


def http_server(args: list[str]) -> OtherReads | None:
    """``python -m http.server`` serves every file under the folder it runs in, or the one ``-d`` names
    (``--help`` serves nothing)."""
    module = _python_module(args)
    if module is None or module[0] not in ("http.server", "SimpleHTTPServer"):
        return None
    opts, _plain_words = _getopt(module[1], {"-d", "--directory", "-b", "--bind", "-p", "--protocol"})
    if any(f in ("-h", "--help") for f, _ in opts):
        return None
    folder = next(iter(_values(opts, "-d", "--directory")), ".")
    return OtherReads(reads=[(folder, COVERS)])


_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
_FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}


def _as_command(words: list[str]) -> str:
    """``words`` as a command line the shell reads the same way: each in double quotes, a quoted ``$`` or
    backtick escaped, one the shell fills in left bare."""
    out = []
    for word in words:
        text = _plain(word).replace("\\", "\\\\").replace('"', '\\"')
        out.append('"' + text.replace("\ue005", "\\$").replace("\ue006", "\\`") + '"')
    return " ".join(out)


def find_exec(args: list[str]) -> OtherReads | None:
    """The commands ``find … -exec`` runs that send a file (a sender, or a shell whose ``-c`` text names one):
    each is a command of its own, with ``{}`` a file find found (its roots are the reader's to judge). A sender
    behind a prefix program (``-exec env curl …``, ``-exec timeout 5 curl …``) counts too."""
    from scout.kb import raw_read

    programs: list[str] = []
    i = 0
    while i < len(args):
        if args[i] not in _FIND_EXEC:
            i += 1
            continue
        # A quoted `'\\;'`, and a `+` not after `{}`, may end the command or be its argument: judged as both.
        soonest = next((j for j in range(i + 1, len(args)) if _plain(args[j]) in (";", "\\;", "+")), len(args))
        end = i + 1
        while end < len(args) and args[end] != ";" and not (args[end] == "+" and _plain(args[end - 1]) == "{}"):
            end += 1
        for command in dict.fromkeys((tuple(args[i + 1 : end]), tuple(args[i + 1 : soonest]))):
            name = _plain(command[0]).rsplit("/", 1)[-1].lower() if command else ""
            run = raw_read._strip(list(command)).words  # past `env`, `timeout 5`, `xargs`, `nice`…
            names = {name, raw_read._command_name(_plain(run[0])) if run else ""}
            text = " ".join(_plain(w) for w in [*command[1:], *run])
            if names & SENDERS or (names & _SHELLS and re.search(rf"\b(?:{'|'.join(sorted(SENDERS))})\b", text)):
                programs.append(_as_command(list(command)))
        i = soonest + 1
    return OtherReads(programs=programs) if programs else None


# ----- the table -------------------------------------------------------------------------------------------

_JUDGES = {
    "curl": _curl,
    "curlie": _curl,
    "wget": _wget,
    "wget2": _wget,
    "http": _httpie,
    "https": _httpie,
    "xh": _httpie,
    "xhs": _httpie,
    "sftp": _sftp,
    "socat": _socat,
    "ncat": _ncat,
    "nc": _nc,
    "netcat": _nc,
    "gh": _gh,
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


def takes_stdin_commands(name: str, args: list[str]) -> bool:
    """Whether the sender reads what to send from its stdin: ``curl -K -`` (a config file), an sftp session."""
    if name in ("curl", "curlie"):
        opts, _plain_words = _getopt(_spelled_out(args, _CURL_LONGS, _CURL_KNOWN), _CURL_VALUES)
        return any(_plain(v) in _STDIN_FILES for v in _values(opts, "-K", "--config"))
    return name == "sftp" and _sftp_session(args)


def fed_reads(name: str, args: list[str], text: str) -> OtherReads | None:
    """What the sender reads once ``text`` is on its stdin (:func:`takes_stdin_commands`): the options of a curl
    config (``upload-file = x``), the ``put``s of an sftp session."""
    if not takes_stdin_commands(name, args):
        return None
    return _sftp_batch(text) if name == "sftp" else _curl(_curl_config_args(text))
