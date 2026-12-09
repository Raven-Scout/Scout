"""The vault eval's five arms and what each one's working folder holds.

Each arm gets a folder that physically holds only its corpus, so an arm can't reach the
other's files even by accident:

- **N, notes only**: the vault at ``as_of_sha`` (files backend), no raw sources.
- **S, sources only**: just ``raw-sources/`` for the item's cut; no vault, no ``scoutctl``.
- **NS, notes + sources**: the vault at ``as_of_sha`` with ``raw-sources/`` beside it.
- **G, notes + sources + graph**: NS on the RelateDB backend, with the pilot's graph
  commands named in the prompt (the pilot's arm B instructions).
- **K, keyword baseline**: no agent and no tools; the top BM25 passages from notes and
  sources pasted into one prompt.

The prompt is held fixed across arms apart from the lines that say what corpus is there
(and G's graph commands).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from pathlib import Path

from ..arms import ARM_A, ARM_B_BRAIN_OVERLAY, ArmSpec

_RAW_LINE = (
    "The raw sources are in `raw-sources/`: meeting transcripts, Slack threads, mail threads, Linear issues "
    "and GitHub pull requests, one file per record. `raw-sources/INDEX.jsonl` maps each reference "
    "(a Slack permalink, a Linear key such as PROJ-1234, a GitHub link, a `granola:` or `gmail:` id) to its "
    "file. Search them with `rg` or `grep` and read them with `Read`."
)
_NOTES_LINE = (
    "Scout's notes are in `knowledge-base/` and `action-items/`. Read them with `scripts/scoutctl kb` "
    '(`search "<words>"`, `read <path>`, `resolve "<name>"`, `related "<name>"`) or with `Read` on a file.'
)
_LINK_LINE = (
    "A note's Granola, Slack, Linear, mail and GitHub references resolve to files in `raw-sources/` "
    "through `raw-sources/INDEX.jsonl`, so a note can lead you to the original."
)


@dataclasses.dataclass(frozen=True)
class VaultArm:
    id: str
    slug: str
    description: str
    notes: bool
    sources: bool
    graph: bool = False
    agentic: bool = True

    @property
    def needs_vault(self) -> bool:
        return self.notes

    def track_r_spec(self) -> ArmSpec:
        """The pilot's backend arm this arm stages on its vault folder."""
        if self.graph:
            return ArmSpec(
                id=self.id.lower(),
                slug=self.slug,
                description=self.description,
                backend_kind="relate",
                precompute_graph_context=False,
                brain_overlay=ARM_B_BRAIN_OVERLAY,
            )
        return dataclasses.replace(ARM_A, id=self.id.lower(), slug=self.slug, description=self.description)

    def corpus_lines(self) -> str:
        lines: list[str] = []
        if self.notes:
            lines.append(_NOTES_LINE)
        if self.sources:
            lines.append(_RAW_LINE)
        if self.notes and self.sources:
            lines.append(_LINK_LINE)
        if self.graph:
            lines.append(ARM_B_BRAIN_OVERLAY.strip())
        return "\n\n".join(lines)


ARM_N = VaultArm("N", "notes", "Scout's notes only", notes=True, sources=False)
ARM_S = VaultArm("S", "sources", "raw sources only", notes=False, sources=True)
ARM_NS = VaultArm("NS", "notes+sources", "notes with the raw sources they came from", notes=True, sources=True)
ARM_G = VaultArm("G", "notes+sources+graph", "NS plus the RelateDB graph", notes=True, sources=True, graph=True)
ARM_K = VaultArm("K", "keyword", "one-shot BM25 passages from both corpora", notes=True, sources=True, agentic=False)

VAULT_ARMS: dict[str, VaultArm] = {a.id: a for a in (ARM_N, ARM_S, ARM_NS, ARM_G, ARM_K)}
DEFAULT_ARMS = "N,S,NS,G,K"


def parse_vault_arms(raw: str) -> tuple[VaultArm, ...]:
    tokens = [t.strip().upper() for t in raw.split(",") if t.strip()]
    if not tokens:
        raise ValueError("--arms needs at least one arm (N, S, NS, G, K)")
    out: list[VaultArm] = []
    for tok in tokens:
        arm = VAULT_ARMS.get(tok)
        if arm is None:
            raise ValueError(f"unknown arm {tok!r} (arms: {', '.join(VAULT_ARMS)})")
        if arm in out:
            raise ValueError(f"arm {tok} listed twice")
        out.append(arm)
    return tuple(out)


_READ_ONLY_SHELL = ("rg", "grep", "ls", "cat", "head", "tail", "wc", "find", "sort", "uniq", "cut", "jq", "true")


def sources_allowed_tools(folder: Path) -> list[str]:
    """Arm S's tools: read and search inside its folder; no ``scoutctl``, no git, no Python."""
    roots = list(dict.fromkeys([f"/{folder.resolve()}", f"/{folder}"]))
    return [*(f"Read({r}/**)" for r in roots), "Glob", "Grep", *(f"Bash({t} *)" for t in _READ_ONLY_SHELL)]


NO_TOOLS: Sequence[str] = ("Bash(true)",)


def build_prompt(arm: VaultArm, item_id: str, question: str, *, passages: str = "") -> str:
    """The answering prompt: fixed text, the arm's corpus lines, the question and the reply format."""
    if arm.agentic:
        where = "using only the files in your current working directory"
        corpus = arm.corpus_lines()
    else:
        where = "using only the passages below"
        corpus = "Passages (from Scout's notes and the raw sources, best match first):\n\n" + (passages or "(none)")
    return (
        f"You are answering a question about the owner's work, {where}.\n"
        "- Ground every claim in what you read; never guess from outside knowledge.\n"
        "- Do not modify any file.\n"
        "- Where sources disagree, the newest one wins; say which you relied on.\n"
        "- If what you can read does not settle the answer, say plainly that you cannot confirm it.\n\n"
        f"{corpus}\n\n"
        f"Question ({item_id}):\n{question}\n\n"
        "Reply in exactly these two sections:\n"
        "Answer: <the direct answer, or that you cannot confirm it>\n"
        "Citations: <comma-separated note paths (knowledge-base/...) or raw references "
        "(for example linear:PROJ-1234 or raw-sources/slack/<file>.md) that hold the answer, or none>\n"
    )
