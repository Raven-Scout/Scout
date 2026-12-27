---
domain: platform
last_updated: {{d-4}}T17:30:00+00:00
as_of: {{d-4}}
---
# How rate limits work

**In short:** the gateway counts requests per workspace, not per person. A workspace over its limit gets a "try again later" answer, and nobody else is slowed down. Why they come first: [[platform-sync/{{d-7}}|platform sync notes]].

## What is counted

Every request through the [[work/projects/api-gateway/api-gateway|API gateway]] counts toward its workspace's limit, which resets each minute (OPS-312). The widget catalog is the first product to need its own limit, and it lands with `example-org/widgets#12`.

## Limits and quotas

A rate limit caps how fast a workspace can call the gateway. A quota caps how much it can store. The [[work/projects/widgets/widgets|widgets launch]] needs both: the limit is in review, and the [[work/projects/widgets/knowledge/catalog-quota|quota]] is still open.
