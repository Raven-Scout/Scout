# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

The shipping product is a native macOS menu-bar app in SwiftUI (`apps/macos/`). `web` is recorded only because the
schema has no macOS value and design prototypes for it are built as HTML pages.

## Users

One owner per install: a technical person (today David Esner, the maintainer) who runs Scout against their own vault
and reads it many times a day, in short visits between other work. They switch between three spaces (work, personal,
a homeowners' association) and between the app, Telegram, Obsidian and Claude Code sessions.

## Product Purpose

Scout is a personal chief-of-staff agent. Scheduled Claude Code runs read the owner's connected tools, keep a
knowledge base and a daily list of action items in a git vault the owner owns, and report back. The app is where the
owner sees what needs them today, answers what Scout could not decide alone, and checks that runs are healthy.
Success: the owner opens the app, knows within seconds what needs them, acts or answers, and leaves.

## Positioning

The vault is plain Markdown in the owner's git repository, written by runs and readable by hand; the app is a view
over it plus `scoutctl` writes. Nothing lives only in the app.

## Operating Context

- Runs happen on a schedule (briefing, consolidation, dreaming, research) and by hand; each ends with a wrap sent to
  Telegram.
- The daily action-items file is the day's list; context notes hold the detail behind each tagged action item.
- Runs raise questions for the owner (today a "Your Input Needed" table in the digest, prose in Today's Focus, and
  replies over Telegram).
- Vocabulary is fixed by `CONTEXT.md` at the repo root (run, session, action item, priority, workstream, inbox,
  space, wrap, digest).

## Capabilities and Constraints

- Markdown stays the source of truth (ADR 0009). Apps read engine JSON contracts generated from it (contract-artifact
  pattern in the root `CLAUDE.md`).
- Every vault write from the app goes through `scoutctl`, never a raw file edit.
- The owner chose (2026-12-07): questions are answered in the app first, and a Telegram reply to the same question
  also closes it; the redesign may assume a new versioned JSON contract for action items and questions.
- Decided not yet: the exact schema of that contract, and whether the daily file becomes engine-written.

## Brand Commitments

- Keep the current Scout identity (owner, 2026-12-07): Newsreader serif for headings and editorial text, JetBrains
  Mono for data, warm paper grounds, a gold accent, priority colours (urgent red, to-do amber, watching green,
  personal violet) and the cobalt "waiting on you" colour. The redesign fixes structure, not paint.
- Words follow `CONTEXT.md`.

## Evidence on Hand

The owner's real vault at `~/Scout` (read-only for design work). Fixtures and anything published must be anonymized
(`apps/macos/CLAUDE.md`).

## Product Principles

1. What needs the owner comes first; Scout's own narration comes after.
2. One place per concept: one queue of questions, one list of runs, one home per tag.
3. The app never loses or hides what a run wrote.
4. Every action states what it will change and can be undone or is confirmed when it costs money or speaks to others.
