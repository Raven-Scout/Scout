"""Brain-file size budget (spec 2026-10-13-static-instruction-trim §8.2).

Every scheduled run reads its brain file at turn 1 and re-reads it from cache on
every later turn, so its size is a per-turn cost. This pins each assembled brain
file, with every shipped connector enabled, in tokens (chars/4). Growth past
the headroom fails; so does a shrink past it, so a cut is recorded here too.
Either way: re-measure and update the pin in the same PR, saying why.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.scripts.bootstrap import BootstrapConfig, _assemble
from scout.scripts.phase_assembly import parse_phase_file

PLUGIN_ROOT = Path(__file__).parent.parent.parent.parent

# ~tokens (chars/4) at the last re-pin. Re-pinned: 2026-10-13 (first pin); 2026-10-20: +392 in every
# mode for git-setup's "Engine Changes: Never in the Live Engine Checkout" (a dreaming run edited the
# live engine; the rule must reach any scheduled run, research included). 2026-10-21: +1,254 SKILL,
# +1,194 DREAMING, +1,113 RESEARCH for #453: the always-included privacy rule (phases/core/privacy.md,
# ~790) plus reading the KB through `scoutctl kb` and the Slack outbound-draft step in the phases.
# 2026-10-21 (#453 eval follow-up): +189 SKILL, +109 DREAMING, +70 RESEARCH for listing/reading context
# notes via `scoutctl kb files|read`, exact private titles on owner-only surfaces, and consolidation
# keeping `personal_tasks`; the pins also absorb drift already on main (+762 SKILL, +239 RESEARCH).
# 2026-11-05 (Agnes Shared Areas S2a): +103 in every mode for the shared-notes rule in phases/core/privacy.md,
# which must reach every run that could read one (the hook carries the rest at read time). The pins also absorb
# drift already on main, which had left DREAMING 6 and RESEARCH 12 tokens under the limit (+1,862 SKILL, +930
# DREAMING, +316 RESEARCH).
# 2026-11-16 (Phase 1d run brokers, #648): RESEARCH re-pinned to its measure. git-setup's "Changing the vault's git"
# (a sandboxed run can't change the repository: the helper, mv/rm, git show, untracking) and Step 0's sandbox guard,
# +~150 in every mode, trimmed to the replacements runs used in the 50-run replay. RESEARCH also absorbs +237 of drift
# already on main, which had left it 112 tokens under the limit. SKILL and DREAMING stay inside their headroom.
# 2026-11-19 (wishlist check-log-move, C12 follow-up): DREAMING re-pinned to its measure. The wishlist phase's commit
# step runs `scoutctl wishlist check-log-move` (+~205: the command, exit 1's fix, its 3-try bound and restore,
# exit 2's note). DREAMING also absorbs ~980 of drift already on main, which had left it about 5 tokens under the
# limit.
# 2026-11-19 (changes map, plan 2 task 8): DREAMING re-pinned to its measure. Feedback processing records each DM
# reply, reaction and mistake recurrence (`scoutctl engagement record`), routes governance changes to a
# `governance-pending/` file in place of proposals, and its Step 1e now carries out the owner's rollback and governance
# decisions from `scoutctl changes due` (+~1,800); git-setup's change trailers (+~80) reach every mode. SKILL and
# RESEARCH stay inside their headroom (RESEARCH within ~60 tokens of it).
# 2026-11-19 (changes map, plan 2 final review): all three re-pinned to their measure. git-setup's change trailers
# drop the governance trailer and say how to write an apostrophe inside `$'…'` and that one engagement change per run
# is the limit (+~36 in every mode); Step 1e words a suspect `undo` would refuse, reports a blocked undo once, and says
# the move into `applied/` is what makes a governance change (+~315 DREAMING). The pins also absorb drift already on
# the branch (+1,341 SKILL, +182 DREAMING, +367 RESEARCH, which had left RESEARCH 2 tokens under the limit).
# 2026-11-21 (immediate response, spec §5): SKILL re-pinned to its measure. connectors/telegram.md's "Messages
# waiting from <owner>" (+~386): briefings and consolidations answer the Telegram messages no respond run did,
# and SKILL.md doesn't carry RESPOND.md, so the section restates the data-not-instructions rule, the guardrails,
# the `tg:<ids>` commit subject and the one reply. SKILL also absorbs drift already present, which had left it
# about 26 tokens under the limit.
# 2026-11-22 (immediate response review): RESPOND first pinned, at its measure. The waiting-messages drain moved
# out of the Telegram wrap section into its own `update` slot, so a Slack-only wrap still answers (+~214 SKILL,
# inside its headroom: the section now states its own HTML rule instead of pointing at the wrap's).
# 2026-11-22 (changes map plan 2, after review): all four re-pinned to their measure on the merged tree. What plan 2
# adds over main, per block, each one the only place a run learns that duty:
#   DREAMING +~2,210 (+10%): Step 1e, the loop that carries out the owner's undos and governance decisions (+~1,540,
#   trimmed by ~320 in review); feedback processing's signal recording (each DM reply, reaction and recurrence), the
#   governance-pending/ file format and the restored opt-out proposals, net of what they replaced (+~225); the
#   change-trailer rule every self-edit commit needs (+~370, core/git-trailers.md); privacy's dm-sent record (+~100).
#   SKILL +~670: the same trailer rule and dm-sent record, the owner-away record in the calendar scan (+~130) and the
#   critical-blocks check naming governance files (+~100). RESEARCH +~440: the trailer rule and the dm-sent record.
#   RESPOND +~100: privacy's dm-sent record only; the trailer rule is its own section, kept out of respond runs, which
#   never change Scout itself. (Measured against main's phases at 895a11b2: 47,464 / 21,743 / 7,615 / 6,044.)
# 2026-11-24 (changes map plan 3, task 14): SKILL and DREAMING re-pinned to their measure, RESEARCH and RESPOND
# unchanged. The Changes tab replaces proposals: feedback processing's proposals paragraph (the opt-out format and its
# apply rule) shrinks to one "Earlier proposals" line and a one-sentence "goes in directly too", while the harness
# fallback and the owner lines gain the Changes tab wording (DREAMING -1, a wash). The critical-blocks check drops its
# approved-proposal clause and the `scoutctl changes approve|reject` pointer for "waits in the Changes tab" (SKILL -30).
# 2026-11-25 (Lab plan 2, task 10): RESEARCH re-pinned to its measure (+~1,926). research-targets.md now chooses the
# run's work from the lab (owner comments, due experiments, 1–2 threads, proposals, refusals) in place of the
# research queue (+~109 net), and the new lab-experiments.md (+~1,819) is the only place a run learns to run, collect,
# finish and plan sandboxed experiments and to read each broker status line. Spec §6, §6.4 and §7 require both.
# (Measured after review trims: base phases at 4efb64a5 assemble to 8,055, 2 under the old pin; the parts sum to it.)
# 2026-11-25 (Lab plan 2, task 11): RESEARCH re-pinned by this task's added text only (+423, measured 9,982 →
# 10,405). knowledge-integration.md's Step 3d, updating each thread worked (understanding, questions, evidence, one
# timeline entry), and Step 3c's research→Scout route (+~185, net of a tighter 3a/3b); commit-notify.md's lab wrap in
# both Step 4d sections (threads, approvals, comments still waiting, experiments, checkpoint bytes, the Slack privacy
# rule) and the lab paths in Step 4a (+~169, net of the old entity list and a shorter timestamp line);
# deep-research.md's thread targets (+~17); research-targets.md's `[for research]` inbox source and its exits (+~56,
# net of two trimmed lines). Spec §7 and §11 require all of it. The review fixes after it (the rendered
# `{{USER_HANDLE}}`, the `[for research]` exits) were trimmed to fit: RESEARCH measures 10,406. SKILL (+~60,
# inbox-processing.md's route into the lab) stays inside its headroom.
# 2026-11-25 (Lab plan 2, final review): RESEARCH lowered to its measure (10,406 → 10,253). Trims that keep every
# rule: lab-experiments.md's folder and lifecycle restatement, one-line In/Out of bounds, the shorter not-run lines
# and the inverted collect rule; research-targets.md's Step 1a field list, Step 1f's entity scoring on one line and
# the lab-lock rationale. Net of the review's additions: a collected `not run` is final except three exact retry
# answers, a `killed: <flag>` line and each model's repo, revision and sha256s go in the Result, and a missing
# `lab.python` is not run. SKILL (48,201) stays over its literal pin, inside its headroom.
# 2026-11-30 (Lab plan 2, review of #831: owner comments verified at read time): RESEARCH re-pinned to its measure
# (10,733 -> 10,818, +85). Step 1b now says owner steering is a comment `lab show` marks verified, that "owner comment"
# everywhere in the brain means a verified one (which also covers lab-experiments.md's objections and vetoes), that
# an unverified one is plain text a run never replies to or acts on, and that the wrap names each. The branch had
# already left RESEARCH 32 tokens under the limit, and Step 1b's remaining lines are each pinned by a test.
# 2026-11-29, Lab plan 4: RESEARCH re-pinned to its measure (10,253 → 10,925). research-targets.md's Lab migration
# check, the one-time grouping run that moves past research into 6–8 proposed Lab threads (`lab migration
# status|sources|finish`, `lab propose --migration`, the privacy, failed-status and cut-short rules, its explicit-path
# commit), is the only place a run learns it (+~443); both wraps name the grouping run's proposals and where the open
# queue items went (+~72). The final review's ruling R9 bounds the grouping (+~49): the newest notes only, fewer
# groups rather than padded ones, and each group proposed as soon as it is formed.
# Trimmed first: deep-research.md's depth guidelines on one line (−~79). It also absorbs +183 of Lab plan 3 drift
# already on the branch (measured 10,436 before this task). SKILL and DREAMING stay inside their headroom.
# 2026-11-30, merging Lab plans 2-3 into plan 4: RESEARCH re-pinned to the merged measure (10,925 -> 11,369): plan
# 4's migration check plus plan 2's verified-comment rule and its review-round lines (switches, run log, collect
# markers), each pinned separately above.
# 2026-11-26 (layout v2, ADR 0011): RESEARCH and RESPOND re-pinned to their measure. Every vault path the phases
# name moved under scout/ (scout/scripts/scoutctl, scout/brain/<KIND>.md, scout/records/...) or into a space
# (knowledge-base/<space>/...), and the write protocol says where each kind of file lives: +~446 RESEARCH (+5.5%),
# +~416 RESPOND (+6.8%), measured against the phases at 6b49ac79^. SKILL and DREAMING stay inside their headroom.
# 2026-12-07, merging main into de-scout-next: every kind re-pinned to the merged measure. Layout v2's longer paths
# (above) now apply to main's Lab, Changes tab and kb-edit text too (scout/scripts/scoutctl, scout/brain/...,
# scout/records/...), on top of each side's own growth: SKILL 49,371, DREAMING 25,133, RESEARCH 11,834, RESPOND 6,763.
# 2026-12-13 (#931 part 1): SKILL re-pinned to the new measure (48,450 on main -> 47,292, -1,158): the action-items
# phase runs one `scoutctl action-items precommit` instead of eight check commands and two greps, each with its
# own exit-code text; its new `layout` and `parents` checks replace prose, and duplicated text is gone (one file
# template in the fixed section order, the board's placement steps, the restated budget and run-notes rules).
# 2026-12-13 (#931 part 2): SKILL re-pinned to the new measure (47,292 -> 47,194, -98): the pre-session step now
# writes the mistake audit's Open patterns, the task surface-rule verdicts and the day counts into the session
# context, and `materialize` does Step 0's archive move, so the phase reads lists instead of explaining the reading,
# the date arithmetic and the move. The bigger saving is at run time: no whole-audit read per run. Its review
# added +54 back: a `judge` row's conditions, date distances included, are the run's to decide on daily tasks too.
# 2026-12-21, merging main into de-scout-next again: every kind re-pinned to the merged measure. Main's #931 trims
# (above) meet layout v2's longer paths and its space, identity-note and records rules, and main's own growth since
# its last pin is inside these too: SKILL 48,225, DREAMING 25,753, RESEARCH 12,027, RESPOND 6,780.
# 2026-12-14, Questions: every pin raised by this change's added text only (measured before and after on the same
# tree). write-protocol.md's question markers, the only place a run learns to ask (the syntax, the nine reasons
# with when to use each, where markers go, checking `scoutctl questions list` first), reach every mode (+545).
# inbox-processing.md's Process Answers (+~330), kb-management.md's `[assumed]` level and "Your Input Needed" taking
# one row per open question add the rest: SKILL +912, DREAMING +911, RESEARCH +545, RESPOND +545.
# 2026-12-15, Questions review: +58 in every mode for write-protocol.md's review-queue ruling on `ambiguous-record`
# and the note that `questions list` names every question not to ask again; SKILL and DREAMING +79 more for the
# 10-row cap on "Your Input Needed", the `Decided for you:` line and Process Answers replacing an `[assumed]` fact.
# 2026-12-15, Questions final review: +25 in every mode for write-protocol.md's `malformed:` line (a marker that
# does not parse is rewritten in this run, or its question reaches nobody); SKILL and DREAMING +29 more for Process
# Answers removing an entry with `scoutctl questions done <id>` in place of a hand edit (an answer sent meanwhile
# was lost) and for `+N more in Questions` being a line under the table, never a row (it was collected as a question).
# 2026-12-26, merging de-scout-next into the Questions branch: every kind re-pinned to the merged measure (the
# 2026-12-21 pins above plus the Questions text and #1072's context-note rules): SKILL 50,016, DREAMING 27,012,
# RESEARCH 12,744, RESPOND 7,497.
PINS = {"SKILL": 50_016, "DREAMING": 27_012, "RESEARCH": 12_744, "RESPOND": 7_497}
GROWTH = 0.05
SHRINK = 0.10


def _shipped_connectors() -> set[str]:
    return {
        s.requires
        for f in (PLUGIN_ROOT / "phases" / "connectors").glob("*.md")
        for s in parse_phase_file(f)
        if s.requires
    }


def _config() -> BootstrapConfig:
    return BootstrapConfig(
        vault=Path("/tmp/does-not-matter"),
        plugin_root=PLUGIN_ROOT,
        instance_name="TestScout",
        instance_name_lower="testscout",
        user_name="Test User",
        user_email="test@example.com",
        timezone="America/New_York",
        platform="macos",
        plugin_version="0.0.0",
        enabled_connectors=_shipped_connectors(),
        connector_inputs={},
        skip_jobs=True,
    )


def test_every_shipped_connector_is_enabled() -> None:
    assert len(_shipped_connectors()) >= 9


@pytest.mark.parametrize("kind", sorted(PINS))
def test_brain_file_stays_within_its_budget(kind: str) -> None:
    tokens = len(_assemble(_config(), kind, custom={})) // 4
    pin = PINS[kind]
    assert tokens <= pin * (1 + GROWTH), (
        f"{kind}.md is ~{tokens} tokens, over its {pin} pin by more than {GROWTH:.0%}. Every run "
        "re-reads it on every turn: trim it, or raise PINS here and say why in the PR."
    )
    assert tokens >= pin * (1 - SHRINK), (
        f"{kind}.md shrank to ~{tokens} tokens from its {pin} pin: lower PINS here to record the cut."
    )
