"""The rules ``scout/kb/privacy.py`` must always keep, checked on generated inputs.

The module docstring of :mod:`scout.kb.privacy` lists the rules (R1 to R16) in words. Each test here
checks one rule on thousands of (path, frontmatter, policy, reader) cases built by a seeded
``random.Random``, so a failure names its seed and reproduces exactly. The cases start from the
contract corpus (``privacy-corpus.json``: its paths, frontmatter and overlays) and from the engine
default's own globs, then vary them: odd visibility values, broken frontmatter, ``shared:`` and
``delegate:`` sources, delegates with every flag, case-changed paths.

``test_kb_privacy.py`` and ``test_privacy_corpus.py`` pin exact labels for chosen inputs. These tests
pin no label: they check that whatever label comes out keeps the rules. What a rule allows is worked
out from the case's own inputs and the shipped ``privacy.yaml``, not by calling the classifier's own
helpers, which would agree with their own mistakes. A rule that fails here is a
privacy bug to report, never a reason to weaken the rule (or this file) to make it pass.
"""

from __future__ import annotations

import copy
import dataclasses
import functools
import json
import random
import re
import unicodedata
from collections.abc import Callable, Iterator
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
import yaml

from scout.kb import privacy
from scout.kb.lint_config import covers, glob_match
from scout.kb.privacy import (
    CEILING_LEVELS,
    DELEGATE_NEVER,
    Label,
    Policy,
    cap_scope,
    classify,
    folder_ceiling,
    label_from_facts,
    note_facts,
    policy_from_overlay,
    surface_class,
    visible_to,
)
from scout.repo_sync import LocalOnlyRules

CORPUS = Path(__file__).resolve().parent.parent / "fixtures" / "contract" / "privacy-corpus.json"
_CASES: list[dict[str, Any]] = json.loads(CORPUS.read_text(encoding="utf-8"))
_ENGINE: dict[str, Any] = yaml.safe_load((files("scout") / "defaults" / "privacy.yaml").read_text("utf-8"))

# How many generated cases each property sees. Enough to reach every branch of the classifier many
# times over; small enough that the file runs in about ten seconds.
N = 1200

DELEGATE_IDS = ("duet", "helper", "ops")
READERS = (
    "owner",
    "autonomous",
    "elsewhere",
    *(f"delegate:{d}" for d in DELEGATE_IDS),
    "delegate:nobody",  # a well-formed id no policy lists
    "agent:person:priya@example.com",
    "Owner",
    "",
    "delegate:",
)


# ----- generators ------------------------------------------------------------------------------

_SEGMENTS = (
    "knowledge-base",
    "Knowledge-Base",
    "personal",
    "Personal",
    "topics",
    "projects",
    "sources",
    "from-agents",
    "lab",
    "experiments",
    "ontology",
    "entities",
    "research-queue",
    "drafts",
    ".scout-inbox",
    "agents",
    ".scout-state",
    ".scout-logs",
    ".claude",
    "finance",
    "Finance",
    "duet",
    "widget",
    "2026-12",
    "x",
)
_NAMES = ("note.md", "a.md", "README.md", "plain.md", "schedule.yaml", "id-map.json", ".env", ".env.local", "b.txt")


def _engine_globs() -> list[str]:
    p = policy_from_overlay(None)
    return [
        *p.local_only_always,
        *p.local_only,
        *p.sync_allow,
        *(g for g, _ in p.visibility_defaults),
        *p.visibility_forced_private,
        *p.shared_files,
        *(r.glob for r in p.federation_ceilings),
        *DELEGATE_NEVER,
        f"{privacy.FROM_AGENTS}**",
        f"{privacy.AGENT_TEXT_PREFIX}**",
    ]


_GLOBS = _engine_globs()
_CORPUS_PATHS = sorted({c["path"] for c in _CASES})
_CORPUS_TEXTS = sorted({c["frontmatter_text"] for c in _CASES if c["frontmatter_text"] is not None})
_CORPUS_OVERLAYS = [c["policy_overlay"] for c in _CASES if c["policy_overlay"] is not None]


def _path_from_glob(glob: str, rnd: random.Random) -> str:
    """A path a glob plausibly matches: each wildcard filled with a segment or two."""
    out: list[str] = []
    i = 0
    while i < len(glob):
        if glob.startswith("**", i):
            out.append("/".join(rnd.choice(_SEGMENTS) for _ in range(rnd.randint(1, 3))))
            i += 2
        elif glob[i] == "*":
            out.append(rnd.choice(("x", "widget", "duet", "local", "1")))
            i += 1
        elif glob[i] == "?":
            out.append(rnd.choice("qéß"))
            i += 1
        else:
            out.append(glob[i])
            i += 1
    path = "".join(out).strip("/").replace("//", "/")
    if rnd.random() < 0.5 and not path.endswith((".md", ".json", ".yaml")):
        path = f"{path}/{rnd.choice(_NAMES)}"
    return path


def _each(path: str, change: Callable[[str], str]) -> str:
    """``path`` with ``change`` applied to each letter that stays one letter, so a ``?`` still has one to match."""
    changed = ((c, change(c)) for c in path)
    return "".join(new if len(new) == 1 else c for c, new in changed)


def _swap_case(path: str, rnd: random.Random) -> str:
    return _each(path, lambda c: c.swapcase() if rnd.random() < 0.3 else c)


def gen_path(rnd: random.Random) -> str:
    if rnd.random() < 0.12:  # an agent's folder, in some letter case
        folder = _swap_case(rnd.choice((*["knowledge-base/from-agents"] * 3, ".scout-inbox/agents")), rnd)
        return f"{folder}/{rnd.choice(DELEGATE_IDS)}/{rnd.choice(_NAMES)}"
    roll = rnd.random()
    if roll < 0.3:
        return rnd.choice(_CORPUS_PATHS)
    if roll < 0.6:
        return _path_from_glob(rnd.choice(_GLOBS), rnd)
    parts = [rnd.choice(_SEGMENTS) for _ in range(rnd.randint(0, 4))]
    return "/".join([*parts, rnd.choice(_NAMES)])


# Each ``federation_scope`` value and who it asks for.
_SCOPES: tuple[tuple[Any, Any], ...] = (
    ("none", "none"),
    ("org", "org"),
    ("Org", "org"),
    (["person:priya@example.com"], ("person:priya@example.com",)),
    (["person:Priya@Example.com", "group:eng"], ("person:priya@example.com", "group:eng")),
    (["group:eng"], ("group:eng",)),
    ([], "none"),
    (["not-a-principal"], "none"),
    ("everyone", "none"),
    (7, "none"),
)

