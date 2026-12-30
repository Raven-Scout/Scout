"""``sign_in`` in an accounts file: people sign in with a hosted provider and read only their own account's vault.

The provider is :class:`Issuer`, in this process, with keys made as the tests run: nothing here reaches a network but
the fetcher's own tests, which use a server on 127.0.0.1. Time is passed in (:class:`Clock`), never waited for.

Design: ``docs/superpowers/specs/2026-12-22-hosted-sign-in-design.md``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import re
import signal
import socket
import subprocess
import sys
import threading
import types
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import jwt
import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from typer.testing import CliRunner

from scout import mcp_accounts as ma
from scout import mcp_server as ms
from scout import mcp_sign_in as si
from scout.cli import app
from scout.kb.ontology import clear_frontmatter_cache
from tests.unit.test_mcp_accounts import (
    DONT_LOAD,
    SPECS,
    accounts_doc,
    build_vault,
    make_clone,
    owned_by,
    token,
    write_accounts,
    write_one_that_doesnt_load,
)

runner = CliRunner()

ISSUER = "https://sign-in.example.com"
RESOURCE = "https://scout.example.com/mcp"
JWKS = "https://sign-in.example.com/oauth2/jwks"
METADATA = "https://scout.example.com/.well-known/oauth-protected-resource/mcp"
NOW = 1_800_000_000.0
PRIYA, SAM, STRANGER = "user_01PRIYA", "user_01SAM", "user_01STRANGER"
LIMIT_S = 300  # no test here may hang: far beyond what any of them needs on a busy machine


@pytest.fixture(autouse=True)
def time_limit() -> Iterator[None]:
    def stop(*_: Any) -> None:
        raise TimeoutError(f"still running after {LIMIT_S} s")

    before = signal.signal(signal.SIGALRM, stop)
    signal.alarm(LIMIT_S)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, before)


@dataclass
class Clock:
    now: float = NOW

    def __call__(self) -> float:
        return self.now


def make_key(alg: str) -> Any:
    if alg == "EdDSA":
        return ed25519.Ed25519PrivateKey.generate()
    if alg.startswith("ES"):
        curve = {"ES256": ec.SECP256R1, "ES384": ec.SECP384R1, "ES512": ec.SECP521R1}[alg]
        return ec.generate_private_key(curve())
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def public_jwk(key: Any, kid: str, alg: str | None) -> dict[str, Any]:
    made = jwt.algorithms.get_default_algorithms()[alg or "RS256"].to_jwk(key.public_key(), as_dict=True)
    return {**made, "kid": kid, "use": "sig", **({"alg": alg} if alg else {})}


def segment(value: Any) -> str:
    raw = value if isinstance(value, bytes) else json.dumps(value).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def sign(header: dict[str, Any], body: Any, key: Any, alg: str = "RS256") -> str:
    """A compact JWS with exactly this ``header``: PyJWT's own encoder refuses the bad ones these tests need."""
    signed = f"{segment({'alg': alg, **header})}.{segment(body)}"
    return f"{signed}.{segment(jwt.algorithms.get_default_algorithms()[alg].sign(signed.encode(), key))}"


@pytest.fixture(scope="module")
def rsa_keys() -> list[Any]:
    return [make_key("RS256") for _ in range(2)]


@dataclass
class Issuer:
    """A sign-in provider: its keys, what its key address answers, and the tokens it issues."""

    key: Any
    kid: str = "k1"
    alg: str = "RS256"
    published: list[dict[str, Any]] = field(default_factory=list)
    fetches: int = 0
    down: str = ""

    def __post_init__(self) -> None:
        self.published = [public_jwk(self.key, self.kid, self.alg)]

    def fetch(self, url: str) -> bytes:
        assert url == JWKS  # never an address a token named
        self.fetches += 1
        if self.down:
            raise si.FetchFailed(self.down)
        return json.dumps({"keys": self.published}).encode()

    def token(self, sub: Any = PRIYA, *, headers: dict[str, Any] | None = None, drop: str = "", **claims: Any) -> str:
        body = {"iss": ISSUER, "aud": RESOURCE, "sub": sub, "iat": NOW - 10, "exp": NOW + 300, **claims}
        body.pop(drop, None)
        head = {"kid": self.kid, "typ": "at+jwt", **(headers or {})}
        return sign({k: v for k, v in head.items() if v is not None}, body, self.key, self.alg)


@pytest.fixture
def issuer(rsa_keys: list[Any]) -> Issuer:
    return Issuer(rsa_keys[0])


def config(**changes: Any) -> dict[str, Any]:
    return {"issuer": ISSUER, "resource": RESOURCE, "jwks_uri": JWKS, **changes}


@dataclass
class Checker:
    issuer: Issuer
    wall: Clock
    ticks: Clock
    lines: list[str]
    verifier: si.Verifier

    def person(self, tok: str) -> tuple[str, str] | None:
        return self.verifier.person(tok)


def checker(issuer: Issuer, **changes: Any) -> Checker:
    wall, ticks, lines = Clock(), Clock(50.0), []  # type: ignore[var-annotated]
    parsed = si.parse_sign_in(config(**changes), "f")
    verifier = si.Verifier(parsed, fetch=issuer.fetch, clock=wall, ticks=ticks, log=lines.append)
    return Checker(issuer, wall, ticks, lines, verifier)


# ----- one token ------------------------------------------------------------------------------------------------


def test_a_good_token_names_its_person_by_issuer_and_subject(issuer: Issuer) -> None:
    c = checker(issuer)
    assert c.person(issuer.token()) == (ISSUER, PRIYA)
    assert c.person(issuer.token(aud=["https://other.example.com", RESOURCE])) == (ISSUER, PRIYA)
    for typ in ("JWT", "at+jwt", "AT+JWT", "application/at+jwt", None):  # AuthKit's older environments send none
        assert c.person(issuer.token(headers={"typ": typ})) == (ISSUER, PRIYA)
    assert issuer.fetches == 1 and c.lines == ["sign-in keys fetched: 1 usable"]


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"aud": "https://other.example.com/mcp"}, "audience"),  # the same provider's token for another resource
        ({"aud": RESOURCE + "/"}, "audience"),
        ({"aud": RESOURCE.upper()}, "audience"),
        ({"aud": ["https://other.example.com/mcp"]}, "audience"),
        ({"aud": []}, "audience"),
        ({"aud": {RESOURCE: 1}}, "audience"),
        ({"aud": None}, "audience"),
        ({"drop": "aud"}, "audience"),
        ({"iss": ISSUER + "/"}, "issuer"),
        ({"iss": "https://evil.example.com"}, "issuer"),
        ({"iss": [ISSUER]}, "issuer"),
        ({"drop": "iss"}, "issuer"),
        ({"exp": NOW - si.LEEWAY_S}, "expired"),
        ({"exp": NOW - 3600}, "expired"),
        ({"drop": "exp"}, "no usable expiry"),
        ({"exp": str(NOW + 300)}, "no usable expiry"),
        ({"exp": True}, "no usable expiry"),
        ({"exp": float("nan")}, "no usable expiry"),
        ({"exp": float("inf")}, "no usable expiry"),
        ({"exp": 10**400}, "no usable expiry"),
        ({"nbf": NOW + si.LEEWAY_S + 1}, "not valid yet"),
        ({"nbf": "soon"}, "not valid yet"),
        ({"nbf": float("nan")}, "not valid yet"),
        ({"nbf": None}, "not valid yet"),
        ({"drop": "sub"}, "subject"),
        ({"sub": ""}, "subject"),
        ({"sub": 42}, "subject"),
        ({"sub": "a b"}, "subject"),
        ({"sub": "user\nforged log line"}, "subject"),
        ({"sub": "x" * 256}, "subject"),
        ({"act": {"sub": "app_01"}}, "another application"),
        ({"sub_profile": "ai_agent"}, "another application"),
        ({"headers": {"kid": None}}, "names no key"),
        ({"headers": {"kid": ""}}, "names no key"),
        ({"headers": {"kid": "k" * 300}}, "names no key"),
        ({"headers": {"kid": "k9"}}, "key the provider doesn't publish"),
        ({"headers": {"typ": "logout+jwt"}}, "not an access token"),
        ({"headers": {"typ": "id_token+jwt"}}, "not an access token"),
        ({"headers": {"crit": ["b64"], "b64": True}}, "not an access token"),
    ],
)
def test_a_token_with_one_thing_wrong_is_refused(issuer: Issuer, changes: dict[str, Any], why: str) -> None:
    c = checker(issuer)
    assert c.person(issuer.token(**changes)) is None
    refused = [line for line in c.lines if line.startswith("access token refused")]
    assert len(refused) == 1 and why in refused[0], c.lines


