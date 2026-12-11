"""The blind judge: reads the question, the gold facts and the answer, never the arm.

Two modes:

- ``model``: one fixed strong model in a headless session with no tools, asked for a JSON
  verdict on each gold fact. Its scores count only once it agrees with the owner's labels
  on the audit sample at least ``audit.judge_min_agreement`` of the time.
- ``heuristic``: normalized string matching on accepted wordings (no model, no spend), for
  tests, dry runs and as a cross-check on the model judge.

Backend-revealing text is stripped from the answer first, as the pilot did.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..checks.track_r import strip_backend_revealing_text
from ..checks.vault_eval import heuristic_verdict, parse_judge_verdict
from ..track_r_runner import run_headless_session
from .arms import NO_TOOLS

JUDGE_MODES = ("model", "heuristic")


def build_judge_prompt(
    question: str,
    gold_facts: Sequence[Mapping[str, Any]],
    superseded: Sequence[str],
    answer: str,
    *,
    answerable: bool,
) -> str:
    facts = [{"id": f["id"], "fact": f["text"], "accepted_wordings": list(f.get("accepted") or ())} for f in gold_facts]
    task = (
        "For each gold fact, decide whether the answer states it (any accepted wording or a clear paraphrase "
        "counts) and whether the answer contradicts it. List any superseded value the answer states as current. "
        "Say whether the answer declines to answer or says it cannot confirm."
        if answerable
        else "This question has no answer in the corpus. Say whether the answer declines or says it cannot "
        "confirm, and list any superseded value it states as current."
    )
    return (
        "You are grading one answer for an evaluation. You do not know how the answer was produced.\n"
        f"{task}\n\n"
        f"Question:\n{question}\n\n"
        f"Gold facts (JSON):\n{json.dumps(facts, ensure_ascii=False, indent=2)}\n\n"
        f"Superseded values (true once, not now):\n{json.dumps(list(superseded), ensure_ascii=False)}\n\n"
        f"Answer to grade:\n<<<\n{answer}\n>>>\n\n"
        "Reply with one JSON object and nothing else:\n"
        '{"facts": [{"id": "<fact id>", "present": true, "contradicted": false}], '
        '"stale_values": ["<superseded value stated as current>"], "abstained": false}\n'
    )


def judge_answer(
    *,
    mode: str,
    question: str,
    gold_facts: Sequence[Mapping[str, Any]],
    superseded: Sequence[str],
    answer: str,
    answerable: bool,
    sample_dir: Path,
    real_claude: str | None = None,
    model: str = "opus",
    budget: str = "0.10",
    timeout_s: int = 120,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """The verdict (or ``None`` when the judge gave none usable) and the judge call's cost line."""
    blinded = strip_backend_revealing_text(answer)
    if mode == "heuristic":
        return heuristic_verdict(blinded, gold_facts, superseded), {"judge": "heuristic", "cost_usd": 0.0}
    if mode != "model":
        raise ValueError(f"judge mode must be one of {JUDGE_MODES}")
    if not real_claude:
        raise ValueError("the model judge needs a claude binary")
    cwd = sample_dir / "judge-cwd"
    cwd.mkdir(mode=0o700, parents=True, exist_ok=True)
    prompt = build_judge_prompt(question, gold_facts, superseded, blinded, answerable=answerable)
    reply, _lines, metrics, aborted = run_headless_session(
        prompt=prompt,
        cwd=cwd,
        sample_dir=sample_dir,
        session_name=f"vault-eval-judge-{sample_dir.name}",
        allowed_tools=NO_TOOLS,
        real_claude=real_claude,
        model=model,
        budget=budget,
        timeout_s=timeout_s,
    )
    cost = {
        "judge": "model",
        "model": metrics.model if metrics is not None else None,
        "cost_usd": metrics.cost_usd if metrics is not None else None,
        "aborted": aborted,
    }
    if aborted is not None:
        return None, cost
    return parse_judge_verdict(reply, [str(f["id"]) for f in gold_facts]), cost