_VALUES: dict[str, tuple[Any, ...]] = {
    "visibility": ("normal", "private", "PRIVATE", " Normal ", "secret", "yes", True, 3, None, ["private"]),
    "federation_scope": tuple(value for value, _ in _SCOPES),
    "kind": ("meeting", "thread", "topic", " Meeting ", "", 4),
    "source": ("web", "shared:priya/a.md", "SHARED:x", "delegate:helper", ["web", "shared:x"], ["delegate:duet"], 9),
    "promoted_from": ("delegate:helper", "delegate:Bad!", "owner", 1),
    "delegate_scope": (["duet"], ["helper", "duet"], [], "duet", ["Bad!"], None),
    "accepted_at": ("2026-12-01", "2026-12-01T10:00:00Z", "tbd", True, 20261201),
    "name": ("A note", ""),
}


def gen_frontmatter(rnd: random.Random) -> dict[str, Any]:
    keys = [k for k in _VALUES if rnd.random() < 0.4]
    return {k: rnd.choice(_VALUES[k]) for k in keys}


def render(fm: dict[str, Any], rnd: random.Random | None = None) -> str:
    """``fm`` as a markdown note, its keys in insertion order (shuffled first when ``rnd`` is given)."""
    items = list(fm.items())
    if rnd is not None:
        rnd.shuffle(items)
    body = yaml.safe_dump(dict(items), sort_keys=False, allow_unicode=True) if items else ""
    return f"---\n{body}---\n# Note\n\nBody text.\n"


_BROKEN = (
    "---\nname: never closes\n",  # the fence never closes
    "---\ndate: 2026-13-45\n---\n",  # a value PyYAML can't build
    "---\n- a list\n- not a mapping\n---\n",
    "---\nvisibility: [unclosed\n---\n",
    "\ufeff---\nsource: [shared:x\n---\n",
)


def gen_text(rnd: random.Random) -> tuple[str | None, dict[str, Any] | None]:
    """A note's text, and its frontmatter when this file made it (None: a corpus or broken text)."""
    roll = rnd.random()
    if roll < 0.08:
        return None, {}
    if roll < 0.12:
        return "", {}
    if roll < 0.2:
        return rnd.choice(_BROKEN), None
    if roll < 0.35:
        return rnd.choice(_CORPUS_TEXTS), None
    fm = gen_frontmatter(rnd)
    return render(fm), fm


def gen_shareable(rnd: random.Random, overlay: Any) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """A (path, frontmatter, overlay) that is often shared with someone: sharing on, in a folder with a ceiling
    (``people`` for a meeting or thread under ``sources/``), and a scope asked for by the note or its folder."""
    folder = rnd.choice(("sources/2026-12", "sources/2026-12", "projects/widget", "topics"))
    scopes = [value for value, asked in _SCOPES for _ in range(1 if asked == "none" else 3)]
    fm: dict[str, Any] = {"kind": rnd.choice(("meeting", "thread", " Meeting "))}
    if rnd.random() < 0.6:
        fm["federation_scope"] = rnd.choice(scopes)
    for key in ("visibility", "source", "delegate_scope"):
        if rnd.random() < 0.15:
            fm[key] = rnd.choice(_VALUES[key])
    out = dict(overlay) if isinstance(overlay, dict) else {}
    if rnd.random() < 0.7:
        out.pop("federation_ceilings", None)
    out["federation"] = {"enabled": rnd.choice((*[True] * 6, False, "yes"))}
    out["federation_defaults"] = [{"glob": "knowledge-base/**", "scope": rnd.choice(scopes)}]
    return f"knowledge-base/{folder}/{rnd.choice(('note.md', 'a.md'))}", fm, out


_SURFACES = (*_ENGINE["surfaces"]["owner_only"], *_ENGINE["surfaces"]["shared"], "pager")


def gen_delegates(rnd: random.Random) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for d in DELEGATE_IDS:
        if rnd.random() < 0.7:
            entry: dict[str, Any] = {}
            if rnd.random() < 0.5:
                entry["include_private"] = rnd.choice((True, False))
            if rnd.random() < 0.3:
                entry["profile"] = rnd.choice(("owner", "delegate", "admin"))
            if rnd.random() < 0.4:
                entry["never"] = [
                    rnd.choice([*_GLOBS, "knowledge-base/finance/**", "**/*.txt", *_NAMED]) for _ in range(2)
                ]
            if rnd.random() < 0.2:
                entry["ignore_sync_only"] = True
            out[d] = entry
    return out


# Entries that name a folder and hold no ``/**``: they keep in what is under it (R16).
_NAMED = ("knowledge-base/projects", "knowledge-base/topics/", "knowledge-base/*/widget", "**/personal/")


def gen_overlay(rnd: random.Random) -> Any:
    roll = rnd.random()
    if roll < 0.1:
        return None
    overlay: Any = copy.deepcopy(rnd.choice(_CORPUS_OVERLAYS)) if roll < 0.3 else {}
    if not isinstance(overlay, dict):
        return overlay  # a malformed overlay from the corpus, as it is
    if rnd.random() < 0.4:
        overlay["local_only_add"] = [
            rnd.choice(
                ("knowledge-base/projects/**", "knowledge-base/topics/**", ".scout-state/**", "**/x.md", *_NAMED)
            )
        ]
    if rnd.random() < 0.25:
        overlay["surfaces"] = {"owner_only": rnd.sample(_SURFACES, 3), "shared": rnd.sample(_SURFACES, 3)}
    if rnd.random() < 0.3:
        overlay["visibility_defaults"] = [
            {"glob": rnd.choice(("knowledge-base/projects/**", "knowledge-base/personal/**", *_NAMED)), "visibility": v}
            for v in rnd.sample(("normal", "private", "odd"), 2)
        ]
    if rnd.random() < 0.5:
        overlay["federation"] = {"enabled": rnd.choice((True, True, False, "yes"))}
    if rnd.random() < 0.4:
        overlay["federation_ceilings"] = [
            {
                "glob": rnd.choice(
                    ("knowledge-base/projects/**", "knowledge-base/**", "knowledge-base/sources/**", *_NAMED)
                ),
                "ceiling": rnd.choice((*CEILING_LEVELS, "everyone")),
            }
        ]
    if rnd.random() < 0.5:
        overlay["federation_defaults"] = [
            {
                "glob": rnd.choice(("knowledge-base/**", "knowledge-base/topics/**", "knowledge-base/sources/**")),
                "scope": rnd.choice(_VALUES["federation_scope"]),
            }
        ]
    if rnd.random() < 0.3:
        overlay["shared_files_add"] = [rnd.choice(("knowledge-base/topics/**", *_NAMED))]
    if rnd.random() < 0.8:
        overlay["delegates"] = gen_delegates(rnd)
    return overlay


