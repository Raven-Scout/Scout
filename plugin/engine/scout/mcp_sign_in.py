"""Signing in to ``scoutctl mcp serve`` with a hosted provider: whose access token is this?

The MCP server is an OAuth resource server and nothing more. The provider (``sign_in`` in the accounts file) does the
login, client registration, consent and tokens; Scout says where it is (:meth:`SignIn.metadata`), checks the access
tokens it issues (:class:`Verifier`) and names the person as ``(issuer, subject)``. Which vault that person reads, if
any, is the accounts file's to say (:mod:`scout.mcp_accounts`). Email addresses and names are never read.

A token counts only when its signature, algorithm, issuer, audience (this server's ``resource``), expiry and
not-before all check out. The provider's keys come only from the configured ``jwks_uri``, never from an address in a
token, at most one request per :data:`ASK_GAP_S` whatever arrives, and no key means no entry.

Needs ``scout-engine[sign-in]`` (PyJWT and cryptography). They are imported only here, only when an accounts file has
``sign_in``. Design: ``docs/superpowers/specs/2026-12-22-hosted-sign-in-design.md``.
"""

from __future__ import annotations

import contextlib
import json
import math
import queue
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPSConnection
from typing import TYPE_CHECKING, Any, TypeGuard
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from jwt import PyJWK

WELL_KNOWN = "/.well-known/oauth-protected-resource"
ENDPOINT = "/mcp"
# What `algorithms` may name: signatures made with a private key. Never `none`, never a shared secret (HMAC).
ALGORITHMS = (
    "RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA",
)  # fmt: skip
_CURVES = {"P-256": "ES256", "P-384": "ES384", "P-521": "ES512"}
MIN_RSA_BITS = 2048
MAX_TOKEN = 16 * 1024
MAX_KID = 256
# How far the provider's clock and this one may differ.
LEEWAY_S = 30
# The provider's keys: asked for again when this old, or for a key id Scout doesn't hold...
REFRESH_S = 15 * 60.0
# ...but never more often than this, whatever tokens arrive...
ASK_GAP_S = 30.0
# ...and no longer used at this age when the provider can't be reached.
KEEP_S = 60 * 60.0
# One fetch: each connect and read, all of it, and its size. Another request waits for it no longer than WAIT_S.
READ_S = 5.0
FETCH_S = 10.0
MAX_KEYS_BYTES = 64 * 1024
WAIT_S = 10.0
# A reason for refusing tokens is logged once per this long, so a scanner can't fill the log.
NOTE_S = 600.0

_KEYS = frozenset({"issuer", "resource", "jwks_uri", "algorithms", "name"})
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_URL = re.compile(rf"https://({_LABEL}(?:\.{_LABEL})*)(?::([1-9][0-9]{{0,4}}))?(?:/[A-Za-z0-9._~%/-]*)?")
MIN_PYJWT = (2, 15)
_SUBJECT = re.compile(r"[!-~]{1,255}")
_NAME = re.compile(r"[ -~]{1,80}")
_TYPES = ("jwt", "at+jwt", "application/at+jwt")


class SignInError(ValueError):
    """A ``sign_in`` block that can't be served."""


class FetchFailed(Exception):
    """The provider's keys couldn't be fetched. The message is one of a few fixed phrases, never the answer's text."""


class KeysUnavailable(Exception):
    """No token can be checked now: the provider's keys aren't here and can't be fetched."""


class _Refused(Exception):
    """Why a token doesn't count: a fixed phrase for the log, never anything from the token."""


@dataclass(frozen=True)
class SignIn:
    """The ``sign_in`` block: the provider, and this server as the provider and its clients know it."""

    issuer: str
    resource: str
    jwks_uri: str
    algorithms: tuple[str, ...]
    name: str

    @property
    def _path(self) -> str:
        return WELL_KNOWN + "/" + self.resource.split("/", 3)[3]

    @property
    def routes(self) -> tuple[str, str]:
        """Where this server answers with :meth:`metadata`: the path-specific address, and the root one."""
        return (self._path, WELL_KNOWN)

    @property
    def metadata_url(self) -> str:
        """The metadata's public address: from the configuration, never from a request's Host header."""
        return "/".join(self.resource.split("/", 3)[:3]) + self._path

    def metadata(self) -> dict[str, Any]:
        """The protected resource metadata (RFC 9728) a client reads to find the provider."""
        return {
            "resource": self.resource,
            "authorization_servers": [self.issuer],
            "bearer_methods_supported": ["header"],
            "resource_name": self.name,
        }

    def challenge(self, given: bool) -> str:
        """The ``WWW-Authenticate`` of a 401: where to sign in, and whether a token was ``given`` and refused."""
        error = 'error="invalid_token", ' if given else ""
        return f'Bearer realm="scout", {error}resource_metadata="{self.metadata_url}"'


