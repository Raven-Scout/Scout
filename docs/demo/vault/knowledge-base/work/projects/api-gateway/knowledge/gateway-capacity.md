---
domain: api-gateway
project: "[[work/projects/api-gateway/api-gateway]]"
last_updated: {{d-1}}T17:30:00+00:00
as_of: {{d-1}}
---
# Gateway capacity for the widgets launch

**In short:** the gateway peaks at 1,200 requests a second and can take 3,000. The launch adds about 600, so there is room. These are Alex's draft numbers, and Priya doesn't have them yet. She asked for them at the [[platform-sync/{{d-7}}|platform sync]].

## Peak load

| | Requests a second | Source |
|---|---|---|
| Peak in the last 30 days | 1,200 | OPS-312 |
| Added by the launch, estimated | 600 | OPS-312 |
| Tested limit | 3,000 | OPS-312 |

## What could change it

- A quota of 1,000 widgets per workspace instead of 500 would raise the estimate. The quota is still open: [[work/projects/widgets/knowledge/catalog-quota]].
- The rate limits cap a single workspace, so one busy client can't use up the room. See [[work/topics/platform/rate-limits]].