def test_a_token_that_needs_an_unknown_extension_is_refused(issuer: Issuer) -> None:
    c = checker(issuer)
    assert c.person(issuer.token(headers={"crit": ["exp"], "exp": 1})) is None and issuer.fetches == 0


def test_expiry_and_not_before_hold_to_the_second(issuer: Issuer) -> None:
    c = checker(issuer)
    tok = issuer.token(exp=NOW + 300, nbf=NOW)
    for now, good in (
        (NOW - si.LEEWAY_S - 0.5, False),
        (NOW - si.LEEWAY_S, True),
        (NOW + 300 + si.LEEWAY_S - 0.5, True),
        (NOW + 300 + si.LEEWAY_S, False),
    ):
        c.wall.now = now
        assert (c.person(tok) is not None) is good, now


def test_an_expired_token_is_refused_without_asking_for_its_key(issuer: Issuer) -> None:
    c = checker(issuer)
    issuer.down = "HTTP 500"
    past = NOW - si.LEEWAY_S
    assert c.person(issuer.token(exp=past)) is None  # not KeysUnavailable: no key would make it good
    assert c.person(issuer.token(exp=past, headers={"kid": "k9"})) is None
    assert issuer.fetches == 0 and c.lines == ["access token refused: it has expired"]
    for exp in (past + 1, "soon", None):  # any other says nothing until its signature is checked
        c.ticks.now += si.ASK_GAP_S
        with pytest.raises(si.KeysUnavailable):
            c.person(issuer.token(exp=exp))
    assert issuer.fetches == 3


def test_a_token_that_expires_while_its_key_is_fetched_is_refused(issuer: Issuer) -> None:
    c = checker(issuer)
    real = issuer.fetch

    def slow(url: str) -> bytes:
        c.wall.now += 300 + si.LEEWAY_S
        return real(url)

    c.verifier.keys.fetch = slow
    assert c.person(issuer.token(exp=NOW + 300)) is None and issuer.fetches == 1
    assert c.lines[-1] == "access token refused: it has expired"


def test_a_forged_token_is_refused(issuer: Issuer, rsa_keys: list[Any]) -> None:
    c = checker(issuer)
    good = issuer.token()
    head, body, signature = good.split(".")
    pem = issuer.key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    claims = {"iss": ISSUER, "aud": RESOURCE, "sub": PRIYA, "exp": NOW + 300}

    def hmac_with_the_public_key(alg: str) -> str:
        signed = f"{segment({'alg': alg, 'kid': 'k1'})}.{segment(claims)}"
        return f"{signed}.{segment(hmac.new(pem, signed.encode(), hashlib.sha256).digest())}"

    own = rsa_keys[1]
    embedded = {"jwk": public_jwk(own, "k1", "RS256"), "jku": "https://evil.example.com/jwks", "x5u": "https://evil/x"}
    forged = {
        "none": f"{segment({'alg': 'none', 'kid': 'k1'})}.{segment(claims)}.",
        "None": f"{segment({'alg': 'None', 'kid': 'k1'})}.{segment(claims)}.{signature}",
        "no alg": f"{segment({'kid': 'k1'})}.{segment(claims)}.{signature}",
        "alg a list": f"{segment({'alg': ['RS256'], 'kid': 'k1'})}.{segment(claims)}.{signature}",
        "HS256": hmac_with_the_public_key("HS256"),
        "a stripped signature": f"{head}.{body}.",
        "another body": f"{head}.{segment({**claims, 'sub': SAM})}.{signature}",
        "another key, its own key embedded": sign({"kid": "k1", **embedded}, claims, own),
        "RS512 with an RS256 key": sign({"kid": "k1"}, claims, issuer.key, "RS512"),
    }
    for name, tok in forged.items():
        assert c.person(tok) is None, name
    assert c.person(good) == (ISSUER, PRIYA) and issuer.fetches == 1


def test_an_algorithm_the_key_isnt_for_is_refused_even_when_configured(issuer: Issuer) -> None:
    c = checker(issuer, algorithms=["RS256", "RS512"])
    claims = {"iss": ISSUER, "aud": RESOURCE, "sub": PRIYA, "exp": NOW + 300}
    tok = sign({"kid": "k1"}, claims, issuer.key, "RS512")
    assert c.person(tok) is None
    assert any("signature" in line for line in c.lines)


@pytest.mark.parametrize("alg", ["RS384", "PS256", "ES256", "ES384", "ES512", "EdDSA"])
def test_every_configured_algorithm_works_and_no_other(alg: str, rsa_keys: list[Any]) -> None:
    key = rsa_keys[0] if alg[0] in "RP" else make_key(alg)
    issuer = Issuer(key, alg=alg)
    assert checker(issuer, algorithms=[alg]).person(issuer.token()) == (ISSUER, PRIYA)
    assert checker(issuer).person(issuer.token()) is None  # RS256 alone, unless the file says otherwise


@pytest.mark.parametrize(
    "junk",
    [
        "", ".", "..", "...", "a.b", "a.b.c", "a.b.c.d", "scout_unknown-token", "\udcff.\udcff.\udcff", "é.é.é",
        f"{segment([1])}.{segment({})}.AA", f"{segment(b'[' * 5000)}.{segment({})}.AA",
        "a." * 9000,
    ],
)  # fmt: skip
def test_junk_is_refused_with_no_request_made(issuer: Issuer, junk: str) -> None:
    c = checker(issuer)
    assert c.person(junk) is None and issuer.fetches == 0


def test_a_good_token_over_the_size_limit_is_refused_unread(issuer: Issuer) -> None:
    c = checker(issuer)
    fits, too_long = issuer.token(pad="x" * 1000), issuer.token(pad="x" * si.MAX_TOKEN)
    assert len(fits) < si.MAX_TOKEN < len(too_long)
    assert c.person(too_long) is None and issuer.fetches == 0
    assert c.person(fits) == (ISSUER, PRIYA)


@pytest.mark.parametrize("body", [b"[1]", b"not json", b"\xff", b"[" * 6000])
def test_a_signed_body_that_isnt_claims_is_refused(issuer: Issuer, body: bytes) -> None:
    c = checker(issuer)
    tok = sign({"kid": "k1"}, body, issuer.key)
    assert c.person(tok) is None and any("holds no claims" in line for line in c.lines)


# ----- the provider's keys --------------------------------------------------------------------------------------