def _https(raw: Mapping[str, Any], key: str, source: str) -> str:
    value = raw.get(key)
    url = _URL.fullmatch(value) if isinstance(value, str) else None
    if url is None or len(url[1]) > 253 or url[2] == "443" or int(url[2] or 1) > 65535:
        raise SignInError(
            f"{source}: sign_in {key} must be a plain https URL (lower-case host, no port 443, user, query or fragment)"
        )
    return url[0]


def _library() -> bool:
    """Whether the token library is here and new enough: found out at startup, not at someone's first sign-in."""
    try:
        import cryptography  # noqa: F401
        import jwt
        from jwt import PyJWK, PyJWS  # noqa: F401
    except ImportError:
        return False
    version = re.match(r"(\d+)\.(\d+)", jwt.__version__)
    return version is not None and (int(version[1]), int(version[2])) >= MIN_PYJWT


def parse_sign_in(raw: Any, source: str) -> SignIn:
    """Load and check a ``sign_in`` block. ``SignInError`` on any problem, a missing token library included."""
    if not isinstance(raw, dict):
        raise SignInError(f"{source}: sign_in must be a mapping")
    unknown = sorted(str(k) for k in set(raw) - _KEYS)
    if unknown:
        raise SignInError(f"{source}: sign_in: unknown {', '.join(unknown)}")
    issuer, resource, jwks_uri = (_https(raw, key, source) for key in ("issuer", "resource", "jwks_uri"))
    if not ("/" + resource.removeprefix("https://").partition("/")[2]).endswith(ENDPOINT):
        raise SignInError(f"{source}: sign_in resource must end in {ENDPOINT}: it is the URL people enter")
    algorithms = raw.get("algorithms", ["RS256"])
    if not isinstance(algorithms, list) or not algorithms or any(a not in ALGORITHMS for a in algorithms):
        raise SignInError(f"{source}: sign_in algorithms must list one or more of {', '.join(ALGORITHMS)}")
    name = raw.get("name", "Scout")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise SignInError(f"{source}: sign_in name must be a short line of plain text")
    if not _library():
        raise SignInError(
            f"{source}: sign_in needs PyJWT {MIN_PYJWT[0]}.{MIN_PYJWT[1]} or later, with cryptography: "
            "install scout-engine[sign-in]"
        )
    return SignIn(issuer, resource, jwks_uri, tuple(algorithms), name)


# ----- the provider's keys ----------------------------------------------------------------------------------------


def fetch_keys(url: str) -> bytes:
    """What the provider's key address answers: one GET, no redirect, no proxy, within the limits above.

    It runs on its own thread, so that :data:`FETCH_S` covers all of it: the name lookup, the TLS handshake and the
    headers as well as the body. ``FetchFailed`` on any problem."""
    parts = urlsplit(url)
    connect = HTTPSConnection if parts.scheme == "https" else HTTPConnection
    out: queue.SimpleQueue[bytes | FetchFailed] = queue.SimpleQueue()

    def get() -> None:
        try:
            out.put(_get(conn, parts.path or "/"))
        except FetchFailed as e:
            out.put(e)
        except Exception as e:  # a name that can't be looked up, a refused certificate, an answer that isn't HTTP...
            out.put(FetchFailed(f"no answer: {type(e).__name__}"))
        finally:
            conn.close()

    try:
        conn = connect(parts.netloc, timeout=READ_S)
        threading.Thread(target=get, name="sign-in-keys", daemon=True).start()
    except Exception as e:  # no thread to be had, or no certificates to check with
        raise FetchFailed(f"it couldn't be asked: {type(e).__name__}") from None
    try:
        got = out.get(timeout=FETCH_S)
    except queue.Empty:
        with contextlib.suppress(OSError, AttributeError):  # not connected yet, or gone already
            conn.sock.shutdown(socket.SHUT_RDWR)  # ends the thread's read
        raise FetchFailed("it took too long") from None
    if isinstance(got, FetchFailed):
        raise got
    return got


def _get(conn: HTTPConnection, path: str) -> bytes:
    conn.request("GET", path, headers={"Accept": "application/json", "User-Agent": "scout-mcp"})
    answer = conn.getresponse()
    if answer.status != 200:
        raise FetchFailed(f"HTTP {answer.status}")
    body = answer.read(MAX_KEYS_BYTES + 1)
    if len(body) > MAX_KEYS_BYTES:
        raise FetchFailed("the answer is too large")
    return body


