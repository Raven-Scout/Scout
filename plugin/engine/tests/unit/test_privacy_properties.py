"""The rules ``scout/kb/privacy.py`` must always keep, checked on generated inputs.

The module docstring of :mod:`scout.kb.privacy` lists the rules (R1 to R11) in words. Each test here
checks one rule on thousands of (path, frontmatter, policy, reader) cases built by a seeded
``random.Random``, so a failure names its seed and reproduces exactly. The cases start from the
contract corpus (``privacy-corpus.json``: its paths, frontmatter and overlays) and from the engine
default's own globs, then vary them: odd visibility values, broken frontmatter, ``shared:`` and
``delegate:`` sources, delegates with every flag, case-changed paths.

``test_kb_privacy.py`` and ``test_privacy_corpus.py`` pin exact labels for chosen inputs. These tests
pin no label: they check that whatever label comes out keeps the rules. A rule that fails here is a
privacy bug to report, never a reason to weaken the rule (or this file) to make it pass.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import random
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from scout.kb import privacy
from scout.kb.lint_config import glob_match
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
    scope_widens,
    visible_to,
)

CORPUS = Path(__file__).resolve().parent.parent / "fixtures" / "contract" / "privacy-corpus.json"
_CASES: list[dict[str, Any]] = json.loads(CORPUS.read_text(encoding="utf-8"))

# How many generated cases each property sees. Enough to reach every branch of the classifier many
# times over; small enough that the file runs in a few seconds.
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
            out.append("q")
            i += 1
        else:
            out.append(glob[i])
            i += 1
    path = "".join(out).strip("/").replace("//", "/")
    if rnd.random() < 0.5 and not path.endswith((".md", ".json", ".yaml")):
        path = f"{path}/{rnd.choice(_NAMES)}"
    return path


def _swap_case(path: str, rnd: random.Random) -> str:
    return "".join(c.swapcase() if c.isalpha() and rnd.random() < 0.3 else c for c in path)


def gen_path(rnd: random.Random) -> str:
    roll = rnd.random()
    if roll < 0.3:
        return rnd.choice(_CORPUS_PATHS)
    if roll < 0.6:
        return _path_from_glob(rnd.choice(_GLOBS), rnd)
    parts = [rnd.choice(_SEGMENTS) for _ in range(rnd.randint(0, 4))]
    return "/".join([*parts, rnd.choice(_NAMES)])


_VALUES: dict[str, tuple[Any, ...]] = {
    "visibility": ("normal", "private", "PRIVATE", " Normal ", "secret", "yes", True, 3, None, ["private"]),
    "federation_scope": (
        "none",
        "org",
        "Org",
        ["person:priya@example.com"],
        ["person:Priya@Example.com", "group:eng"],
        ["group:eng"],
        [],
        ["not-a-principal"],
        "everyone",
        7,
    ),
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


def gen_text(rnd: random.Random) -> str | None:
    roll = rnd.random()
    if roll < 0.08:
        return None
    if roll < 0.12:
        return ""
    if roll < 0.2:
        return rnd.choice(_BROKEN)
    if roll < 0.4:
        return rnd.choice(_CORPUS_TEXTS)
    return render(gen_frontmatter(rnd))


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
                entry["never"] = [rnd.choice(_GLOBS + ["knowledge-base/finance/**", "**/*.txt"]) for _ in range(2)]
            if rnd.random() < 0.2:
                entry["ignore_sync_only"] = True
            out[d] = entry
    return out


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
                ("knowledge-base/finance/**", "knowledge-base/projects/**", "knowledge-base/topics/**", "**/x.md")
            )
        ]
    if rnd.random() < 0.3:
        overlay["visibility_defaults"] = [
            {"glob": rnd.choice(("knowledge-base/projects/**", "knowledge-base/personal/**")), "visibility": v}
            for v in rnd.sample(("normal", "private", "odd"), 2)
        ]
    if rnd.random() < 0.5:
        overlay["federation"] = {"enabled": rnd.choice((True, True, False, "yes"))}
    if rnd.random() < 0.4:
        overlay["federation_ceilings"] = [
            {
                "glob": rnd.choice(("knowledge-base/projects/**", "knowledge-base/**", "knowledge-base/sources/**")),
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
        overlay["shared_files_add"] = ["knowledge-base/topics/**"]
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

    @property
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
        yield Case(
            seed=seed * 1_000_003 + i,
            rel=gen_path(rnd),
            text=gen_text(rnd),
            overlay=overlay,
            trusted=trusted,
            unreadable=rnd.random() < 0.03,
        )


def full(label: Label) -> tuple[Any, ...]:
    """Every field of a label, the ``compare=False`` ones (which decide delegate visibility) included."""
    return dataclasses.astuple(label)


def seen_by(label: Label, policy: Policy) -> frozenset[str]:
    return frozenset(r for r in READERS if visible_to(label, r, policy))


def fail(case: Case, rule: str, detail: str) -> str:
    return f"{rule} broken (seed {case.seed}): rel={case.rel!r} text={case.text!r} overlay={case.overlay!r} " + detail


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


def test_r4_sharing_stays_inside_the_ceiling_and_the_notes_own_ask() -> None:
    for c in cases(4):
        policy = c.policy
        label = c.label()
        scope = label.federation_scope
        assert cap_scope(scope, label.ceiling) == scope, fail(c, "R4", f"{scope!r} past ceiling {label.ceiling}")
        if not policy.federation_enabled:
            assert scope == "none" and label.federation_source == "disabled", fail(c, "R4", repr(label))
        facts = note_facts(c.text, unreadable=c.unreadable)
        if facts.state == "ok":
            default = privacy.first_default(policy, c.rel)
            wanted = facts.declared if facts.declared_present else (default.scope if default else "none")
            assert not scope_widens(wanted, scope), fail(c, "R4", f"{scope!r} wider than asked {wanted!r}")
            if facts.declared_present and facts.declared == "none":
                assert scope == "none", fail(c, "R4", "federation_scope: none was overridden")
        # The ceiling a label carries is never above the engine's folder ceiling.
        engine = folder_ceiling(policy_from_overlay(None), c.rel, facts.kind)
        assert CEILING_LEVELS.index(label.ceiling) <= CEILING_LEVELS.index(engine), fail(c, "R4", label.ceiling)


def test_r4_cap_scope_only_narrows() -> None:
    rnd = random.Random(44)
    scopes: list[Any] = ["none", "org"]
    for value in _VALUES["federation_scope"]:
        parsed = privacy._parse_federation_scope(value)
        if parsed is not None:
            scopes.append(parsed)
    for _ in range(500):
        s = rnd.choice(scopes)
        for lo, hi in (
            (a, b) for a in CEILING_LEVELS for b in CEILING_LEVELS if CEILING_LEVELS.index(a) <= CEILING_LEVELS.index(b)
        ):
            capped = cap_scope(s, hi)
            assert not scope_widens(s, capped)
            assert cap_scope(capped, hi) == capped
            assert not scope_widens(capped, cap_scope(s, lo)), (s, lo, hi)


# ----- R5: marking a note private never exposes more -------------------------------------------


def _wider(before: Label, after: Label, policy_before: Policy, policy_after: Policy) -> str | None:
    """Why ``after`` exposes more than ``before``, or None."""
    more = seen_by(after, policy_after) - seen_by(before, policy_before)
    if more:
        return f"now seen by {sorted(more)}"
    if scope_widens(before.federation_scope, after.federation_scope):
        return f"scope {before.federation_scope!r} -> {after.federation_scope!r}"
    return None


def test_r5_marking_a_note_private_or_unshared_never_exposes_more() -> None:
    for c in cases(5):
        rnd = random.Random(c.seed)
        fm = gen_frontmatter(rnd)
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
    ov["local_only_add"] = [*(ov.get("local_only_add") or []), rnd.choice(_GLOBS + ["knowledge-base/**", "**"])]


def _prepend_private_default(ov: dict[str, Any], rnd: random.Random) -> None:
    glob = rnd.choice(["knowledge-base/**", "knowledge-base/projects/**", "**", *_GLOBS])
    ov["visibility_defaults"] = [{"glob": glob, "visibility": "private"}, *(ov.get("visibility_defaults") or [])]


def _prepend_ceiling_none(ov: dict[str, Any], rnd: random.Random) -> None:
    glob = rnd.choice(["knowledge-base/**", "knowledge-base/projects/**", "knowledge-base/sources/**", "**"])
    ov["federation_ceilings"] = [{"glob": glob, "ceiling": "none"}, *(ov.get("federation_ceilings") or [])]


def _federation_off(ov: dict[str, Any], rnd: random.Random) -> None:
    ov["federation"] = {"enabled": False}


def _delegates(ov: dict[str, Any]) -> dict[str, Any]:
    d = ov.get("delegates")
    return d if isinstance(d, dict) else {}


def _add_never(ov: dict[str, Any], rnd: random.Random) -> None:
    for entry in _delegates(ov).values():
        if isinstance(entry, dict):
            entry["never"] = [*(entry.get("never") or []), rnd.choice([*_GLOBS, "knowledge-base/**", "**/*.md"])]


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


def test_r7_no_overlay_widens_the_engine_default() -> None:
    engine = policy_from_overlay(None)
    for c in cases(7):
        p = c.policy
        assert p.local_only_always == engine.local_only_always, fail(c, "R7", "local_only.always moved")
        assert p.sync_allow == engine.sync_allow, fail(c, "R7", "sync_allow moved")
        assert p.visibility_forced_private == engine.visibility_forced_private, fail(c, "R7", "forced moved")
        assert set(engine.local_only) <= set(p.local_only), fail(c, "R7", "local_only.default lost a path")
        assert engine.shared_surfaces <= p.shared_surfaces, fail(c, "R7", "a shared surface became owner_only")
        assert not (p.owner_only_surfaces & engine.shared_surfaces), fail(c, "R7", "surface in both classes")
        rnd = random.Random(c.seed)
        rels = [c.rel, *(_path_from_glob(r.glob, rnd) for r in engine.federation_ceilings)]
        for rel in rels:
            for kind in ("meeting", "thread", "topic", None):
                assert CEILING_LEVELS.index(folder_ceiling(p, rel, kind)) <= CEILING_LEVELS.index(
                    folder_ceiling(engine, rel, kind)
                ), fail(c, "R7", f"overlay ceiling above the engine's at {rel!r} kind {kind!r}")


# ----- R8: readers nest ------------------------------------------------------------------------


def _from_agents_case_gap(rel: str) -> bool:
    """A path under ``from-agents/`` in another case (``knowledge-base/From-Agents/…``): KNOWN GAP, see
    :func:`test_r8_known_gap_from_agents_in_another_case`. The generated R8 check skips only these paths, and only
    for the one assertion that gap breaks; remove this once that test passes."""
    return privacy.under_from_agents(rel) and not rel.startswith(privacy.FROM_AGENTS)


@pytest.mark.xfail(
    strict=True,
    reason="known gap, not fixed here: holds_delegate() matches from-agents/ case-sensitively, "
    "under_from_agents() case-insensitively, so an unpromoted agent note at a case-variant path is hidden "
    "from autonomous runs but shown to every listed delegate and to elsewhere",
)
def test_r8_known_gap_from_agents_in_another_case() -> None:
    policy = policy_from_overlay({"delegates": {"duet": {}}})
    label = classify("knowledge-base/From-Agents/duet/x.md", "---\nname: x\n---\n", policy)
    assert not visible_to(label, "autonomous", policy)  # treated as an unaccepted agent note...
    assert not visible_to(label, "delegate:duet", policy)  # ...so no delegate should see it either
    assert not visible_to(label, "elsewhere", policy)


def test_r8_readers_nest_and_strangers_see_nothing() -> None:
    for c in cases(8):
        policy = c.policy
        label = c.label()
        seen = seen_by(label, policy)
        assert "owner" in seen, fail(c, "R8", "the owner can't see a file")
        if "elsewhere" in seen and not _from_agents_case_gap(c.rel):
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
    for c in cases(9):
        policy = c.policy
        widest = _everyone_trusted(policy)
        label = c.label()
        delegates = [f"delegate:{d.id}" for d in policy.delegates]
        plumbing = privacy._plumbing(policy, c.rel)
        kept = (
            plumbing
            or any(glob_match(g, c.rel) for g in DELEGATE_NEVER)
            or privacy.agent_text(c.rel)
            or label.shared_source
            or label.delegate_source
        )
        if kept:
            for p in (policy, widest):
                assert not any(visible_to(label, r, p) for r in delegates), fail(c, "R9", "a delegate sees it")
            assert not visible_to(label, "elsewhere", policy), fail(c, "R9", "elsewhere sees it")
        if privacy.agent_text(c.rel):
            assert seen_by(label, widest) == {"owner"}, fail(c, "R9", "agent text seen by someone but the owner")
        # The phone inbox stays home even for a note there that calls itself normal.
        rnd = random.Random(c.seed)
        inbox = _path_from_glob(rnd.choice(DELEGATE_NEVER), rnd)
        inbox_label = classify(inbox, render({"visibility": "normal"}), policy)
        assert seen_by(inbox_label, widest) <= {"owner", "autonomous"}, fail(c, "R9", f"inbox {inbox!r} seen")
        for rule in widest.delegates:
            if privacy.never_matches(rule, c.rel):
                assert not visible_to(label, f"delegate:{rule.id}", widest), fail(c, "R9", f"never of {rule.id}")


def test_r9_a_never_glob_holds_under_any_case_of_the_path() -> None:
    checked = 0
    for c in cases(19, N // 2):
        rnd = random.Random(c.seed)
        glob = rnd.choice([*_GLOBS, "knowledge-base/finance/**", "knowledge-base/Personal/**"])
        rel = _path_from_glob(glob, rnd)
        if not glob_match(glob, rel):
            continue
        checked += 1
        overlay = {"delegates": {"duet": {"include_private": True, "profile": "owner", "never": [glob]}}}
        policy = build(overlay, frozenset({"duet"}))
        for spelled in (rel, _swap_case(rel, rnd), rel.upper(), rel.lower()):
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
        fm = gen_frontmatter(rnd)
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
