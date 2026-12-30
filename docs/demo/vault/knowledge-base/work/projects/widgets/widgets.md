---
name: Widgets launch
type: project
status: active
priority: "🔴"
summary: "Opens the configurable widget catalog to every workspace."
last_updated: {{today}}T08:00:00+00:00
as_of: {{today}}
last_verified: {{today}}
verified_against: ["tracker PROJ-1201", "example-org/widgets", "[[platform-sync/{{d-7}}]]"]
slack_channels:
  - id: C0123456789
    name: "#widgets-launch"
relationships:
  - type: depends_on
    target: "[[work/projects/api-gateway/api-gateway]]"
---
# Widgets launch

The widget catalog lets each workspace pick and configure its own widgets. It is in beta with the internal workspaces, and this launch opens it to everyone. Alex owns the rollout.

**Status:** 🟡 at risk, two answers missing · **Owner:** [[people/priya|Priya]] · **Alex's role:** rollout · **Parent:** [[work/projects]]

## Where it stands
_As of {{today}}._
- **The beta is live** for the internal workspaces, and it has been quiet.
- **Rate limits are in review** as `example-org/widgets#12`. They have to land before the catalog opens.
- **The launch plan can't be signed off yet.** It waits on the [[work/projects/api-gateway/knowledge/gateway-capacity|gateway capacity numbers]] and on the [[work/projects/widgets/knowledge/catalog-quota|catalog quota]].
- **One step of the launch checklist is open:** the rollout notes (PROJ-1201).

## What's next
| When | What | Who |
|---|---|---|
| {{today}} | Settle the quota at the [[platform-sync/{{today}}\|platform sync]] | [[people/alex\|Alex]] |
| {{d+3}} | Finish the rollout notes | [[people/alex\|Alex]] |
| {{d+12}} | Open the catalog to every workspace | [[people/priya\|Priya]] |

## Key decisions
| Date | Decision | Why |
|---|---|---|
| {{wd-2}} | The catalog opens to every workspace by {{d+12}} | The beta has been quiet ([[widgets-kickoff/{{wd-2}}]]) |
| {{d-7}} | Rate limits ship first | Without them the catalog could slow the gateway for everyone ([[platform-sync/{{d-7}}]]) |

## Open questions
- **Is the quota 500 or 1,000 widgets per workspace?** Alex decides, and the launch plan waits on it. [[work/projects/widgets/knowledge/catalog-quota]]

## People
| Person | Role on this project |
|---|---|
| [[people/priya\|Priya]] | Owns the launch plan |
| [[people/alex\|Alex]] | Owns the rollout |
| [[people/sam\|Sam]] | Adds the rate limits |

## Go deeper
- **Quota:** [[work/projects/widgets/knowledge/catalog-quota]], what each source says and why it's open.
- **Decisions:** [[work/projects/widgets/knowledge/widgets-decisions]], every decision and where it was made.
- **Rate limits:** [[work/topics/platform/rate-limits]], how they work across the platform.

## History
The catalog started as an internal tool and went to beta on {{d-45}}. The full record is in [[work/projects/widgets/knowledge/widgets-decisions]].