def _algorithm(jwk: Mapping[str, Any], allowed: tuple[str, ...]) -> str | None:
    """The one algorithm ``jwk`` is for: the one it names, else the first allowed one its type fits."""
    kty, crv = jwk.get("kty"), jwk.get("crv")
    if kty == "RSA":
        fits = [a for a in allowed if a[:2] in ("RS", "PS")]
    elif kty == "EC":
        fits = [a for a in allowed if a == _CURVES.get(str(crv))]
    elif kty == "OKP" and crv == "Ed25519":
        fits = [a for a in allowed if a == "EdDSA"]
    else:
        fits = []
    if "alg" in jwk:
        fits = [a for a in fits if a == jwk["alg"]]
    return fits[0] if fits else None


def parse_keys(data: bytes, allowed: tuple[str, ...]) -> dict[str, PyJWK] | None:
    """The usable keys of a JWK set, by key id; None when ``data`` isn't a JWK set. A key for anything but checking
    signatures with an ``allowed`` algorithm is left out, and so are a private key, a short RSA key and one that
    doesn't load. When two have the same id, the first is used."""
    from jwt import PyJWK

    try:
        listed = json.loads(data)["keys"]
    except (ValueError, RecursionError, TypeError, KeyError):
        return None
    if not isinstance(listed, list):
        return None
    out: dict[str, PyJWK] = {}
    for jwk in listed:
        if not isinstance(jwk, dict) or "d" in jwk or jwk.get("use", "sig") != "sig":
            continue
        kid, ops = jwk.get("kid"), jwk.get("key_ops", ["verify"])
        if not isinstance(kid, str) or not kid or kid in out or not isinstance(ops, list) or "verify" not in ops:
            continue
        algorithm = _algorithm(jwk, allowed)
        if algorithm is None:
            continue
        try:
            key = PyJWK(jwk, algorithm)
        except Exception:  # whatever is wrong with it, it checks nothing
            continue
        if jwk["kty"] == "RSA" and key.key.key_size < MIN_RSA_BITS:
            continue
        out[kid] = key
    return out


class Keys:
    """The provider's keys, held. A key that is here never waits for a fetch; one that isn't makes at most one
    request per :data:`ASK_GAP_S`, for however many tokens and threads."""

    def __init__(
        self, sign_in: SignIn, fetch: Callable[[str], bytes], ticks: Callable[[], float], log: Callable[[str], None]
    ) -> None:
        self.sign_in = sign_in
        self.fetch = fetch
        self.ticks = ticks
        self.log = log
        self.lock = threading.Lock()  # held while fetching
        self._asks = 0  # how many fetches have begun
        # The keys, when they came and which fetch brought them: replaced whole, so read without the lock.
        self._held: tuple[dict[str, PyJWK], float, int] = ({}, 0.0, 0)
        self._next_ask = -math.inf
        self._failed = ""  # why the last fetch failed
        self._logged: set[str] | None = None  # the key ids last logged

    def get(self, kid: str) -> PyJWK | None:
        """The key ``kid``, or None when the provider, asked since this call began, publishes no such key.
        ``KeysUnavailable`` when that can't be told: the fetch failed, or began before this call, or it is too soon to
        ask again, and the key may be a new one."""
        begun = self._asks
        keys, since, _fetch = held = self._held
        age = self.ticks() - since
        if kid in keys and age < REFRESH_S:
            return keys[kid]
        here = kid in keys and age < KEEP_S
        if self.lock.acquire(blocking=False) if here else self.lock.acquire(timeout=WAIT_S):
            try:
                if self._held is held and self.ticks() >= self._next_ask:
                    self._ask()
            finally:
                self.lock.release()
        elif not here:
            raise KeysUnavailable
        keys, since, fetch = self._held
        if kid in keys and self.ticks() - since < KEEP_S:
            return keys[kid]
        if fetch <= begun:
            raise KeysUnavailable
        return None

    def _ask(self) -> None:
        self._asks += 1
        try:
            keys = parse_keys(self.fetch(self.sign_in.jwks_uri), self.sign_in.algorithms)
            if keys is None:
                raise FetchFailed("the answer isn't a key set")
        except FetchFailed as e:
            if str(e) != self._failed:  # once each time that changes, not once per request
                self.log(f"sign-in keys can't be fetched ({e})")
            self._failed = str(e)
        else:  # what the provider publishes now and nothing else: a set with no usable key withdraws them all
            self._held = (keys, self.ticks(), self._asks)
            if self._failed or self._logged != set(keys):
                self.log(f"sign-in keys fetched: {len(keys)} usable")
            self._failed, self._logged = "", set(keys)
        finally:
            self._next_ask = self.ticks() + ASK_GAP_S


# ----- one token --------------------------------------------------------------------------------------------------


def _time(value: Any) -> float | None:
    """A claim's time, or None when it isn't usable. JSON as Python reads it has NaN and Infinity, which no comparison
    catches, and integers too large for a float."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not abs(value) < 1e15:
        return None
    return float(value)


def _claims_in(body: bytes) -> dict[str, Any] | None:
    """The claims a token's body holds, or None."""
    try:
        claims = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return claims if isinstance(claims, dict) else None


