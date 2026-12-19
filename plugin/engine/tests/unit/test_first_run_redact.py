from __future__ import annotations

import re
from pathlib import Path

import pytest

import scout.first_run.redact as redact_mod
from scout.first_run.redact import clip, redact

HOME = Path("/Users/alex")

# (label, text, substring that must not survive). Every value is an obvious fake.
SECRETS = [
    ("anthropic", "key sk-ant-api03-" + "Ab1" * 12 + " end", "sk-ant-api03-" + "Ab1" * 12),
    ("openai", "key sk-proj-" + "Zy9" * 10 + " end", "Zy9" * 10),
    ("github", "tok ghp_" + "a1" * 18 + " end", "a1" * 18),
    ("github_pat", "tok github_pat_" + "X9" * 20 + " end", "X9" * 20),
    ("gitlab", "tok glpat-" + "q7" * 10 + " end", "q7" * 10),
    ("aws", "id AKIAIOSFODNN7EXAMPLE end", "AKIAIOSFODNN7EXAMPLE"),
    ("google", "k AIza" + "Sy" * 17 + "A end", "Sy" * 17),
    ("stripe", "k sk_live_" + "4eC39Hq" * 3 + " end", "4eC39Hq" * 3),
    ("npm", "k npm_" + "Ab3d" * 9 + " end", "Ab3d" * 9),
    ("slack", "k xoxb-123456789012-abcdefABCDEF end", "123456789012-abcdefABCDEF"),
    ("jwt", "t eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhbGV4In0.c2lnbmF0dXJlMTIz end", "eyJzdWIiOiJhbGV4In0"),
    (
        "pem",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEfakefakefake\nZmFrZWtleQ==\n-----END RSA PRIVATE KEY-----",
        "MIIEfakefakefake",
    ),
    ("aws_sts", "id ASIAIOSFODNN7EXAMPLE end", "ASIAIOSFODNN7EXAMPLE"),
    ("passwd", "x passwd=s3cr3tvalue1 y", "s3cr3tvalue1"),
    ("credential", "x credential: zzqq9988 y", "zzqq9988"),
    ("auth", "x auth=bearerless77 y", "bearerless77"),
    ("private_key", "x private_key=pkvalue123 y", "pkvalue123"),
    ("secret_key_upper", "x SECRET_KEY=djangoinsecure1 y", "djangoinsecure1"),
    ("url_query", "see https://example.com/cb?code=AbC&state=zz#frag now", "code=AbC"),
    ("password", "config password=hunter2hunter2 done", "hunter2hunter2"),
    ("json_api_key", '{"api_key": "abcdef123456xyz"}', "abcdef123456xyz"),
    ("url_creds", "git clone https://alex:pw@example.com/x?token=1#f", "alex:pw"),
    ("opaque", "val Qm9sdDEyMzQ1Njc4OWFiY2RlZkdISUpLTE1O end", "Qm9sdDEyMzQ1Njc4OWFiY2RlZkdISUpLTE1O"),
]


@pytest.mark.parametrize(("label", "text", "secret"), SECRETS, ids=[s[0] for s in SECRETS])
def test_planted_secrets_never_survive(label: str, text: str, secret: str) -> None:
    assert secret in text
    assert secret not in redact(text, home=HOME)


def test_url_query_and_fragment_dropped() -> None:
    out = redact("see https://example.com/cb?code=AbC&state=zz#frag now", home=HOME)
    assert out == "see https://example.com/cb now"
    assert "?token=1#f" not in redact("https://alex:pw@example.com/x?token=1#f", home=HOME)


@pytest.mark.parametrize(
    ("label", "text", "secret"), [c for c in SECRETS if c[0] != "opaque"], ids=lambda v: v if len(v) < 20 else ""
)
def test_specific_patterns_work_without_opaque_rule(
    monkeypatch: pytest.MonkeyPatch, label: str, text: str, secret: str
) -> None:
    monkeypatch.setattr(redact_mod, "_OPAQUE", re.compile(r"(?!)"))
    assert secret not in redact(text, home=HOME)


@pytest.mark.parametrize(
    "text",
    [
        "task-1-redaction-for-first-run",
        "risk-assessment-for-the-quarterly-plan",
        "disk-usage-report-2026-12-18",
        "see action-items/action-items-2026-12-18 today",
        "branch claude/determined-bardeen-124500 now",
    ],
)
def test_slugs_and_dated_paths_survive(text: str) -> None:
    assert redact(text, home=HOME) == text


def test_mask_style_is_square_brackets() -> None:
    out = redact("Authorization: Bearer abcdef123456 and bot123456:" + "A" * 35, home=HOME)
    assert "<redacted>" not in out
    assert "[redacted]" in out


def test_email_and_home_masked() -> None:
    assert redact("mail alex@example.com now", home=HOME) == "mail [email] now"
    assert redact("/Users/alex/code/x", home=HOME) == "~/code/x"
    assert redact("/Users/sam/x", home=HOME) == "/Users/<user>/x"


def test_ordinary_text_untouched() -> None:
    plain = "fix the TODO in cli.py:812 before Friday"
    assert redact(plain, home=HOME) == plain
    slug = "refactor-the-session-loader-for-clarity"
    assert len(slug) >= 32
    assert redact(slug, home=HOME) == slug


def test_clip() -> None:
    out = clip("word " * 100)
    assert len(out) <= 200
    assert out.endswith("…")
    assert clip("a   b\n c") == "a b c"
