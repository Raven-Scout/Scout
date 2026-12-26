---
name: scout-catch-up
description: Use when the user asks what changed, what's new or what they missed in their Scout knowledge base ("catch me up", "what changed since Monday", "anything new on X this week"). Reads the recent changes through the Scout server's tools and sums them up by project and person.
---

# Catching up with Scout

1. Work out the window from the user's words: a duration such as `8h`, `2d` or `1w`, or a date such as `2026-12-01`. With no window, use `2d`.
2. Call the Scout server's `changes` tool with that `since` value. Each result is one change, newest first, with its date and the notes it touched. If `capped` is true, say the list was cut short.
3. Group the changes by the project, person or topic they touched. Read with `get` only the few notes whose change the user would want explained; the rest need only their name.
4. Answer with what moved, newest first, and what now waits on the user. Give each item its date.

A change whose subject reads "(subject withheld)" touched a note this connection can't see. Mention that there were such changes, and never guess what they were.

Results marked `private: true` stay in your reply to the user here, never in anything others will read.