class Verifier:
    """Checks one provider's access tokens for one resource. Safe to share between threads."""

    def __init__(
        self,
        sign_in: SignIn,
        *,
        fetch: Callable[[str], bytes] = fetch_keys,
        clock: Callable[[], float] = time.time,
        ticks: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = lambda _line: None,
    ) -> None:
        self.sign_in = sign_in
        self.clock = clock
        self.ticks = ticks
        self.log = log
        self.keys = Keys(sign_in, fetch, ticks, log)
        self._noted: dict[str, float] = {}

    def person(self, token: str) -> tuple[str, str] | None:
        """``(issuer, subject)`` of the person ``token`` was issued to, or None when it doesn't count here.
        ``KeysUnavailable`` when it can't be checked."""
        from jwt.exceptions import PyJWTError

        if len(token) > MAX_TOKEN or token.count(".") != 2 or not token.isascii():
            return None  # not an access token at all: a mistyped Scout token, say
        try:
            return self.sign_in.issuer, self._subject(self._claims(token))
        except PyJWTError:
            return None  # not one either: its three parts don't decode
        except _Refused as e:
            self._note(str(e))
            return None

    def _note(self, why: str) -> None:
        now = self.ticks()
        if now - self._noted.get(why, -math.inf) >= NOTE_S:
            self._noted[why] = now
            self.log(f"access token refused: {why}")

    def _claims(self, token: str) -> dict[str, Any]:
        """The claims of a token this provider signed. Before the signature is checked, only ``alg``, ``typ``, ``kid``
        and ``exp`` are read: none says where a key comes from, and an ``exp`` that has passed can only refuse."""
        import jwt
        from jwt.exceptions import InvalidTokenError

        unchecked = jwt.PyJWS().decode_complete(token, options={"verify_signature": False})
        header = unchecked["header"]
        if header.get("alg") not in self.sign_in.algorithms:
            raise _Refused("its algorithm isn't in sign_in's algorithms")
        typ = header.get("typ", "JWT")
        if not isinstance(typ, str) or typ.lower() not in _TYPES or "crit" in header or "b64" in header:
            raise _Refused("it is not an access token")
        kid = header.get("kid")
        if not isinstance(kid, str) or not 0 < len(kid) <= MAX_KID:
            raise _Refused("it names no key")
        if self._expired(_claims_in(unchecked["payload"]) or {}):  # so no key is asked for, and it is never a 503
            raise _Refused("it has expired")
        key = self.keys.get(kid)
        if key is None:
            raise _Refused("it names a key the provider doesn't publish")
        try:  # the key is bound to one algorithm, whatever the header says
            body = jwt.PyJWS().decode(token, key, algorithms=[key.algorithm_name])
        except InvalidTokenError:
            raise _Refused("its signature doesn't verify") from None
        claims = _claims_in(body)
        if claims is None:
            raise _Refused("it holds no claims")
        return claims

    def _expired(self, claims: Mapping[str, Any]) -> bool:
        expires = _time(claims.get("exp"))
        return expires is not None and self.clock() >= expires + LEEWAY_S

    def _subject(self, claims: Mapping[str, Any]) -> str:
        """The person a signed token is about, once every claim says it is for this server, now."""
        if claims.get("iss") != self.sign_in.issuer:
            raise _Refused("its issuer isn't sign_in's")
        audience = claims.get("aud")
        if self.sign_in.resource not in (audience if isinstance(audience, list) else [audience]):
            raise _Refused("its audience isn't sign_in's resource (is it a resource indicator at the provider?)")
        if _time(claims.get("exp")) is None:
            raise _Refused("it has no usable expiry")
        if self._expired(claims):  # again: checking may have waited for the keys
            raise _Refused("it has expired")
        if "nbf" in claims:
            starts = _time(claims["nbf"])
            if starts is None or self.clock() < starts - LEEWAY_S:
                raise _Refused("it is not valid yet")
        if "act" in claims or claims.get("sub_profile") == "ai_agent":
            raise _Refused("it is another application's or an agent's, not a person's")
        subject = claims.get("sub")
        if not is_subject(subject):
            raise _Refused("its subject isn't an id")
        return subject


def is_subject(value: Any) -> TypeGuard[str]:
    """Whether ``value`` can be a person's id: printable ASCII with no spaces, so it can go in a log line."""
    return isinstance(value, str) and _SUBJECT.fullmatch(value) is not None


__all__ = [
    "ALGORITHMS",
    "FetchFailed",
    "Keys",
    "KeysUnavailable",
    "SignIn",
    "SignInError",
    "Verifier",
    "fetch_keys",
    "is_subject",
    "parse_keys",
    "parse_sign_in",
]
