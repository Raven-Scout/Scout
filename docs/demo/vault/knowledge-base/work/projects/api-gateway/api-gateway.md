---
name: API gateway
type: project
status: active
priority: "🟡"
summary: "The edge service every client calls."
last_updated: {{today}}T08:00:00+00:00
as_of: {{today}}
last_verified: {{today}}
verified_against: ["tracker OPS-311, OPS-312", "example-org/api"]
---
# API gateway

The gateway is the edge service that every client calls. Most of the work on it is upkeep, but the widgets launch depends on it this month. Alex reviews its changes.

**Status:** 🟡 the launch plan waits on it · **Owner:** [[people/sam|Sam]] · **Alex's role:** reviewer · **Parent:** [[work/projects]]

## Where it stands
_As of {{today}}._
- **The capacity numbers are late.** Priya needs them for the launch plan. They were due {{d-2}} (OPS-312), and a draft is in [[work/projects/api-gateway/knowledge/gateway-capacity]].
- **The cache alert is quiet** since Alex raised its threshold.
- **The runbook is missing a step** for the new rate-limit alert.
- **The old auth header goes away** on {{d+60}} (OPS-311).

## What's next
| When | What | Who |
|---|---|---|
| {{today}} | Send the capacity numbers before the [[platform-sync/{{today}}\|platform sync]] | [[people/alex\|Alex]] |
| {{d+5}} | Add the rate-limit alert to the runbook | [[people/alex\|Alex]] |
| {{d+60}} | Remove the old auth header | [[people/sam\|Sam]] |

## Key decisions
| Date | Decision | Why |
|---|---|---|
| {{d-7}} | Rate limits ship before the widget catalog opens | Without them the catalog could slow every client ([[platform-sync/{{d-7}}]]) |
| {{d-30}} | Remove the old auth header on {{d+60}} | It gives clients three months to move (OPS-311) |

## Open questions
- None right now.

## People
| Person | Role on this project |
|---|---|
| [[people/sam\|Sam]] | Owns the gateway |
| [[people/alex\|Alex]] | Reviews changes, owns the capacity numbers |

## Go deeper
- **Capacity:** [[work/projects/api-gateway/knowledge/gateway-capacity]], today's peak and what the launch adds.
- **Rate limits:** [[work/topics/platform/rate-limits]], how they work across the platform.

## History
Sam took over the gateway from Alex on {{d-90}}.