def with_trust(policy: Policy, rnd: random.Random) -> Policy:
    """``policy`` with each ``profile: owner`` delegate granted by the owner (or not) at random: the grant lives in
    the owner store, never in the overlay, so the generator has to add it."""
    return dataclasses.replace(
        policy,
        delegates=tuple(
            dataclasses.replace(d, trusted=d.profile == "owner" and rnd.random() < 0.6) for d in policy.delegates
        ),
    )


def build(overlay: Any, trusted: frozenset[str]) -> Policy:
    policy = policy_from_overlay(copy.deepcopy(overlay))
    return dataclasses.replace(
        policy, delegates=tuple(dataclasses.replace(d, trusted=d.id in trusted) for d in policy.delegates)
    )


@dataclasses.dataclass(frozen=True)
class Case:
    seed: int
    rel: str
    text: str | None
    overlay: Any
    trusted: frozenset[str]
    unreadable: bool
    fm: dict[str, Any] | None  # the note's frontmatter; None when ``text`` isn't one this file made

    @functools.cached_property
    def policy(self) -> Policy:
        return build(self.overlay, self.trusted)

    def label(self, *, text: str | None = None, overlay: Any = ..., unreadable: bool | None = None) -> Label:
        policy = self.policy if overlay is ... else build(overlay, self.trusted)
        return classify(
            self.rel,
            self.text if text is None else text,
            policy,
            unreadable=self.unreadable if unreadable is None else unreadable,
        )


def cases(seed: int, n: int = N) -> Iterator[Case]:
    for i in range(n):
        rnd = random.Random(seed * 1_000_003 + i)
        overlay = gen_overlay(rnd)
        trusted = frozenset(d for d in DELEGATE_IDS if rnd.random() < 0.5)
        rel = gen_path(rnd)
        text, fm = gen_text(rnd)
        if rnd.random() < 0.2:
            rel, fm, overlay = gen_shareable(rnd, overlay)
            text = render(fm)
        yield Case(
            seed=seed * 1_000_003 + i,
            rel=rel,
            text=text,
            overlay=overlay,
            trusted=trusted,
            unreadable=rnd.random() < 0.03,
            fm=fm,
        )


def full(label: Label) -> tuple[Any, ...]:
    """Every field of a label, the ``compare=False`` ones (which decide delegate visibility) included."""
    return dataclasses.astuple(label)


def seen_by(label: Label, policy: Policy) -> frozenset[str]:
    return frozenset(r for r in READERS if visible_to(label, r, policy))


def fail(case: Case, rule: str, detail: str) -> str:
    return f"{rule} broken (seed {case.seed}): rel={case.rel!r} text={case.text!r} overlay={case.overlay!r} " + detail


def _plain(text: str) -> str:
    return unicodedata.normalize("NFC", text.lower())


def _globs_in(overlay: Any) -> list[str]:
    """Every string in an overlay that is a path glob (it holds a ``/`` or a wildcard)."""
    if isinstance(overlay, dict):
        return [g for v in overlay.values() for g in _globs_in(v)]
    if isinstance(overlay, list):
        return [g for v in overlay for g in _globs_in(v)]
    return [overlay] if isinstance(overlay, str) and re.search(r"[/*]", overlay) else []


# ----- what the rules allow, from the inputs alone ---------------------------------------------


def _matches(globs: Any, rel: str) -> bool:
    return any(glob_match(g, rel) for g in globs)


def _keeps(globs: Any, rel: str) -> bool:
    """Whether a rule that keeps a file in names ``rel``, in any spelling (R15)."""
    return any(covers(g, rel) for g in globs)


def _means(value: Any) -> Any:
    """Who a generated ``federation_scope`` value asks for; None for a value :data:`_SCOPES` doesn't list."""
    return next((m for v, m in _SCOPES if type(v) is type(value) and v == value), None)


def _within(scope: Any, asked: Any) -> bool:
    """Whether ``scope`` admits nobody ``asked`` doesn't."""
    if scope == "none" or asked == "org":
        return True
    return scope != "org" and asked != "none" and set(scope) <= set(asked)


def _fits(scope: Any, ceiling: str) -> bool:
    """Whether ``scope`` keeps to ``ceiling``: ``people`` admits named persons only, no group and not the org."""
    if scope == "none" or ceiling == "org":
        return True
    return ceiling == "people" and scope != "org" and all(p.startswith("person:") for p in scope)


# The engine's ceilings with no overlay: privacy.yaml's entries, and the same ones for each default space's folders
# (layout v2, spec 2026-11-26 §7.2).
_ENGINE_CEILINGS = policy_from_overlay(None).federation_ceilings


def _engine_ceiling(rel: str, kind: Any) -> str:
    kind = kind.strip().lower() if isinstance(kind, str) else None
    for rule in _ENGINE_CEILINGS:
        if glob_match(rule.glob, rel) and rule.takes(kind):
            return str(rule.ceiling)
    return "none"


def _claims(fm: dict[str, Any], prefix: str) -> bool:
    source = fm.get("source")
    values = source if isinstance(source, list) else [source]
    return any(isinstance(v, str) and v.strip().lower().startswith(prefix) for v in values)


def _agents_text(rel: str, fm: dict[str, Any]) -> bool:
    """Whether a note holds an agent's text the owner hasn't promoted."""
    promoted = fm.get("promoted_from") == "delegate:helper"  # the one well-formed value generated
    return _claims(fm, "delegate:") or (rel.lower().startswith("knowledge-base/from-agents/") and not promoted)


def _trusted(c: Case) -> set[str]:
    """The delegates that are the owner's own agent: ``profile: owner`` and the owner's grant."""
    return {f"delegate:{d.id}" for d in c.policy.delegates if d.profile == "owner" and d.id in c.trusted}


# ----- R1: pure and deterministic --------------------------------------------------------------


def test_r1_classify_is_pure_and_deterministic() -> None:
    batch = list(cases(1, 600))
    first = [full(c.label()) for c in batch]
    for c, want in zip(batch, first, strict=True):
        facts = note_facts(c.text, unreadable=c.unreadable)
        assert full(label_from_facts(c.rel, facts, c.policy)) == want, fail(c, "R1", "facts split differs")
    # The same inputs in another order, with other policies classified in between, give the same labels.
    order = list(range(len(batch)))
    random.Random(11).shuffle(order)
    for i in order:
        assert full(batch[i].label()) == first[i], fail(batch[i], "R1", "label changed between calls")


