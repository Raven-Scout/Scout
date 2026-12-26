---
description: Show what this Scout connection can see, and what changed in the last two days.
---

# Scout status

1. Call the Scout server's `info` tool. Report which view this connection gets (with or without private notes) and how many notes it sees in each folder.
2. Call `changes` with `since` set to `2d`. Report how many changes there were and the three newest, each with its date and the notes it touched.
3. If either call fails because the server asks for sign-in, tell the user to connect the Scout server when Claude asks, then run this command again.

Keep the reply short: a line on the view, a line on the note counts, and the three newest changes.
