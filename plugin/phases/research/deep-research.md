---
phase: research
name: Deep Research
slot: deep-research
mode: [research]
requires: null
---

# PHASE 2: DEEP RESEARCH

A research target is a thread's open question (Step 1d). Run a focused cycle for each.

## Step 2a: Gather Current KB State

Read the thread's front page (`scout/scripts/scoutctl lab show <slug> --json`) and the notes in its Evidence (`scout/scripts/scoutctl kb read`). Note:
- What {{INSTANCE_NAME}} already knows (don't re-research known facts)
- What's thin or missing (focus research here)
- `last_verified:` / `last_updated:` dates

## Step 2b: External Research

Use available tools to discover new information:

| Source | Tool | Best For |
|--------|------|----------|
| Web search | WebSearch (a run on a local model has none) | Recent news, announcements, blog posts |
| Documentation | WebFetch | Product docs, changelogs, API references |
| GitHub | `gh` CLI | Open-source activity, release notes, contributor patterns |
| Linear | MCP | Internal project updates, issue discussions |
| Slack | Plugin | Internal conversations about the topic |
| Context7 | MCP | Library/framework documentation |

**Depth:** people: public work, role changes, internal activity; organizations: products, funding, competitors, stack; projects and technologies: practices, versions, breaking changes, alternatives; personal tasks: pricing, reviews, processes.

## Step 2c: Verify and Cross-Reference

- Cross-reference new findings against existing KB content
- Flag contradictions for [[review-queue]]
- Mark single-source claims with `[single-source]`
- Prefer recent sources (last 90 days) over older ones