def test_a_rotated_key_is_picked_up_and_a_removed_one_dropped(issuer: Issuer, rsa_keys: list[Any]) -> None:
    c = checker(issuer)
    old = issuer.token(exp=NOW + 9999)
    assert c.person(old) and issuer.fetches == 1
    issuer.published.append(public_jwk(rsa_keys[1], "k2", "RS256"))
    issuer.key, issuer.kid = rsa_keys[1], "k2"
    new = issuer.token(exp=NOW + 9999)
    c.ticks.now += si.ASK_GAP_S
    assert c.person(new) and issuer.fetches == 2  # an unknown kid asks again
    assert c.person(old) and issuer.fetches == 2
    del issuer.published[0]
    c.ticks.now += si.REFRESH_S - 1
    assert c.person(old) and issuer.fetches == 2
    c.ticks.now += 1  # old enough to ask again: the provider no longer publishes k1
    assert c.person(old) is None and issuer.fetches == 3
    assert c.person(new)


def test_junk_tokens_cant_make_a_flood_of_requests(issuer: Issuer) -> None:
    c = checker(issuer)

    def junk(count: int) -> list[str]:
        out = []
        for n in range(count):
            try:
                assert c.person(issuer.token(headers={"kid": f"junk-{n}"})) is None
                out.append("refused")
            except si.KeysUnavailable:
                out.append("can't tell")
        return out

    # the provider was asked for the first and has no such key; until it may be asked again, one could be new
    assert junk(200) == ["refused"] + ["can't tell"] * 199 and issuer.fetches == 1
    assert c.person(issuer.token())  # the real key is held: junk never holds a good token up
    c.ticks.now += si.ASK_GAP_S - 1
    assert junk(1) == ["can't tell"] and issuer.fetches == 1
    c.ticks.now += 1
    assert junk(50) == ["refused"] + ["can't tell"] * 49 and issuer.fetches == 2
    assert c.person(issuer.token())


def test_a_key_published_just_after_a_fetch_works_once_the_provider_may_be_asked(
    issuer: Issuer, rsa_keys: list[Any]
) -> None:
    c = checker(issuer)
    assert c.person(issuer.token())
    issuer.published.append(public_jwk(rsa_keys[1], "k2", "RS256"))
    issuer.key, issuer.kid = rsa_keys[1], "k2"
    with pytest.raises(si.KeysUnavailable):  # not "invalid": nothing is wrong with it
        c.person(issuer.token())
    c.ticks.now += si.ASK_GAP_S
    assert c.person(issuer.token()) and issuer.fetches == 2


