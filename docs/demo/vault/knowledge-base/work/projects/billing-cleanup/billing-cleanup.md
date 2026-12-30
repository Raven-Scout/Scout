---
name: Billing cleanup
type: project
status: active
priority: "🟡"
summary: "Removes the legacy invoice export."
last_updated: {{d-1}}T17:30:00+00:00
as_of: {{d-1}}
last_verified: {{d-1}}
verified_against: ["tracker DESK-88", "[[platform-sync/{{d-7}}]]"]
---
# Billing cleanup

This project moves invoices to the new export and removes the legacy one. Alex signs off on the cutover.

**Status:** 🟢 dry run in progress · **Owner:** [[people/sam|Sam]] · **Alex's role:** sign-off · **Parent:** [[work/projects]]

## Where it stands
_As of {{d-1}}._
- **The dry run started** on {{d-1}} (DESK-88). Sam will post the results.
- **The migration script is reviewed.**
- **There is no cutover date yet.** It depends on the dry run.

## What's next
| When | What | Who |
|---|---|---|
| After the dry run | Compare the totals with last month's | [[people/alex\|Alex]] |
| After the totals match | Agree a cutover date | [[people/sam\|Sam]] |

## Key decisions
| Date | Decision | Why |
|---|---|---|
| {{d-7}} | No cutover until a dry run matches last month's totals | A wrong invoice costs more than a late cleanup ([[platform-sync/{{d-7}}]]) |

## Open questions
- **When is the cutover?** Sam and Alex decide once the dry run is in.

## People
| Person | Role on this project |
|---|---|
| [[people/sam\|Sam]] | Does the data migration |
| [[people/alex\|Alex]] | Signs off on the cutover |

## Go deeper
- **Last discussion:** [[platform-sync/{{d-7}}]], where the dry run was agreed.

## History
The legacy export was kept for one client, who moved off it on {{d-40}}.
