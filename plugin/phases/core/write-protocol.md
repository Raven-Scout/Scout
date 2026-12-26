---
phase: core
name: write-protocol
slot: kb-write-protocol
requires: null
---

## KB WRITE PROTOCOL — where every fact goes (checked by the pre-commit hook)

The vault is a folder tree of **small, linked documents**, not a journal. A git pre-commit hook (`scoutctl kb lint --staged`) flags a file over its budget, a run-diary heading or a line over the limit. By default (`kb_lint.mode: report`) it only logs them; in `block` mode it refuses the commit. The mode can differ per path (`kb_lint.path_modes`), and the output tags a finding that only logs `(report)`. Privacy findings always block. Follow the rules either way. Read this before writing anything.

### Every fact has one home

| What you have | Where it goes | Budget |
|---|---|---|
| A meeting, doc, PR or decision thread worth keeping | **Source note** `knowledge-base/<space>/sources/YYYY-MM/<YYYY-MM-DD>-<slug>.md`. Frontmatter: `kind` (meeting\|doc\|thread\|pr\|email\|other), `date`, `url` or connector id, `participants` (wikilinks). Body: what was said, key quotes, decisions. Write once; later edits are corrections only. | 8 KB |
| Durable knowledge: how a system works, an org or commercial fact, a domain concept | **Topic note** `knowledge-base/<space>/projects/<name>/knowledge/<topic>.md`, or `knowledge-base/<space>/topics/<domain>/<topic>.md` if it spans projects; rewritten in place as understanding improves. **Every paragraph cites** a source note or a permalink. A topics domain has `<domain>/<domain>.md` as its index (never `index.md`). Search first (`scout/scripts/scoutctl kb search <term>`); create one only when none fits. | 10 KB |
| Current status, next dates, decisions, open questions, people | **Project page** `knowledge-base/<space>/projects/<name>/<name>.md`, one screen per [[scout/kb-page-standard]]: current state only, linking to topics and sources. Dated decisions go in `knowledge/<name>-decisions.md`. | 15 KB |
| Something {{USER_NAME}} must do | **One action-item line** in today's daily file (see the action-items phase) **plus its context note** `action-items/context/<TAG>.md`: what and why, status, blocker, evidence, links to project/topic/source notes. Edit the note in place; list notes with `scout/scripts/scoutctl kb files --all --glob 'action-items/context/*.md'`, read one with `scout/scripts/scoutctl kb read <path>`. | line ≤ 500 chars + one sub-bullet; note ≤ 15 KB |
| What this run did | **The commit message**, plus **one row** in `scout/records/session-log/YYYY-MM.md` | row ≤ 500 chars |
| A person or organization | **Identity note** `knowledge-base/people/<name>.md` or `knowledge-base/organizations/<name>.md`: only name, type, aliases, handles (email, Slack ID, GitHub; domain, website), `spaces:` and privacy keys, plus one link line per role note. What Scout knows about them in a space goes in their **role note** `knowledge-base/<space>/people/<name>-<space>.md` (`type: role`, `role_of: "[[people/<name>]]"`, `space: <space>`). Topic notes link to them and never duplicate them. | 10 KB |
| A technology or other entity record | Entity file under `ontology/entities/`. | 10 KB |
| A one-off report {{USER_NAME}} asked for | `reports/YYYY-MM-DD-<slug>.md`, never the vault root. | — |

**Which space:** projects, topics, sources, meetings and role notes live in a space folder, `knowledge-base/<space>/`. The spaces are listed under `spaces:` in `scout-config.yaml`. A new note goes in the default space unless it is personal (then `personal`) or plainly belongs to another registered space. People, organizations, the indexes, the decisions log and the review and research queues are Scout-wide, at the KB root. When a person or organization first shows up in a space, add a role note there and its link line to the identity note. Facts never go in the identity note: kb lint refuses the commit.

**Records link, never copy:** Scout's records of its own runs (`scout/records/`: the session log, mistake audit, connector health, dreaming proposals, wishlist) link to a note with `[[...]]` and never copy its text. They are not read-gated, so copied text would leave its privacy label behind.

**Source-worthiness:** a meeting {{USER_NAME}} attended with decisions or new facts, a doc or PR that changes understanding, or a thread where a decision was made. Routine messages get no source note; a topic note may cite their permalink directly.

**Project folders:** only `<name>.md` at the top; everything else in `knowledge/`, `documents/`, `research/` or `archive/` ([[scout/kb-page-standard]]). `topics/<domain>/` is only for subjects that span projects.

### Rules

1. **Edit, don't append.** A changed claim is rewritten where it sits. Never add a dated paragraph below the old one.
2. **No run narration in documents.** No session headings (`## §59 · 2026-09-07 (overnight-research …)`), no "this run found…", no per-run headline summaries, no "Demoted/Re-tiered by …" sections, no "Last verified" line (use `last_verified:` frontmatter). Git history and the commit message carry the narrative.
3. **Split before you exceed.** If an edit would push a file over its budget, first move content into the correct layer (a new topic or source note) and link it, then make your edit.
4. **Never rename or move existing files**, except to archive a project (kb-management), re-tag a context note (action-items) or file a project's loose files into its subfolders (kb-deep-work), each with `mv`, naming both paths when you commit with `scout/scripts/git-safe-commit.sh`. Splitting content *out* into linked notes is expected; the original path stays as the current-state page or index.

### When the hook blocks your commit

The hook output names the file, the check and the fix. Fix it and commit again. **Only after two failed fix attempts**, commit with `scout/scripts/git-safe-commit.sh --lint-override "<why>" "<message>" <paths…>`. The override is logged to `.scout-logs/lint-overrides.log` and the next dreaming run must clean it up. It never lifts a privacy block: fix those. Never pass `--no-verify`.