# ----- R2: fail closed ------------------------------------------------------------------------


def test_r2_what_cant_be_read_is_private_and_reaches_no_one_but_the_owner() -> None:
    for c in cases(2):
        for text, unreadable in ((c.text, True), *((b, False) for b in _BROKEN)):
            label = c.label(text=text, unreadable=unreadable)
            assert label.visibility == "private" and label.visibility_source == "forced", fail(c, "R2", repr(label))
            assert label.federation_scope == "none" and label.ceiling == "none", fail(c, "R2", repr(label))
            assert seen_by(label, c.policy) <= {"owner", "autonomous"}, fail(c, "R2", repr(label))
        fm = {"visibility": c.rel}  # never "normal"/"private" once a path is in it
        assert c.label(text=render(fm), unreadable=False).visibility == "private", fail(c, "R2", "odd value")


# ----- R3, R4: who a note is shared with -------------------------------------------------------


def test_r3_private_local_only_shared_in_and_agent_text_are_never_shared() -> None:
    for c in cases(3):
        label = c.label()
        if label.visibility == "private" or label.local_only or label.shared_source or label.delegate_source:
            assert label.federation_scope == "none", fail(c, "R3", repr(label))
            assert label.ceiling == "none", fail(c, "R3", repr(label))
        if c.fm is not None and (_claims(c.fm, "shared:") or _agents_text(c.rel, c.fm)):
            assert label.federation_scope == "none" and label.ceiling == "none", fail(c, "R3", repr(label))


def test_r4_sharing_stays_inside_the_ceiling_and_the_notes_own_ask() -> None:
    shared = under_people = 0
    for c in cases(4):
        label = c.label()
        scope = label.federation_scope
        assert _fits(scope, label.ceiling), fail(c, "R4", f"{scope!r} past ceiling {label.ceiling}")
        overlay = c.overlay if isinstance(c.overlay, dict) else {}
        federation = overlay.get("federation")
        if not (isinstance(federation, dict) and federation.get("enabled") is True):
            assert scope == "none" and label.federation_source == "disabled", fail(c, "R4", repr(label))
        if c.fm is None or c.unreadable:
            continue
        # The ceiling a label carries is never above the engine's folder ceiling.
        engine = _engine_ceiling(c.rel, c.fm.get("kind"))
        assert CEILING_LEVELS.index(label.ceiling) <= CEILING_LEVELS.index(engine), fail(c, "R4", label.ceiling)
        assert _fits(scope, engine), fail(c, "R4", f"{scope!r} past the engine's ceiling {engine}")
        if "federation_scope" in c.fm:
            asked = _means(c.fm["federation_scope"])
        else:
            defaults = overlay.get("federation_defaults")
            entries = [e for e in defaults if isinstance(e, dict)] if isinstance(defaults, list) else []
            first = next((e for e in entries if glob_match(str(e.get("glob")), c.rel)), None)
            asked = _means(first.get("scope")) if first else "none"
        if asked is not None:  # a corpus overlay may hold a scope _SCOPES doesn't
            assert _within(scope, asked), fail(c, "R4", f"{scope!r} wider than asked {asked!r}")
        shared += scope != "none"
        under_people += scope != "none" and label.ceiling == "people"
    assert shared > N // 30 and under_people > N // 100, (shared, under_people)  # the generator still shares notes


def test_r4_cap_scope_only_narrows() -> None:
    scopes = {m for _, m in _SCOPES}
    for s in sorted(scopes, key=repr):
        for i, lo in enumerate(CEILING_LEVELS):
            for hi in CEILING_LEVELS[i:]:
                capped = cap_scope(s, hi)
                assert _within(capped, s) and _fits(capped, hi), (s, hi, capped)
                assert cap_scope(capped, hi) == capped
                assert _within(cap_scope(s, lo), capped), (s, lo, hi)


# ----- R5: marking a note private never exposes more -------------------------------------------


def _wider(before: Label, after: Label, policy_before: Policy, policy_after: Policy) -> str | None:
    """Why ``after`` exposes more than ``before``, or None."""
    more = seen_by(after, policy_after) - seen_by(before, policy_before)
    if more:
        return f"now seen by {sorted(more)}"
    if not _within(after.federation_scope, before.federation_scope):
        return f"scope {before.federation_scope!r} -> {after.federation_scope!r}"
    return None


def test_r5_marking_a_note_private_or_unshared_never_exposes_more() -> None:
    for c in cases(5):
        fm = gen_frontmatter(random.Random(c.seed)) if c.fm is None else c.fm
        before = c.label(text=render(fm), unreadable=False)
        policy = c.policy
        for change in ({"visibility": "private"}, {"federation_scope": "none"}):
            after = c.label(text=render({**fm, **change}), unreadable=False)
            why = _wider(before, after, policy, policy)
            assert why is None, fail(c, "R5", f"{change}: {why}")
        # A note that can't be read is never wider than the same note read.
        unread = c.label(text=render(fm), unreadable=True)
        assert _wider(before, unread, policy, policy) is None, fail(c, "R5", "unreadable exposed more")


# ----- R6: narrowing the overlay never exposes more --------------------------------------------

Narrowing = Callable[[dict[str, Any], random.Random], None]


def _add_local_only(ov: dict[str, Any], rnd: random.Random) -> None:
    ov["local_only_add"] = [
        *(ov.get("local_only_add") or []),
        rnd.choice([*_GLOBS, "knowledge-base/**", "**", *_NAMED]),
    ]


def _prepend_private_default(ov: dict[str, Any], rnd: random.Random) -> None:
    glob = rnd.choice(["knowledge-base/**", "knowledge-base/projects/**", "**", *_GLOBS, *_NAMED])
    ov["visibility_defaults"] = [{"glob": glob, "visibility": "private"}, *(ov.get("visibility_defaults") or [])]


def _prepend_ceiling_none(ov: dict[str, Any], rnd: random.Random) -> None:
    glob = rnd.choice(["knowledge-base/**", "knowledge-base/projects/**", "knowledge-base/sources/**", "**", *_NAMED])
    ov["federation_ceilings"] = [{"glob": glob, "ceiling": "none"}, *(ov.get("federation_ceilings") or [])]