def test_a_key_published_during_a_fetch_is_not_refused(
    issuer: Issuer, rsa_keys: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(si, "WAIT_S", 60.0)
    c = checker(issuer)
    keys = c.verifier.keys
    first, answered, waiting, release = issuer.token(), threading.Event(), threading.Event(), threading.Event()
    real, lock = issuer.fetch, keys.lock

    def slow(url: str) -> bytes:
        answer = real(url)  # what the provider publishes now, slow to arrive
        answered.set()
        assert release.wait(60)
        return answer

    class Lock:
        def acquire(self, *args: Any, **kwargs: Any) -> bool:
            if answered.is_set():
                waiting.set()
            return lock.acquire(*args, **kwargs)

        def release(self) -> None:
            lock.release()

    keys.fetch, keys.lock = slow, Lock()  # type: ignore[assignment]
    got: dict[str, Any] = {}

    def ask(name: str, tok: str) -> None:
        try:
            got[name] = c.person(tok)
        except si.KeysUnavailable:
            got[name] = "unavailable"

    threads = [threading.Thread(target=ask, args=("first", first), daemon=True)]
    threads[0].start()
    assert answered.wait(60)
    issuer.published.append(public_jwk(rsa_keys[1], "k2", "RS256"))
    issuer.key, issuer.kid = rsa_keys[1], "k2"
    threads.append(threading.Thread(target=ask, args=("new", issuer.token()), daemon=True))
    threads[1].start()
    assert waiting.wait(60)
    release.set()
    for t in threads:
        t.join(60)
    assert got == {"first": (ISSUER, PRIYA), "new": "unavailable"} and issuer.fetches == 1
    c.ticks.now += si.ASK_GAP_S
    assert c.person(issuer.token()) and issuer.fetches == 2


@pytest.mark.parametrize("left", ["none", "none usable"])
def test_a_key_set_without_a_usable_key_withdraws_them_all(issuer: Issuer, left: str) -> None:
    c = checker(issuer)
    tok = issuer.token(exp=NOW + 99999)
    assert c.person(tok)
    good = issuer.published
    issuer.published = [] if left == "none" else [{**good[0], "use": "enc"}]
    c.ticks.now += si.REFRESH_S
    assert c.person(tok) is None and issuer.fetches == 2  # at the next refresh, not when the held ones run out
    assert c.lines[1] == "sign-in keys fetched: 0 usable"
    issuer.published = good
    c.ticks.now += si.ASK_GAP_S
    assert c.person(tok)


def test_a_provider_with_no_usable_key_from_the_start_is_logged(issuer: Issuer) -> None:
    c = checker(issuer)
    issuer.published = []
    assert c.person(issuer.token()) is None and c.lines[0] == "sign-in keys fetched: 0 usable"


def test_keys_that_cant_be_fetched_refuse_everyone_and_ask_no_faster(issuer: Issuer) -> None:
    issuer.down = "HTTP 500"
    c = checker(issuer)
    for _ in range(20):
        with pytest.raises(si.KeysUnavailable):
            c.person(issuer.token())
    assert issuer.fetches == 1
    assert c.lines == ["sign-in keys can't be fetched (HTTP 500)"]  # once, not per request
    issuer.down = ""
    c.ticks.now += si.ASK_GAP_S
    assert c.person(issuer.token()) and issuer.fetches == 2
    assert c.lines[1:] == ["sign-in keys fetched: 1 usable"]


def test_held_keys_outlast_a_short_outage_and_no_longer(issuer: Issuer) -> None:
    c = checker(issuer)
    tok = issuer.token(exp=NOW + 99999)
    assert c.person(tok)
    issuer.down = "timed out"
    c.ticks.now += si.REFRESH_S
    assert c.person(tok) and issuer.fetches == 2
    with pytest.raises(si.KeysUnavailable):  # a kid it can't ask about: not the token's fault
        c.person(issuer.token(headers={"kid": "k2"}))
    c.ticks.now = 50.0 + si.KEEP_S - 1
    assert c.person(tok)
    c.ticks.now += 1
    with pytest.raises(si.KeysUnavailable):
        c.person(tok)
    issuer.down = ""
    c.ticks.now += si.ASK_GAP_S
    assert c.person(tok)


def test_many_requests_at_once_make_one_request_for_keys(issuer: Issuer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(si, "WAIT_S", 60.0)  # a busy machine must not fail this
    c = checker(issuer)
    inside, release = threading.Event(), threading.Event()
    real = issuer.fetch

    def held(url: str) -> bytes:
        inside.set()
        assert release.wait(30)
        return real(url)

    c.verifier.keys.fetch = held
    tok, out = issuer.token(), []  # type: ignore[var-annotated]
    threads = [threading.Thread(target=lambda: out.append(c.person(tok))) for _ in range(8)]
    for t in threads:
        t.start()
    assert inside.wait(30)
    release.set()
    for t in threads:
        t.join(30)
    assert out == [(ISSUER, PRIYA)] * 8 and issuer.fetches == 1


def test_a_held_key_never_waits_for_a_fetch_and_a_missing_one_waits_only_so_long(
    issuer: Issuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = checker(issuer)
    assert c.person(issuer.token())
    c.ticks.now += si.REFRESH_S
    monkeypatch.setattr(si, "WAIT_S", 0.01)
    got: list[Any] = []

    def ask(tok: str) -> None:
        try:
            got.append(c.person(tok))
        except si.KeysUnavailable:
            got.append("unavailable")

    with c.verifier.keys.lock:  # another request is fetching, and never finishes
        for tok in (issuer.token(), issuer.token(headers={"kid": "k2"})):
            thread = threading.Thread(target=ask, args=(tok,), daemon=True)
            thread.start()
            thread.join(60)
            assert not thread.is_alive(), "it waits for as long as the fetch does"
    assert got == [(ISSUER, PRIYA), "unavailable"] and issuer.fetches == 1


def test_the_first_key_with_an_id_is_the_one_used(issuer: Issuer, rsa_keys: list[Any]) -> None:
    issuer.published.append(public_jwk(rsa_keys[1], "k1", "RS256"))
    c = checker(issuer)
    second = replace(issuer, key=rsa_keys[1])
    assert c.person(issuer.token()) == (ISSUER, PRIYA) and c.person(second.token()) is None


def test_only_keys_fit_for_signatures_are_used(rsa_keys: list[Any]) -> None:
    good = public_jwk(rsa_keys[0], "good", "RS256")
    small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    private = jwt.algorithms.get_default_algorithms()["RS256"].to_jwk(rsa_keys[0], as_dict=True)
    p256 = make_key("ES256")
    unusable: list[Any] = [
        "x",
        {**good, "kid": 7},
        {**good, "kid": ""},
        {k: v for k, v in good.items() if k != "kid"},
        {**good, "kid": "enc", "use": "enc"},
        {**good, "kid": "wrap", "key_ops": ["wrapKey"]},
        {**good, "kid": "ops", "key_ops": 1},
        {**good, "kid": "rs1", "alg": "RS1"},
        {**good, "kid": "es", "alg": "ES256"},
        {**good, "kid": "list", "alg": ["RS256"]},
        {**good, "kid": "n", "n": "!!"},
        {**private, "kid": "private", "alg": "RS256"},
        {**good, "kid": "private-exponent", "d": private["d"]},  # nothing else about it says it is private
        {**good, "kid": "no-exponent", "e": None},
        {"kty": "oct", "k": segment(b"s" * 32), "kid": "oct", "alg": "HS256"},
        {"kty": "oct", "k": segment(b"s" * 32), "kid": "oct-as-rsa", "alg": "RS256"},
        public_jwk(small, "small", "RS256"),
        {**public_jwk(p256, "curve", "ES256"), "alg": "ES384"},
    ]
    keys = si.parse_keys(json.dumps({"keys": [*unusable, good]}).encode(), ("RS256", "ES256", "ES384"))
    assert keys is not None and list(keys) == ["good"]
    bare = {k: v for k, v in public_jwk(p256, "bare", "ES256").items() if k not in ("alg", "use")}
    plain = {k: v for k, v in good.items() if k not in ("alg", "use")} | {"kid": "plain", "key_ops": ["verify"]}
    keys = si.parse_keys(json.dumps({"keys": [bare, plain, {**good, "kid": "plain"}]}).encode(), ("PS256", "ES256"))
    # a key that names no algorithm gets the first configured one it fits, and only that one
    assert keys is not None and {kid: key.algorithm_name for kid, key in keys.items()} == {
        "bare": "ES256",
        "plain": "PS256",
    }


@pytest.mark.parametrize(
    "answer", [b"", b"<html>", b"[]", b"{}", b'{"keys": {}}', b'{"keys": null}', b"\xff", b"[" * 9000]
)
def test_an_answer_that_isnt_a_key_set_is_a_failed_fetch(issuer: Issuer, answer: bytes) -> None:
    c = checker(issuer)
    c.verifier.keys.fetch = lambda _url: answer
    with pytest.raises(si.KeysUnavailable):
        c.person(issuer.token())
    assert c.lines == ["sign-in keys can't be fetched (the answer isn't a key set)"]


# ----- fetching them, over a real socket ------------------------------------------------------------------------


@pytest.fixture
def key_host(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Callable[[Callable[[BaseHTTPRequestHandler], None]], tuple[str, list[str]]]]:
    monkeypatch.setattr(si, "READ_S", 60.0)  # a busy machine must not fail these
    monkeypatch.setattr(si, "FETCH_S", 60.0)
    servers: list[HTTPServer] = []

    def start(answer: Callable[[BaseHTTPRequestHandler], None]) -> tuple[str, list[str]]:
        asked: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                asked.append(self.path)
                answer(self)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{server.server_address[1]}/jwks", asked

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _answer(status: int, body: bytes, **headers: str) -> Callable[[BaseHTTPRequestHandler], None]:
    def send(h: BaseHTTPRequestHandler) -> None:
        h.send_response(status)
        for name, value in headers.items():
            h.send_header(name, value)
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    return send


def test_the_fetcher_reads_one_small_answer(key_host: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")  # never used
    url, asked = key_host(_answer(200, b'{"keys": []}'))
    assert si.fetch_keys(url) == b'{"keys": []}' and asked == ["/jwks"]


def test_the_fetcher_follows_no_redirect(key_host: Any) -> None:
    there, asked_there = key_host(_answer(200, b"{}"))
    url, _asked = key_host(_answer(302, b"", Location=there))
    with pytest.raises(si.FetchFailed, match="^HTTP 302$"):
        si.fetch_keys(url)
    assert asked_there == []


def test_the_fetcher_stops_at_the_size_limit(key_host: Any) -> None:
    url, _asked = key_host(_answer(200, b" " * (si.MAX_KEYS_BYTES + 1)))
    with pytest.raises(si.FetchFailed, match="^the answer is too large$"):
        si.fetch_keys(url)
    url, _asked = key_host(_answer(200, b" " * si.MAX_KEYS_BYTES))
    assert len(si.fetch_keys(url)) == si.MAX_KEYS_BYTES


@pytest.mark.parametrize("part", ["headers", "body"])
def test_the_fetchers_limit_covers_the_headers_and_the_body(
    key_host: Any, part: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = threading.Event()

    def trickle(h: BaseHTTPRequestHandler) -> None:  # always something new, so no single read is ever slow
        h.wfile.write(b"HTTP/1.1 200 OK\r\n" + (b"X-Slow: " if part == "headers" else b"Content-Length: 60000\r\n\r\n"))
        try:
            while not gone.wait(0.01):
                h.wfile.write(b" ")
        except OSError:  # the fetcher hung up
            gone.set()

    url, _asked = key_host(trickle)
    monkeypatch.setattr(si, "FETCH_S", 0.2)
    try:
        with pytest.raises(si.FetchFailed, match="^it took too long$"):
            si.fetch_keys(url)
        assert gone.wait(60)  # and its thread's connection is closed, not left reading
    finally:
        gone.set()


def test_a_fetch_that_never_connects_ends_at_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(si, "_get", lambda *_a: release.wait(60) and b"")
    monkeypatch.setattr(si, "FETCH_S", 0.05)
    try:
        with pytest.raises(si.FetchFailed, match="^it took too long$"):
            si.fetch_keys(JWKS)
    finally:
        release.set()


def test_an_address_that_isnt_one_is_a_failed_fetch() -> None:
    with pytest.raises(si.FetchFailed, match="^no answer: Unicode"):  # refused before any lookup
        si.fetch_keys("https://a..example.com/jwks")


def test_a_host_that_doesnt_answer_is_a_failed_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.create_server(("127.0.0.1", 0)) as quiet:  # accepts, says nothing
        monkeypatch.setattr(si, "READ_S", 0.05)
        with pytest.raises(si.FetchFailed, match="^no answer"):
            si.fetch_keys(f"http://127.0.0.1:{quiet.getsockname()[1]}/jwks")
        port = quiet.getsockname()[1]
    with pytest.raises(si.FetchFailed, match="^no answer"):  # and nothing listens there now
        si.fetch_keys(f"http://127.0.0.1:{port}/jwks")


def test_a_fetch_that_cant_start_is_a_failed_fetch(hosted: Hosted, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(hosted.server.grants, "fetch_keys", si.fetch_keys)
    monkeypatch.setattr(threading.Thread, "start", refuse)
    assert hosted.send(hosted.issuer.token()).status == 503
    assert hosted.lines == ["sign-in keys can't be fetched (it couldn't be asked: RuntimeError)"]


# ----- the configuration ----------------------------------------------------------------------------------------


def test_the_configuration_is_checked() -> None:
    parsed = si.parse_sign_in(config(), "f")
    assert (parsed.algorithms, parsed.name) == (("RS256",), "Scout")
    assert parsed.metadata_url == METADATA
    assert parsed.metadata() == {
        "resource": RESOURCE,
        "authorization_servers": [ISSUER],
        "bearer_methods_supported": ["header"],
        "resource_name": "Scout",
    }
    assert si.parse_sign_in(config(issuer="https://a.example.com/"), "f").issuer.endswith("/")  # some issuers do
    behind = si.parse_sign_in(config(resource="https://a.example.com:8443/beta/mcp"), "f")
    assert behind.metadata_url == "https://a.example.com:8443/.well-known/oauth-protected-resource/beta/mcp"

    bad: list[tuple[Any, str]] = [
        ("x", "sign_in must be a mapping"),
        (config(audience="x"), "unknown audience"),
        ({"issuer": ISSUER, "resource": RESOURCE}, "jwks_uri must be"),
        (config(issuer="http://sign-in.example.com"), "issuer must be"),
        (config(issuer=ISSUER + "?x=1"), "issuer must be"),
        (config(issuer="https://user:pw@sign-in.example.com"), "issuer must be"),
        (config(jwks_uri="file:///etc/passwd"), "jwks_uri must be"),
        (config(jwks_uri=7), "jwks_uri must be"),
        *(
            (config(jwks_uri=f"https://{host}/jwks"), "jwks_uri must be")
            for host in (
                "a..example.com",
                ".example.com",
                "example.com.",
                "-a.example.com",
                "a-.example.com",
                "a" * 64 + ".example.com",
                ".".join(["a" * 60] * 5),
                "example.com:0",
                "example.com:65536",
                "example.com:",
            )
        ),
        (config(resource="https://scout.example.com/mcp#x"), "resource must be"),
        (config(resource='https://scout.example.com/a"b/mcp'), "resource must be"),
        (config(resource="https://scout.example.com/mcp\n"), "resource must be"),
        (config(resource="https://Scout.example.com/mcp"), "resource must be"),
        (config(resource="https://scout.example.com:443/mcp"), "resource must be"),
        (config(resource="https://scout.example.com"), "must end in /mcp"),
        (config(resource="https://scout.example.com/mcp/"), "must end in /mcp"),
        (config(resource="https://mcp"), "must end in /mcp"),
        (config(algorithms=[]), "algorithms must list"),
        (config(algorithms="RS256"), "algorithms must list"),
        (config(algorithms=["none"]), "algorithms must list"),
        (config(algorithms=["RS256", "HS256"]), "algorithms must list"),
        (config(algorithms=[["RS256"]]), "algorithms must list"),
        (config(name=""), "name must be"),
        (config(name="a\nb"), "name must be"),
        (config(name=5), "name must be"),
    ]
    for raw, why in bad:
        with pytest.raises(si.SignInError, match=re.escape(why)):
            si.parse_sign_in(raw, "f")


def test_without_the_library_sign_in_is_refused_and_says_what_to_install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "jwt", None)
    with pytest.raises(si.SignInError, match=re.escape("scout-engine[sign-in]")):
        si.parse_sign_in(config(), "f")


@pytest.mark.parametrize("version", ["1.7.1", "2.14.0", "unknown", None])
def test_a_library_too_old_is_refused_at_the_start(version: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    old = types.ModuleType("jwt")
    if version is not None:  # None: one from before PyJWK
        old.__dict__.update(PyJWK=object, PyJWS=object, __version__=version)
    monkeypatch.setitem(sys.modules, "jwt", old)
    with pytest.raises(si.SignInError, match=re.escape("PyJWT 2.15 or later")):
        si.parse_sign_in(config(), "f")


def test_nothing_loads_the_library_without_sign_in() -> None:
    code = (
        "import sys, scout.cli, scout.mcp_server, scout.mcp_accounts\n"
        "print([m for m in ('jwt', 'cryptography', 'scout.mcp_sign_in') if m in sys.modules])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


# ----- people and accounts --------------------------------------------------------------------------------------


def person(subject: str, **more: Any) -> dict[str, Any]:
    return {"issuer": ISSUER, "subject": subject, **more}


@dataclass
class Hosted:
    """A server for alpha (Priya), bravo (Sam) and charlie (nobody yet), beside alpha's and bravo's hashed tokens."""

    file: Path
    vaults: dict[str, Path]
    doc: dict[str, Any]
    issuer: Issuer
    wall: Clock
    ticks: Clock
    lines: list[str]
    server: ms.ScoutMCP

    def save(self) -> None:
        write_accounts(self.file, self.doc)

    def account(self, name: str) -> dict[str, Any]:
        found: dict[str, Any] = next(a for a in self.doc["accounts"] if a["id"] == name)
        return found

    def send(self, tok: str | None, method: str = "ping", path: str = ms.ENDPOINT, **params: Any) -> ms.Response:
        message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        headers = {"Authorization": f"Bearer {tok}"} if tok is not None else {}
        return self.server.handle("POST", path, headers, json.dumps(message).encode())

    def ask(self, tok: str, verb: str, **arguments: Any) -> dict[str, Any]:
        resp = self.send(tok, "tools/call", name=verb, arguments=arguments)
        assert resp.status == 200, resp.body
        answer: dict[str, Any] = resp.body["result"]["structuredContent"]
        return answer


@pytest.fixture(scope="module")
def vaults(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("sign-in").resolve()
    return {account: build_vault(root, account) for account in SPECS}


@pytest.fixture
def hosted(tmp_path: Path, vaults: dict[str, Path], issuer: Issuer) -> Hosted:
    clear_frontmatter_cache()
    doc = accounts_doc(vaults)
    doc["sign_in"] = config(name="Raven Scout")
    for account, subject in (("alpha", PRIYA), ("bravo", SAM)):
        next(a for a in doc["accounts"] if a["id"] == account)["people"] = [person(subject)]
    file = tmp_path / "accounts.yaml"
    write_accounts(file, doc)
    wall, ticks, lines = Clock(), Clock(50.0), []  # type: ignore[var-annotated]
    store = ma.AccountsFile(file, {}, clock=wall, ticks=ticks, fetch_keys=issuer.fetch, log=lines.append)
    server = ms.ScoutMCP(None, None, {}, grants=store, log=lines.append)
    return Hosted(file, vaults, doc, issuer, wall, ticks, lines, server)


def test_each_person_reads_only_their_own_accounts_vault(hosted: Hosted) -> None:
    for account, subject in (("alpha", PRIYA), ("bravo", SAM), ("alpha", PRIYA)):
        tok = hosted.issuer.token(subject)
        got = hosted.ask(tok, "get", ref="knowledge-base/topics/pricing.md")
        assert SPECS[account].canary in json.dumps(got)
        owned_by(got, account, hosted.vaults)
        for other in (o for o in SPECS if o != account):
            answers = (
                hosted.ask(tok, "search", query=SPECS[other].canary, scope="all"),
                hosted.ask(tok, "get", ref=str(hosted.vaults[other] / "knowledge-base/topics/pricing.md")),
                hosted.ask(tok, "get", ref=SPECS[other].project),
            )
            for answer in answers:
                owned_by(answer, account, hosted.vaults)
            assert answers[1]["ok"] is False and answers[2]["ok"] is False
    # the same rows as a hashed token's: the reader is the mirror's delegate, and the log names account and agent
    rows = (hosted.vaults["bravo"] / ".scout-logs/kb-reads.jsonl").read_text(encoding="utf-8").splitlines()
    assert {(r["agent"], r["reader"]) for r in map(json.loads, rows)} == {("duet", "delegate:duet")}
    assert any(line.startswith("call get alpha/duet") for line in hosted.lines)
    assert any(line.startswith("call get bravo/duet") for line in hosted.lines)


def test_a_person_gets_the_same_grant_as_the_accounts_token(hosted: Hosted) -> None:
    by_token = hosted.server.grants.authenticate(token("alpha", "duet")).grant
    signed_in = hosted.server.grants.authenticate(hosted.issuer.token()).grant
    assert signed_in is not None and by_token is not None and by_token.person == ""
    assert replace(signed_in, person="") == by_token  # the logs' name for the person is all that differs
    assert signed_in.env["SCOUT_READER"] == "delegate:duet"
    assert hosted.issuer.fetches == 1  # and a hashed token asked the provider nothing


def test_two_people_on_one_account_are_told_apart_in_the_logs(hosted: Hosted) -> None:
    hosted.account("alpha")["people"].append(person(STRANGER))
    hosted.save()
    log = hosted.vaults["alpha"] / ".scout-logs/kb-reads.jsonl"
    before = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0
    for tok in (hosted.issuer.token(), hosted.issuer.token(STRANGER), token("alpha", "duet")):
        assert hosted.ask(tok, "get", ref="pricing")["ok"] is True
    rows = [json.loads(r) for r in log.read_text(encoding="utf-8").splitlines()[before:]]
    tags = [ma.person_tag(ISSUER, PRIYA), ma.person_tag(ISSUER, STRANGER)]
    assert tags[0] != tags[1] and [r.get("person") for r in rows] == [*tags, None]
    assert {r["agent"] for r in rows} == {"duet"}
    calls = [line for line in hosted.lines if line.startswith("call get alpha/duet")]
    assert [f"person={t}" in calls[n] for n, t in enumerate(tags)] == [True, True] and "person=" not in calls[2]
    for said in (*map(json.dumps, rows), *hosted.lines):
        assert PRIYA not in said and STRANGER not in said


def test_the_same_call_from_two_people_at_once_is_audited_as_each_ones(
    hosted: Hosted, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosted.account("alpha")["people"].append(person(STRANGER))
    hosted.save()
    release, ran, real = threading.Event(), [], hosted.server._read

    def held(grant: ma.Grant, *args: Any) -> Any:
        assert release.wait(60)
        ran.append(grant.person)
        return real(grant, *args)

    monkeypatch.setattr(hosted.server, "_read", held)
    toks = [hosted.issuer.token(), hosted.issuer.token(STRANGER)]
    threads = [threading.Thread(target=hosted.ask, args=(t, "get"), kwargs={"ref": "pricing"}) for t in toks]
    for t in threads:
        t.start()
    tick = threading.Event()
    while sum(hosted.server._waiting.values()) < 2:  # both are waiting for an answer (the time limit ends this)
        tick.wait(0.01)
    release.set()
    for t in threads:
        t.join(60)
    assert sorted(ran) == sorted([ma.person_tag(ISSUER, PRIYA), ma.person_tag(ISSUER, STRANGER)])


@pytest.mark.parametrize("other", [PRIYA.lower(), PRIYA.replace("PRIYA", "Priya"), PRIYA + "x", PRIYA[:-1]])
def test_a_look_alike_subject_is_someone_else(hosted: Hosted, other: str) -> None:
    assert hosted.send(hosted.issuer.token(other)).status == 403
    assert hosted.send(hosted.issuer.token()).status == 200


def test_someone_with_no_invitation_gets_nothing_but_their_own_id(hosted: Hosted) -> None:
    tok = hosted.issuer.token(STRANGER, email="priya@example.com", preferred_username="priya", name="alpha")
    for method in ("initialize", "tools/list", "tools/call", "ping"):
        resp = hosted.send(tok, method)
        assert resp.status == 403 and resp.headers == ()  # no challenge: Claude would sign in again, for ever
        said = resp.body["error"]["message"]
        assert STRANGER in said and "invit" in said
        assert not any(name in json.dumps(resp.body) for name in (*SPECS, PRIYA, SAM, tok))
    assert hosted.server.handle("GET", ms.ENDPOINT, {"Authorization": f"Bearer {tok}"}, b"").status == 403
    refused = [line for line in hosted.lines if "sign-in refused" in line]
    assert refused == [f"sign-in refused: subject {STRANGER} isn't linked to an account"]  # once


def test_a_removed_or_revoked_link_stops_the_next_request(hosted: Hosted) -> None:
    tok = hosted.issuer.token(exp=NOW + 99999)
    stranger = hosted.send(hosted.issuer.token(STRANGER)).body["error"]["message"]
    assert hosted.send(tok).status == 200
    hosted.account("alpha")["people"] = [person(PRIYA, revoked=True)]
    hosted.save()
    resp = hosted.send(tok)
    assert resp.status == 403
    assert resp.body["error"]["message"] == stranger.replace(STRANGER, PRIYA)  # no hint that there was an account
    assert f"sign-in refused: subject {PRIYA} is revoked (alpha/duet)" in hosted.lines
    hosted.account("alpha")["people"] = [person(PRIYA)]
    hosted.save()
    assert hosted.send(tok).status == 200
    del hosted.account("alpha")["people"]
    hosted.save()
    assert hosted.send(tok).status == 403
    assert f"sign-in refused: subject {PRIYA} isn't linked to an account" in hosted.lines
    hosted.account("charlie")["people"] = [person(PRIYA)]  # moved: the same token now reads charlie's, and only it
    hosted.save()
    got = hosted.ask(tok, "get", ref="pricing")
    assert SPECS["charlie"].canary in json.dumps(got)
    owned_by(got, "charlie", hosted.vaults)


def test_a_link_removed_while_the_keys_are_fetched_is_gone(hosted: Hosted, monkeypatch: pytest.MonkeyPatch) -> None:
    real = hosted.issuer.fetch

    def fetch(url: str) -> bytes:
        del hosted.account("alpha")["people"]
        hosted.save()
        return real(url)

    assert isinstance(hosted.server.grants, ma.AccountsFile)
    monkeypatch.setattr(hosted.server.grants, "fetch_keys", fetch)
    assert hosted.send(hosted.issuer.token()).status == 403


def test_a_file_that_breaks_while_the_keys_are_fetched_refuses(hosted: Hosted, monkeypatch: pytest.MonkeyPatch) -> None:
    real = hosted.issuer.fetch

    def fetch(url: str) -> bytes:
        write_accounts(hosted.file, "accounts: [")
        return real(url)

    monkeypatch.setattr(hosted.server.grants, "fetch_keys", fetch)
    assert hosted.send(hosted.issuer.token()).status == 503


@pytest.mark.parametrize("change", ["resource", "removed"])
def test_a_provider_changed_while_the_keys_are_fetched_holds_for_that_request(
    hosted: Hosted, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, tok = hosted.issuer.fetch, hosted.issuer.token()

    def fetch(url: str) -> bytes:
        if change == "resource":
            hosted.doc["sign_in"]["resource"] = "https://new.example.com/mcp"
        else:
            hosted.doc.pop("sign_in", None)
            for account in hosted.doc["accounts"]:
                account.pop("people", None)
        hosted.save()
        return real(url)

    monkeypatch.setattr(hosted.server.grants, "fetch_keys", fetch)
    assert hosted.send(tok).status == 401


def write_a_subject_read_as_a_date(hosted: Hosted) -> str:
    doc = yaml.safe_load(yaml.safe_dump(hosted.doc))
    next(a for a in doc["accounts"] if a["id"] == "charlie")["people"] = [person("@subject")]
    write_accounts(hosted.file, yaml.safe_dump(doc).replace("'@subject'", "2026-13-45"))
    return "doesn't exist"


@pytest.mark.parametrize("how", ["a subject read as a date", *DONT_LOAD])
def test_a_file_that_doesnt_load_answers_503_to_people_too(live: tuple[Hosted, int], how: str) -> None:
    hosted, port = live
    signed, hashed = hosted.issuer.token(), token("alpha", "duet")
    assert [_request(port, "POST", "/mcp", t)[0] for t in (signed, hashed)] == [200, 200]
    if how == "a subject read as a date":
        why = write_a_subject_read_as_a_date(hosted)
    else:
        why = write_one_that_doesnt_load(hosted.file, hosted.doc, how)
    assert _request(port, "GET", "/healthz")[0] == 200  # its log line reads the file first
    assert {_request(port, "POST", "/mcp", t)[0] for t in (signed, hashed, None, signed)} == {503}
    said = [line for line in hosted.lines if "no longer loads" in line]
    assert len(said) == 1 and why in said[0]
    hosted.save()
    assert [_request(port, "POST", "/mcp", t)[0] for t in (signed, hashed)] == [200, 200]


def test_check_accounts_says_what_is_wrong_with_a_subject(hosted: Hosted) -> None:
    why = write_a_subject_read_as_a_date(hosted)
    result = runner.invoke(app, ["mcp", "check-accounts", str(hosted.file)])
    assert result.exit_code == 2 and why in result.stderr


def test_changing_the_provider_applies_to_the_next_request(hosted: Hosted) -> None:
    tok = hosted.issuer.token()
    assert hosted.send(tok).status == 200
    hosted.doc["sign_in"]["resource"] = "https://new.example.com/mcp"
    hosted.save()
    assert hosted.send(tok).status == 401  # a token for the old address
    assert hosted.send(hosted.issuer.token(aud="https://new.example.com/mcp")).status == 200
    del hosted.doc["sign_in"]
    for account in hosted.doc["accounts"]:
        account.pop("people", None)
    hosted.save()
    assert hosted.send(tok).status == 401
    resp = hosted.send(token("alpha", "duet"), path=f"{ms.ENDPOINT}/{token('alpha', 'duet')}")
    assert resp.status == 200  # and the URL form is back


def test_an_unsafe_vault_refuses_its_people_too(hosted: Hosted, tmp_path: Path) -> None:
    vault = build_vault(tmp_path.resolve(), "charlie")
    hosted.account("charlie").update(vault=str(vault), people=[person(STRANGER)])
    hosted.save()
    tok = hosted.issuer.token(STRANGER)
    assert hosted.send(tok).status == 200
    (vault / ".scout-logs").symlink_to(tmp_path, target_is_directory=True)
    resp = hosted.send(tok)
    assert resp.status == 503 and resp.body["error"]["message"] == "this account can't be served right now"
    assert hosted.send(hosted.issuer.token()).status == 200


def test_only_an_account_with_an_inbox_may_propose(hosted: Hosted, tmp_path: Path) -> None:
    def offered(subject: str) -> set[str]:
        tools = hosted.send(hosted.issuer.token(subject), "tools/list").body["result"]["tools"]
        return {t["name"] for t in tools if t["name"].startswith("propose")}

    assert offered(PRIYA) == set()
    hosted.account("alpha").update(tokens=[], inboxes={"duet": str(make_clone(tmp_path.resolve(), "alpha-duet"))})
    hosted.save()  # with no hashed token left: a linked person is enough for the account's inbox
    assert len(offered(PRIYA)) == 4 and offered(SAM) == set()


def test_a_persons_proposals_are_audited_as_theirs(hosted: Hosted, tmp_path: Path) -> None:
    hosted.account("alpha")["inboxes"] = {"duet": str(make_clone(tmp_path.resolve(), "alpha-duet"))}
    hosted.save()
    log = hosted.vaults["alpha"] / ".scout-logs/kb-reads.jsonl"
    before = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0
    for tok in (hosted.issuer.token(), token("alpha", "duet")):
        assert hosted.ask(tok, "propose_observation", text="The lighthouse rollout moved a week.")["ok"] is True
        missing = "knowledge-base/topics/missing.md"
        edits = [{"old": "a", "new": "b"}]
        assert hosted.ask(tok, "propose_note_edit", path=missing, edits=edits)["ok"] is False
    rows = [json.loads(r) for r in log.read_text(encoding="utf-8").splitlines()[before:]]
    tag = ma.person_tag(ISSUER, PRIYA)
    assert [r.get("person") for r in rows] == [tag, tag, None, None], rows


def test_people_in_the_file_are_checked(hosted: Hosted) -> None:
    def refused(change: Callable[[dict[str, Any]], Any], why: str) -> None:
        doc = yaml.safe_load(yaml.safe_dump(hosted.doc))
        change(doc)
        with pytest.raises(ma.AccountsError, match=re.escape(why)):
            ma.parse_accounts(yaml.safe_dump(doc), "f", {})

    def people(value: Any) -> Callable[[dict[str, Any]], Any]:
        return lambda d: d["accounts"][0].update(people=value)

    ma.parse_accounts(yaml.safe_dump(hosted.doc), "f", {})
    refused(lambda d: d.pop("sign_in"), "people need `sign_in`")
    refused(lambda d: d["sign_in"].update(issuer="x"), "issuer must be")
    refused(people("x"), "people must be a list")
    refused(people(["x"]), "expected a mapping")
    refused(people([person("a", email="x")]), "unknown email")
    refused(people([{"subject": "a"}]), "issuer must be sign_in's")
    refused(people([{"issuer": "https://old.example.com", "subject": "a"}]), "issuer must be sign_in's")
    refused(people([{"issuer": ISSUER}]), "subject must be")
    refused(people([person("a b")]), "subject must be")
    refused(people([person(12)]), "subject must be")  # type: ignore[arg-type]
    refused(people([person("a", revoked="yes")]), "revoked must be true or false")
    refused(people([person("a"), person("a", revoked=True)]), "linked twice")
    refused(people([person(SAM)]), "linked twice")  # bravo's already


def test_the_log_remembers_only_so_many_refused_people(hosted: Hosted, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ma, "REFUSED_KEPT", 3)
    for n in (1, 2, 3, 3, 4):
        hosted.send(hosted.issuer.token(f"u{n}"))
    assert isinstance(hosted.server.grants, ma.AccountsFile)
    assert len(hosted.server.grants._turned_away) <= 3
    assert len([line for line in hosted.lines if "sign-in refused" in line]) == 4


# ----- the answers ----------------------------------------------------------------------------------------------


def _challenge(resp: ms.Response) -> str:
    return dict(resp.headers).get("WWW-Authenticate", "")


def test_the_metadata_is_served_at_both_addresses(hosted: Hosted) -> None:
    for route in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
        resp = hosted.server.handle("GET", route, {}, b"")
        assert resp.status == 200 and resp.body["resource"] == RESOURCE
        assert resp.body["authorization_servers"] == [ISSUER] and resp.body["resource_name"] == "Raven Scout"
        assert "scopes_supported" not in resp.body
        assert hosted.server.handle("POST", route, {}, b"").status == 404
    assert hosted.server.handle("GET", "/.well-known/oauth-protected-resource/other", {}, b"").status == 404
    write_accounts(hosted.file, "accounts: [")  # a broken file refuses everyone, but where to sign in hasn't changed
    assert hosted.server.handle("GET", "/.well-known/oauth-protected-resource", {}, b"").status == 200


def test_every_refused_token_gets_one_answer_that_says_where_to_sign_in(hosted: Hosted) -> None:
    missing = hosted.send(None)
    assert missing.status == 401
    assert _challenge(missing) == f'Bearer realm="scout", resource_metadata="{METADATA}"'
    basic = hosted.server.handle("POST", ms.ENDPOINT, {"Authorization": "Basic eDp5"}, b"{}")
    assert (basic.status, _challenge(basic)) == (401, _challenge(missing))
    hosted.account("alpha")["tokens"][0]["revoked"] = True
    hosted.save()
    bad = [
        hosted.issuer.token(headers={"kid": "other"}),
        "junk",
        "a.b.c",
        token("alpha", "duet"),  # revoked
        hosted.issuer.token(exp=NOW - 3600),
        hosted.issuer.token(aud="https://other.example.com/mcp"),
        hosted.issuer.token(iss="https://other.example.com"),
        hosted.issuer.token()[:-8] + "AAAAAAAA",
    ]
    answers = [hosted.send(tok) for tok in bad]
    assert {(a.status, json.dumps(a.body), a.headers) for a in answers} == {
        (401, json.dumps(missing.body), answers[0].headers)
    }
    assert _challenge(answers[0]) == (
        f'Bearer realm="scout", error="invalid_token", resource_metadata="{METADATA}"'
    )  # fmt: skip


def test_when_the_keys_cant_be_had_only_hashed_tokens_work(hosted: Hosted) -> None:
    hosted.issuer.down = "HTTP 500"
    resp = hosted.send(hosted.issuer.token())
    assert resp.status == 503 and "sign-in" in resp.body["error"]["message"]
    assert hosted.send(token("alpha", "duet")).status == 200
    assert hosted.send("junk").status == 401


def test_a_token_in_the_url_isnt_taken_when_sign_in_is_on(hosted: Hosted) -> None:
    answers = [
        hosted.send(header, path=f"{ms.ENDPOINT}/{tok}")
        for header in (None, token("alpha", "duet"))
        for tok in (token("alpha", "duet"), "unknown", hosted.issuer.token())
    ]
    assert {(a.status, json.dumps(a.body), a.headers) for a in answers} == {
        (404, json.dumps(answers[0].body), ())
    }  # the same whether the token is good or not
    assert "sign in" in answers[0].body["error"]["message"]


# ----- over a real socket: what the log may say -----------------------------------------------------------------


@pytest.fixture
def live(hosted: Hosted) -> Iterator[tuple[Hosted, int]]:
    httpd = ms.make_server(hosted.server, "127.0.0.1", 0, log=hosted.lines.append)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield hosted, int(httpd.server_address[1])
    finally:
        httpd.shutdown()
        httpd.server_close()


def _request(port: int, method: str, path: str, tok: str | None = None) -> tuple[int, str, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) if method == "POST" else None
    conn.request(method, path, body, {"Authorization": f"Bearer {tok}"} if tok else {})
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, resp.getheader("WWW-Authenticate") or "", data


def test_a_client_finds_the_provider_and_signs_in(live: tuple[Hosted, int]) -> None:
    hosted, port = live
    status, challenge, _data = _request(port, "POST", "/mcp")
    where = re.search(r'resource_metadata="https://scout\.example\.com([^"]+)"', challenge)
    assert status == 401 and where is not None
    status, _challenge_, data = _request(port, "GET", where[1])
    assert status == 200 and json.loads(data)["authorization_servers"] == [ISSUER]
    assert _request(port, "POST", "/mcp", hosted.issuer.token())[0] == 200


def test_the_log_shows_routes_and_answers_repeat_nothing(live: tuple[Hosted, int]) -> None:
    hosted, port = live
    signed = hosted.issuer.token(jti="jti-7731")
    secrets = [token("alpha", "duet"), signed, "code-4402"]
    seen = [
        _request(port, "POST", "/mcp", signed),
        _request(port, "POST", "/mcp", hosted.issuer.token(STRANGER)),
        _request(port, "POST", "/mcp", signed[:-8] + "AAAAAAAA"),
        *(_request(port, "POST", f"/mcp/{s}") for s in secrets),
        *(_request(port, "GET", f"/.well-known/oauth-protected-resource/mcp/{s}") for s in secrets),
        *(_request(port, "GET", f"/{s}?code={s}") for s in secrets),
        *(_request(port, "GET", f"/mcp?access_token={s}") for s in secrets),
        _request(port, "PUT", f"/mcp/{secrets[0]}"),
        _request(port, "GET", "/.well-known/oauth-protected-resource/mcp"),
    ]
    log = "\n".join(hosted.lines)
    parts = {p for s in (signed, signed[:-8] + "AAAAAAAA") for p in s.split(".")}
    for secret in (*secrets, *parts, "jti-7731"):
        assert secret not in log
        assert not any(secret.encode() in data or secret in challenge for _s, challenge, data in seen)
    metadata = "GET /.well-known/oauth-protected-resource/mcp 200"
    for shown in (metadata, "POST /mcp 200", "POST /mcp/… 404", "GET /… 404", "PUT /mcp/… 501"):
        assert any(shown in line for line in hosted.lines), (shown, log)


# ----- the command line -----------------------------------------------------------------------------------------


def test_check_accounts_says_who_signs_in_where(hosted: Hosted) -> None:
    hosted.account("bravo")["people"].append(person("user_01OLD", revoked=True))
    hosted.account("charlie")["tokens"] = []
    hosted.save()
    result = runner.invoke(app, ["mcp", "check-accounts", str(hosted.file)])
    assert result.exit_code == 0, result.output
    assert f"sign-in: {ISSUER} for {RESOURCE}; 3 people linked, 1 of them revoked" in result.stdout
    assert "2 accounts with tokens or people, 2 agents" in result.stdout
    assert f"  alpha: person={ma.person_tag(ISSUER, PRIYA)} is {PRIYA}\n" in result.stdout
    assert f"person={ma.person_tag(ISSUER, 'user_01OLD')} is user_01OLD (revoked)" in result.stdout


def test_mcp_serve_says_where_people_sign_in(hosted: Hosted, monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeServer:
        server_address = ("127.0.0.1", 9999)

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def server_close(self) -> None:
            pass

    monkeypatch.setattr(ms, "make_server", lambda *_a, **_kw: FakeServer())
    monkeypatch.delenv(ms.TOKENS_ENV, raising=False)
    monkeypatch.delenv(ms.INBOXES_ENV, raising=False)
    result = runner.invoke(app, ["mcp", "serve", "--accounts", str(hosted.file)], env={"HOME": str(hosted.file.parent)})
    assert result.exit_code == 0, result.output
    assert f"sign-in: {ISSUER} for {RESOURCE}; 2 people linked" in result.stderr
    assert "a token in the URL isn't taken" in result.stderr
