---
name: scout-ask
description: Use when the user asks about the state of a project, initiative, person, decision, meeting or open thread ("where are we on X", "what's going on with Y", "who is Z", "what's on my plate"), or what Scout knows about a topic. Answers from the user's Scout knowledge base through the Scout server's tools. Do not use for code, PR, CI or branch questions about a repository, or when the user asks for a live Slack, Linear, GitHub or mail search.
---

# Asking Scout

Scout has already done the investigation. Each note in the knowledge base is a synthesis that an earlier Scout run built from the user's sources and stamped with the date it was checked. Answering is **retrieval from the right note**, not a fresh investigation.

Every read goes through the Scout server's tools (this plugin's `scout` MCP server). They are read-only and apply the user's privacy rules for this connection. There is nothing to install and no file to open.

## 1. Find the note

- Call `get` with the name the user used (a project, person or topic name, an alias, a slug or a path). A project's canonical note is `knowledge-base/projects/<slug>/<slug>.md`, a person's `knowledge-base/people/<name>.md`.
- If `get` finds nothing, call `search` with the user's words. Project, person and topic notes come first in its results. Then `get` the best match.
- For a question about connections ("who works on X", "what is Y part of"), call `related` with the entity's name. `links` shows what a note links to and what links to it.
- For "what's on my plate", `get` today's action items, `action-items/action-items-<YYYY-MM-DD>.md`, with today's date in the user's time zone.
- To browse, `list` a folder (default `knowledge-base`).

"Nothing found" is an ordinary answer. Say what you looked for. A tool error that says a note can't be shared here means stop: say Scout can't share that here, and never look for it another way.

## 2. Check freshness, then answer

Every note comes back with its freshness. Gate on the newer of `last_updated` and `last_verified`:

- **Recently checked:** answer from the note and give the date.
- **Old enough that the answer could mislead, or no date:** answer from the note, say how old it is, and offer to look further.

Carry the note's own hedges into your answer, such as `[unverified]`, `[single-source]` or "not yet decided". Don't flatten them into fact.

You are done when you can say the status and owner, what moved most recently, what is still open, and which part is the user's. A project note's header and its "Where it stands" section almost always give all four.

## 3. Private notes

A result marked `private: true` is one of the owner's private notes. Use it only in your reply to the user here. Never put it, or a hint of it, into anything others will read: a message, a post, a shared document, a commit, a pull request, an issue or a file in a repository.

## Common mistakes

| Mistake | Instead |
|---|---|
| Searching the whole knowledge base first | `get` the name first; most questions end there |
| Reading several notes after the project note answered | Stop once you can state status, latest change, what's open and what's theirs |
| Treating an old note as current | Say its date and offer to look further |