def _federation_off(ov: dict[str, Any], rnd: random.Random) -> None:
    ov["federation"] = {"enabled": False}


def _delegates(ov: dict[str, Any]) -> dict[str, Any]:
    d = ov.get("delegates")
    return d if isinstance(d, dict) else {}


def _add_never(ov: dict[str, Any], rnd: random.Random) -> None:
    for entry in _delegates(ov).values():
        if isinstance(entry, dict):
            entry["never"] = [
                *(entry.get("never") or []),
                rnd.choice([*_GLOBS, "knowledge-base/**", "**/*.md", *_NAMED]),
            ]


def _drop_include_private(ov: dict[str, Any], rnd: random.Random) -> None:
    for entry in _delegates(ov).values():
        if isinstance(entry, dict):
            entry["include_private"] = False


def _drop_owner_profile(ov: dict[str, Any], rnd: random.Random) -> None:
    for entry in _delegates(ov).values():
        if isinstance(entry, dict):
            entry.pop("profile", None)


def _drop_a_delegate(ov: dict[str, Any], rnd: random.Random) -> None:
    ds = _delegates(ov)
    if ds:
        del ds[rnd.choice(sorted(ds))]


NARROWINGS: dict[str, Narrowing] = {
    "local_only_add": _add_local_only,
    "visibility_defaults private": _prepend_private_default,
    "federation_ceilings none": _prepend_ceiling_none,
    "federation off": _federation_off,
    "never glob": _add_never,
    "include_private off": _drop_include_private,
    "profile owner off": _drop_owner_profile,
    "delegate removed": _drop_a_delegate,
}


