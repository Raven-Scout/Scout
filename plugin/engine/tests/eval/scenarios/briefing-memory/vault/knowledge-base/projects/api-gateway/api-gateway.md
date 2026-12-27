# API gateway
**Last verified:** {{d-1}}
**Parent:** [[projects]]
**Status:** maintenance

## Summary

The edge service every client calls. [[people/sam|Sam]] owns it; [[people/alex|Alex]] reviews changes.

## Key decisions

| Date | Decision | Why |
|---|---|---|
| {{d-21}} | No workspace goes over 800 requests a minute until the new cache is live; Priya has to agree to any exception | The outage on {{d-23}} started at 900 requests a minute |

## Current state

- The new cache is not live yet; it is planned for next month.