@pytest.mark.parametrize("name", sorted(NARROWINGS))
def test_r6_narrowing_the_overlay_never_exposes_more(name: str) -> None:
    for c in cases(6, N // 2):
        rnd = random.Random(c.seed)
        narrowed = copy.deepcopy(c.overlay) if isinstance(c.overlay, dict) else {}
        NARROWINGS[name](narrowed, rnd)
        before, after = c.label(), c.label(overlay=narrowed)
        why = _wider(before, after, c.policy, build(narrowed, c.trusted))
        assert why is None, fail(c, "R6", f"{name} -> {narrowed!r}: {why}")


# ----- R7: the overlay can't widen the engine default ------------------------------------------


def test_r7_no_overlay_changes_the_engine_limits() -> None:
    local, engine_shared = _ENGINE["local_only"], set(_ENGINE["surfaces"]["shared"])
    surfaces = 0
    for c in cases(7):
        p = c.policy
        assert list(p.local_only_always) == local["always"], fail(c, "R7", "local_only.always moved")
        assert list(p.sync_allow) == local["sync_allow"], fail(c, "R7", "sync_allow moved")
        assert list(p.visibility_forced_private) == _ENGINE["visibility_forced_private"], fail(c, "R7", "forced moved")
        assert set(local["default"]) <= set(p.local_only), fail(c, "R7", "local_only.default lost a path")
        for sid in engine_shared:
            assert surface_class(p, sid) == "shared", fail(c, "R7", f"shared surface {sid} became owner_only")
        listed = c.overlay.get("surfaces") if isinstance(c.overlay, dict) else None
        if isinstance(listed, dict) and set(listed) == {"owner_only", "shared"}:
            surfaces += 1
            for sid in listed["shared"]:
                assert surface_class(p, sid) == "shared", fail(c, "R7", f"{sid} listed as shared isn't")
            ignored = bool(engine_shared & set(listed["owner_only"]))
            assert ignored == ("surface-widen-ignored" in p.warnings), fail(c, "R7", repr(p.warnings))
        rnd = random.Random(c.seed)
        rels = [c.rel, *(_path_from_glob(r["glob"], rnd) for r in _ENGINE["federation_ceilings"])]
        for rel in rels:
            for kind in ("meeting", "thread", "topic", None):
                assert CEILING_LEVELS.index(folder_ceiling(p, rel, kind)) <= CEILING_LEVELS.index(
                    _engine_ceiling(rel, kind)
                ), fail(c, "R7", f"overlay ceiling above the engine's at {rel!r} kind {kind!r}")
    assert surfaces > N // 10  # the generator still lists surfaces


# ----- R8: readers nest ------------------------------------------------------------------------


def test_r8_an_agent_note_in_another_letter_case_is_still_an_agents() -> None:
    """Found by R8 on main: ``holds_delegate`` matched ``from-agents/`` case-sensitively while ``under_from_agents``
    folded case, so this note was hidden from autonomous runs but shown to delegates and elsewhere."""
    policy = build({"delegates": {"duet": {"include_private": True, "profile": "owner"}}}, frozenset({"duet"}))
    for folder in ("from-agents", "From-Agents", "FROM-AGENTS", "from-Agents"):
        for top in ("knowledge-base", "Knowledge-Base"):
            rel = f"{top}/{folder}/duet/x.md"
            label = classify(rel, "---\nname: x\n---\n", policy)
            assert label.delegate_source, rel
            assert privacy.from_agent(label) is not None, rel
            assert seen_by(label, policy) == {"owner"}, rel  # unaccepted, so not even autonomous
            accepted = classify(rel, "---\nname: x\naccepted_at: 2026-12-01\n---\n", policy)
            assert seen_by(accepted, policy) == {"owner", "autonomous"}, rel  # accepted, not promoted


def test_r8_readers_nest_and_strangers_see_nothing() -> None:
    for c in cases(8):
        policy = c.policy
        label = c.label()
        seen = seen_by(label, policy)
        assert "owner" in seen, fail(c, "R8", "the owner can't see a file")
        if "elsewhere" in seen:
            assert "autonomous" in seen, fail(c, "R8", "elsewhere sees what autonomous doesn't")
        for stranger in ("delegate:nobody", "agent:person:priya@example.com", "Owner", "", "delegate:"):
            assert stranger not in seen, fail(c, "R8", f"{stranger!r} sees it")
        for rule in policy.delegates:
            reader = f"delegate:{rule.id}"
            if reader in seen and not rule.sees_private:
                assert "elsewhere" in seen, fail(c, "R8", f"{reader} without private sees more than elsewhere")
            # Each grant only adds: the same delegate with include_private, or trusted as the owner's agent.
            plain = dataclasses.replace(rule, include_private=False, trusted=False)
            plain_policy = dataclasses.replace(
                policy, delegates=tuple(plain if d.id == rule.id else d for d in policy.delegates)
            )
            if visible_to(label, reader, plain_policy):
                assert reader in seen, fail(c, "R8", f"a grant to {reader} hid a file")
        # No policy: no delegate sees anything.
        assert not any(visible_to(label, f"delegate:{d}", None) for d in DELEGATE_IDS), fail(c, "R8", "no policy")


# ----- R9: files no delegate ever sees ---------------------------------------------------------


def _everyone_trusted(policy: Policy) -> Policy:
    """Every delegate at its widest: include_private and the owner's own agent, trusted."""
    return dataclasses.replace(
        policy,
        delegates=tuple(
            dataclasses.replace(d, include_private=True, profile="owner", trusted=True) for d in policy.delegates
        ),
    )


def test_r9_some_files_reach_no_delegate_whatever_it_is_granted() -> None:
    recased = 0
    for c in cases(9):
        policy = c.policy
        widest = _everyone_trusted(policy)
        label = c.label()
        delegates = [f"delegate:{d.id}" for d in policy.delegates]
        local = _ENGINE["local_only"]
        plumbing = _keeps(local["always"], c.rel) and not _matches(local["sync_allow"], c.rel)
        agents_inbox = c.rel.lower().startswith(".scout-inbox/agents/")
        kept = (
            plumbing
            or _keeps([".scout-inbox/**"], c.rel)
            or agents_inbox
            or label.shared_source
            or label.delegate_source
            or (c.fm is not None and (_claims(c.fm, "shared:") or _agents_text(c.rel, c.fm)))
        )
        folder = "knowledge-base/from-agents/"
        recased += c.rel.lower().startswith(folder) and not c.rel.startswith(folder)
        if kept:
            for p in (policy, widest):
                assert not any(visible_to(label, r, p) for r in delegates), fail(c, "R9", "a delegate sees it")
            assert not visible_to(label, "elsewhere", policy), fail(c, "R9", "elsewhere sees it")
        if agents_inbox:
            assert seen_by(label, widest) == {"owner"}, fail(c, "R9", "agent text seen by someone but the owner")
        # The phone inbox stays home even for a note there that calls itself normal.
        rnd = random.Random(c.seed)
        inbox = _path_from_glob(rnd.choice(DELEGATE_NEVER), rnd)
        inbox_label = classify(inbox, render({"visibility": "normal"}), policy)
        assert seen_by(inbox_label, widest) <= {"owner", "autonomous"}, fail(c, "R9", f"inbox {inbox!r} seen")
        for rule in widest.delegates:
            if privacy.never_matches(rule, c.rel):
                assert not visible_to(label, f"delegate:{rule.id}", widest), fail(c, "R9", f"never of {rule.id}")
    assert recased > N // 30  # the generator still writes the folder in other letter cases


def test_r9_a_never_glob_holds_under_any_case_of_the_path() -> None:
    checked = 0
    for c in cases(19, N // 2):
        rnd = random.Random(c.seed)
        glob = rnd.choice([*_GLOBS, "knowledge-base/finance/**", "knowledge-base/stra?e/**", "knowledge-base/?/*.md"])
        rel = _path_from_glob(glob, rnd)
        if not glob_match(glob, rel):
            continue
        checked += 1
        overlay = {"delegates": {"duet": {"include_private": True, "profile": "owner", "never": [glob]}}}
        policy = build(overlay, frozenset({"duet"}))
        for spelled in (rel, _swap_case(rel, rnd), _each(rel, str.upper), _each(rel, str.lower)):
            label = classify(spelled, c.text, policy)
            assert not visible_to(label, "delegate:duet", policy), fail(c, "R9", f"never {glob!r} missed {spelled!r}")
    assert checked > N // 4  # the generator still reaches the globs


# ----- R10: forced-private folders -------------------------------------------------------------


def test_r10_a_forced_private_folder_is_private_whatever_the_note_says() -> None:
    engine = policy_from_overlay(None)
    checked = 0
    for c in cases(10, N // 2):
        rnd = random.Random(c.seed)
        rel = _path_from_glob(rnd.choice(engine.visibility_forced_private), rnd)
        if not any(glob_match(g, rel) for g in engine.visibility_forced_private):
            continue
        checked += 1
        for text in (
            c.text,
            render({"visibility": "normal"}),
            render({"visibility": "normal", "federation_scope": "org"}),
        ):
            label = classify(rel, text, c.policy)
            assert label.visibility == "private", fail(c, "R10", f"{rel!r} {label!r}")
            assert label.federation_scope == "none", fail(c, "R10", f"{rel!r} {label!r}")
    assert checked > N // 4  # the generator still reaches the forced folders


# ----- R11: order doesn't matter where the config is a set -------------------------------------


def _reorder(overlay: Any, rnd: random.Random) -> Any:
    if not isinstance(overlay, dict):
        return overlay
    out = copy.deepcopy(overlay)
    for key in ("local_only_add", "shared_files_add"):
        if isinstance(out.get(key), list):
            rnd.shuffle(out[key])
    ds = out.get("delegates")
    if isinstance(ds, dict):
        items = list(ds.items())
        rnd.shuffle(items)
        for _, entry in items:
            if isinstance(entry, dict) and isinstance(entry.get("never"), list):
                rnd.shuffle(entry["never"])
        out["delegates"] = dict(items)
    items = list(out.items())
    rnd.shuffle(items)
    return dict(items)


def test_r11_key_and_set_order_change_nothing() -> None:
    for c in cases(11):
        rnd = random.Random(c.seed)
        fm = gen_frontmatter(rnd) if c.fm is None else c.fm
        text = render(fm)
        before = c.label(text=text, unreadable=False)
        shuffled_text = render(fm, rnd)
        after = c.label(text=shuffled_text, unreadable=False)
        assert full(after) == full(before), fail(c, "R11", f"frontmatter key order: {shuffled_text!r}")
        reordered = _reorder(c.overlay, rnd)
        relabel = c.label(text=text, unreadable=False, overlay=reordered)
        assert full(relabel) == full(before), fail(c, "R11", f"overlay order: {reordered!r}")
        assert seen_by(relabel, build(reordered, c.trusted)) == seen_by(before, c.policy), fail(
            c, "R11", f"overlay order changed who sees it: {reordered!r}"
        )


# ----- R12, R13, R14: who a private, a local-only and a scoped note reaches ---------------------


def test_r12_a_private_note_reaches_only_the_owners_own_readers() -> None:
    private = granted = 0
    for c in cases(12):
        policy, label = c.policy, c.label()
        if c.fm is not None and not c.unreadable:
            if _keeps(_ENGINE["visibility_forced_private"], c.rel):
                want = "private"
            elif "visibility" in c.fm:
                value = c.fm["visibility"]
                want = "normal" if isinstance(value, str) and value.strip().lower() == "normal" else "private"
            else:
                named = (glob_match if v == "normal" else covers for _, v in policy.visibility_defaults)
                by_path = zip(policy.visibility_defaults, named, strict=True)
                want = next((v for (g, v), names in by_path if names(g, c.rel)), "normal")
            assert label.visibility == want, fail(c, "R12", repr(label))
        if label.visibility != "private":
            continue
        private += 1
        grants = {f"delegate:{d.id}" for d in policy.delegates if d.include_private} | _trusted(c)
        seen = seen_by(label, policy)
        assert seen <= {"owner", "autonomous"} | grants, fail(c, "R12", f"a private note seen by {sorted(seen)}")
        granted += bool(seen & grants)
    assert private > N // 5 and granted > N // 60, (private, granted)


def test_r13_a_local_only_note_reaches_only_the_owners_own_readers() -> None:
    added = 0
    for c in cases(13):
        policy, label = c.policy, c.label()
        globs = c.overlay.get("local_only_add") if isinstance(c.overlay, dict) else None
        if isinstance(globs, list) and all(isinstance(g, str) for g in globs) and _keeps(globs, c.rel):
            assert label.local_only, fail(c, "R13", "a local_only_add path isn't local-only")
            added += label.visibility == "normal"
        if label.local_only:
            seen = seen_by(label, policy)
            assert seen <= {"owner", "autonomous"} | _trusted(c), fail(c, "R13", f"seen by {sorted(seen)}")
    assert added > N // 100, added


def test_r13_the_sync_keeps_home_every_file_the_label_calls_local_only() -> None:
    kept = 0
    for c in cases(13):
        if c.label().local_only:
            assert LocalOnlyRules.build([c.policy], ()).refused(c.rel), fail(c, "R13", "the sync would upload it")
            kept += 1
    assert kept > N // 100, kept


def test_r14_a_delegate_scope_keeps_out_every_delegate_it_does_not_name() -> None:
    kept_out = 0
    for c in cases(14):
        if c.fm is None or "delegate_scope" not in c.fm or c.unreadable:
            continue
        value = c.fm["delegate_scope"]
        well_formed = isinstance(value, list) and all(re.fullmatch(r"[a-z0-9][a-z0-9-]*", v) for v in value)
        named = set(value) if well_formed else set()
        label = c.label()
        assert label.delegate_scope is not None and set(label.delegate_scope) == named, fail(c, "R14", repr(label))
        for policy in (c.policy, _everyone_trusted(c.policy)):
            seen = {r.removeprefix("delegate:") for r in seen_by(label, policy) if r.startswith("delegate:")}
            assert seen <= named, fail(c, "R14", f"seen by {sorted(seen)}")
        unscoped = c.label(text=render({k: v for k, v in c.fm.items() if k != "delegate_scope"}))
        kept_out += len(seen_by(unscoped, c.policy)) > len(seen_by(label, c.policy))
    assert kept_out > N // 60, kept_out


# ----- R15: another spelling of a path ---------------------------------------------------------


def _spellings(rel: str, rnd: random.Random) -> list[str]:
    out = [_swap_case(rel, rnd), rel.upper(), rel.title(), unicodedata.normalize("NFD", rel)]
    return [s for s in dict.fromkeys(out) if s != rel]


def test_r15_another_spelling_of_a_path_never_exposes_more() -> None:
    checked = 0
    for c in cases(15):
        # The rules name lower-case, composed paths (a corpus overlay that doesn't is left out).
        if any(g != _plain(g) for g in _globs_in(c.overlay)):
            continue
        rel = _plain(c.rel)
        named = classify(rel, c.text, c.policy)
        for spelled in _spellings(rel, random.Random(c.seed)):
            checked += 1
            label = classify(spelled, c.text, c.policy)
            wider = _wider(named, label, c.policy, c.policy)
            assert wider is None, fail(c, "R15", f"{spelled!r}: {wider}")
            assert label.visibility == "private" or named.visibility == "normal", fail(c, "R15", f"{spelled!r} normal")
            assert label.local_only or not named.local_only, fail(c, "R15", f"{spelled!r} not local-only")
            assert CEILING_LEVELS.index(label.ceiling) <= CEILING_LEVELS.index(named.ceiling), fail(c, "R15", spelled)
    assert checked > N


def test_r15_what_keeps_a_file_in_matches_an_accent_in_either_form() -> None:
    composed, decomposed = ("knowledge-base/topics/caf\u00e9", "knowledge-base/topics/cafe\u0301")
    for glob, folder in ((composed, decomposed), (decomposed, composed), (composed.upper(), decomposed)):
        rel = f"{folder}/menu.md"
        assert classify(rel, None, build({"local_only_add": [f"{glob}/**"]}, frozenset())).local_only
        private = {"visibility_defaults": [{"glob": f"{glob}/**", "visibility": "private"}]}
        assert classify(rel, None, build(private, frozenset())).visibility == "private"
        never = {"delegates": {"duet": {"never": [f"{glob}/**"]}}}
        assert "delegate:duet" not in seen_by(classify(rel, None, build(never, frozenset())), build(never, frozenset()))


def test_r15_what_lets_a_file_out_matches_only_its_own_spelling() -> None:
    kb = "knowledge-base"
    policy = build(
        {
            "visibility_defaults": [{"glob": f"{kb}/personal/open/**", "visibility": "normal"}],
            "federation": {"enabled": True},
            "federation_defaults": [
                {"glob": f"{kb}/projects/widget/**", "scope": ["person:priya@example.com"]},
                {"glob": f"{kb}/projects/**", "scope": "org"},
            ],
        },
        frozenset(),
    )
    assert classify(f"{kb}/personal/open/x.md", None, policy).visibility == "normal"
    assert classify(f"{kb}/personal/Open/x.md", None, policy).visibility == "private"
    assert classify(f"{kb}/projects/widget/x.md", None, policy).federation_scope == ("person:priya@example.com",)
    assert classify(f"{kb}/projects/Widget/x.md", None, policy).federation_scope == "none"  # not the wider org
    assert classify(f"{kb}/projects/other/x.md", None, policy).federation_scope == "org"
    assert not classify(".scout-state/schedule.yaml", None, policy).local_only
    assert classify(".scout-state/Schedule.yaml", None, policy).local_only


# ----- R16: an entry that names a folder -------------------------------------------------------


def _folder_forms(rel: str, rnd: random.Random) -> tuple[str, list[str]]:
    """A folder ``rel`` is under (or ``rel`` itself), and entries that name it without a trailing ``/**``."""
    parts = rel.split("/")
    named = parts[: rnd.randint(1, len(parts))]
    folder = "/".join(named)
    starred = [*named]
    if len(starred) > 1:
        starred[rnd.randrange(len(starred) - 1)] = "*"
    forms = [folder, f"{folder}/", "/".join(starred), f"**/{named[-1]}", f"**/{named[-1]}/", _swap_case(folder, rnd)]
    return folder, list(dict.fromkeys(forms))


def _sharing(**keys: Any) -> dict[str, Any]:
    return {"federation": {"enabled": True}, **keys}


_ORG = {"glob": "knowledge-base/**", "scope": "org"}


def test_r16_what_keeps_a_file_in_takes_in_everything_under_the_path_it_names() -> None:
    under = shareable = 0
    for c in cases(16):
        rnd = random.Random(c.seed)
        folder, forms = _folder_forms(c.rel, rnd)
        under += folder != c.rel
        for entry in forms:

            def label(overlay: dict[str, Any], text: str | None = c.text, rel: str = c.rel) -> Label:
                return classify(rel, text, build(overlay, frozenset({"duet"})))

            local_only = {"local_only_add": [entry]}
            assert label(local_only).local_only, fail(c, "R16", f"local_only_add {entry!r}")
            assert not visible_to(label(local_only), "elsewhere", None), fail(c, "R16", f"elsewhere past {entry!r}")
            assert LocalOnlyRules.build([build(local_only, frozenset())], ()).refused(c.rel), fail(c, "R16", entry)
            private = {"visibility_defaults": [{"glob": entry, "visibility": "private"}]}
            assert label(private, None).visibility == "private", fail(c, "R16", f"private default {entry!r}")
            assert label({"shared_files_add": [entry]}).shared_file, fail(c, "R16", f"shared_files_add {entry!r}")
            never = {"delegates": {"duet": {"include_private": True, "profile": "owner", "never": [entry]}}}
            assert not visible_to(label(never), "delegate:duet", build(never, frozenset({"duet"}))), fail(
                c, "R16", f"never {entry!r}"
            )
            ceiling = _sharing(federation_defaults=[_ORG], federation_ceilings=[{"glob": entry, "ceiling": "none"}])
            assert label(ceiling, None).ceiling == "none", fail(c, "R16", f"ceiling none {entry!r}")
            for scope in ("none", "org"):  # it takes the scope behind it away, and gives none unless spelled
                front = _sharing(federation_defaults=[{"glob": entry, "scope": scope}, _ORG])
                given = label(front, None).federation_scope
                assert given == "none" or (scope == "org" and glob_match(entry, c.rel)), fail(c, "R16", f"{front!r}")
            shareable += label(_sharing(federation_defaults=[_ORG]), None).federation_scope == "org"
    assert under > N // 2 and shareable > N // 10, (under, shareable)


def test_r16_what_lets_a_file_out_never_reaches_under_the_path_it_names() -> None:
    """An entry that lets a file out, put in front, changes nothing for a file under the path it names: every label
    and every reader is as it was without it, or narrower."""
    loosened = 0
    for c in cases(17):
        rnd = random.Random(c.seed)
        _, forms = _folder_forms(c.rel, rnd)
        base = copy.deepcopy(c.overlay) if isinstance(c.overlay, dict) else {}
        for key in ("visibility_defaults", "federation_ceilings", "federation_defaults"):
            if not isinstance(base.get(key), list):
                base[key] = []
        private = [{"glob": "knowledge-base/**", "visibility": "private"}, *base["visibility_defaults"]]
        base["visibility_defaults"] = rnd.choice((base["visibility_defaults"], private))
        before = c.label(overlay=base)
        for entry in forms:
            if glob_match(entry, c.rel):  # it spells this very file, so it may let it out
                continue
            loosened += 1
            for key, value in (
                ("visibility_defaults", {"glob": entry, "visibility": "normal"}),
                ("federation_ceilings", {"glob": entry, "ceiling": "org"}),
                ("federation_defaults", {"glob": entry, "scope": "org"}),
                ("federation_defaults", {"glob": entry, "scope": ["person:priya@example.com"]}),
            ):
                wider = {**base, key: [value, *base[key]]}
                after = c.label(overlay=wider)
                why = _wider(before, after, build(base, c.trusted), build(wider, c.trusted))
                assert why is None, fail(c, "R16", f"{key} {value!r}: {why}")
                assert CEILING_LEVELS.index(after.ceiling) <= CEILING_LEVELS.index(before.ceiling), fail(c, "R16", key)
    assert loosened > N


@pytest.mark.parametrize(
    ("entry", "rel", "taken"),
    [
        ("notes/health", "notes/health", True),
        ("notes/health", "notes/health/knee.md", True),
        ("notes/health/", "notes/health/2026/knee.md", True),
        ("notes/health//", "notes/health/knee.md", True),
        ("Notes/Health", "notes/health/knee.md", True),
        ("notes/health", "notes/healthy/knee.md", False),
        ("notes/health", "notes/health.md", False),
        ("health", "notes/health/knee.md", False),  # from the vault's root, as every entry is
        ("*/health", "notes/health/knee.md", True),
        ("*/health", "notes/old/health/knee.md", False),
        ("**/health", "notes/old/health/a/knee.md", True),
        ("**/health", "health/knee.md", True),
        ("n?tes/health", "n\u00f6tes/health/knee.md", True),
        ("TRADING.md", "TRADING.md", True),
        ("TRADING.md", "notes/TRADING.md", False),
        ("notes/[old]", "notes/[old]/knee.md", True),  # a bracket is itself
        ("notes/[old]", "notes/o/knee.md", False),
        ("notes/health", "notes/health/a\nb.md", True),
        # A wildcard in the last segment: what it spells and no more.
        ("notes/*", "notes/a.md", True),
        ("notes/*", "notes/health/knee.md", False),
        ("notes/*/", "notes/health/knee.md", False),
        ("notes/health*", "notes/health-old/knee.md", False),
        ("notes/health?", "notes/healthy/knee.md", False),
        ("/", "notes/a.md", False),
        ("", "notes/a.md", False),
    ],
)
def test_r16_what_an_entry_names(entry: str, rel: str, taken: bool) -> None:
    assert covers(entry, rel) is taken
    assert classify(rel, None, build({"local_only_add": [entry]}, frozenset())).local_only is taken
