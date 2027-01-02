# KB page standard

**Who this is for:** every session that writes a project page, a topic note, or a topic-domain index, or that files anything into a project folder.
**Why it exists:** a knowledge base written run by run drifts into long, stale pages full of run
narration that only an agent can read. The KB WRITE PROTOCOL in the brain files (`SKILL.md`,
`DREAMING.md`) says *where* a fact goes and how big a file may get. This says what a page has to
**look like** so a person can read it.

The test for every page: **could the user open it in front of a colleague without apologising?**
The colleague should get what it is, where it stands and what's next in under a minute, and be
able to click through to the detail.

This file is plugin-owned: upgrades refresh it. A vault may tailor it (its own examples, a stricter
budget); the upgrade keeps those edits and merges later plugin changes into them.

## Folder layout: a project folder holds everything about the project

Opening `projects/<name>/` should show the whole project, sorted by kind, with nothing loose except
the front page.

```
projects/<name>/
  <name>.md          the front page (this standard); its Go deeper section is the folder's map
  knowledge/         topic notes about this project: cited, rewritten in place, plus <name>-decisions.md
  documents/         other people's documents in condensed form (vision drafts, priorities docs, specs)
  research/          syntheses, investigations, research prompts, written by the user or the agent
  archive/           verbatim pre-restructure copies and retired material
```

- **Only the front page sits at the top of the folder.** Every other file goes in one of the four
  subfolders. Create a subfolder when its first file arrives.
- **Subfolders get no index file.** The front page's **Go deeper** section lists every file,
  grouped, one line each. Names like `knowledge/knowledge.md` would collide across projects.
- **Short filenames with no dates.** Write `widgets-vision-v3`, not
  `widgets-product-vision-v3-2026-03-14`. The date goes in frontmatter (`date:`). Filenames still
  have to be unique vault-wide, so prefix generic names with the project (`widgets-decisions`, not
  `decisions`). The one dated name is the archive copy a restructure makes (see the last section).
- **Material that isn't about the project leaves the folder.** A note about the agent's own
  mistakes, for example, belongs with the agent's own notes, not in the project it happened on.
- **`topics/<domain>/` is only for knowledge that spans projects or belongs to none**, e.g. a
  client relationship that several projects share, or an internal process no project owns.

## Rules for every page

1. **Write for a person who wasn't there.** On first use, spell out every acronym, internal tag
   (`#WIDGETS`), and issue or PR number, then link it. Write "the pricing API PR
   ([example-org/widgets#42](https://github.com/example-org/widgets/pull/42))", never a bare "#42".
2. **No run narration, anywhere in the body.** Leave out session names (`research`,
   `evening-consolidation`), slot numbers, masked times (`07:3x`), finding or section counters
   ("Finding 12", "§31"), "this run", status stamps like "CLOSED OUT" or "BACK AGAIN", verification
   diaries, and the reasons a run picked a lane. The commit message and the session log hold all
   of that.
3. **Provenance goes in frontmatter and topic notes, not the page body.** A project page links to
   the topic note that holds the cited detail. When it was last checked and against what goes in
   `last_verified:` and `verified_against:`, never in a "Last verified" line or blockquote at the
   top.
4. **Plain sentences, short bullets.** Keep a bullet to two lines at most, with one bold phrase at
   most; in "Where it stands", at most 6 bullets of at most ~300 characters, which `kb lint` and
   `kb structure` check. What doesn't fit goes in the linked topic note, not in a second long bullet. No walls of bold. Use tables only
   for people, decisions and dates.
5. **Absolute dates.** Write "Mar 12", or "Mar 12, 2026" when the year matters. Never "yesterday" or
   "last run". Times only when they matter, labelled with their zone (`%Z`).
6. **Current state replaces old state.** When a fact changes, rewrite it where it sits. Old states
   live in git and in the topic notes' history sections, not as stacked dated paragraphs.
7. **Emoji only for status.** One status emoji in the header line (🟢 on track · 🟡 at risk ·
   🔴 blocked or urgent · ⚪ paused or done). No decorative emoji in headings.

## Project page — `projects/<name>/<name>.md`

**Target: under 8 KB. Hard budget: 15 KB.** About one screen of reading. Sections come in this
order, all required. A section with nothing left in it (the last open question was answered, say)
keeps its heading and holds one bullet, `- None right now.`, so every section stays where a reader
expects it and plainly says "nothing here". Don't drop the section, leave its heading bare, or write
a sentence such as "None open." in its place.

```markdown
---
# ontology fields stay as they are: name, aliases, type: project, status, priority, relationships …
status: "Active"              # a short phrase, not a paragraph
summary: "One sentence: what this is."
last_updated: 2026-03-14T10:20:00+02:00
as_of: 2026-03-14             # the date "Where it stands" was last made true
last_verified: 2026-03-14
verified_against: ["gh example-org/<repo>", "issue tracker project <name>", "[[sources/2026-03/…]]"]
---
# <Project name>

<2–3 sentences: what it is, who it's for, why it matters, and the user's role.>

**Status:** 🟢 <one phrase> · **Owner:** [[people/…]] · **User's role:** <one phrase> ·
**Links:** [repo](…) · [tracker](…) · [channel](…)

## Where it stands
_As of Mar 14, 2026._
- <up to 6 bullets of current state, the most important first, each at most ~300 characters.
  Each ends with a link to the topic note holding the detail.>

## What's next
| When | What | Who |
|---|---|---|
| <date> | <milestone or meeting> | [[people/…]] |

## Key decisions
| Date | Decision | Why |
|---|---|---|
| <date> | <the decision, one line> | <one line + link to topic note> |
<!-- up to 7, newest first. The full record is in knowledge/<name>-decisions.md -->

## Open questions
- **<question>**: who decides, and what's blocking. <link>
<!-- up to 5 -->

## People
| Person | Role on this project |
|---|---|

## Go deeper
- **<Area>**: [[<note>]], with one line on what you'll find there.
<!-- grouped by subject, then Documents and Research; every file in the folder appears here -->

## History
<one short paragraph on how the project got here. Then:> The full record is in
[[<name>-decisions]] and the pre-restructure page is
[[projects/<name>/archive/<name>-YYYY-MM-DD-pre-restructure]].
```

A large sub-area that is really its own page (a sub-project, a long reference table) becomes its
own note in `knowledge/`, linked from **Go deeper**.

## Topic note — `projects/<name>/knowledge/<topic>.md` (or `topics/<domain>/<topic>.md` when it spans projects)

**Budget: 10 KB.** It holds one subject: how something works, why something was decided, or what
something costs. Rewrite it in place as understanding improves.

```markdown
---
domain: <project or domain>
project: "[[projects/<name>/<name>]]"
last_updated: 2026-03-14T10:20:00+02:00
as_of: 2026-03-14
---
# <Plain noun-phrase title: "How the widgets release pipeline works">

**In short:** <2–3 sentences a newcomer can stop after.>

## <Sections as the subject needs>
<Prose and tables. Every paragraph cites a source note or a permalink, e.g.
"([PR #42](…))" or "([[sources/2026-03/2026-03-08-widgets-sync]])".>

## History
<optional: dated bullets of how the understanding or decision changed, newest first>
```

A note in `topics/<domain>/` has `parent: "[[topics/<domain>/<domain>]]"` in place of `project:`. If it
bears on particular projects, it has both, with `project:` as a list. The knowledge graph reads these
properties, so each value is one quoted wikilink and nothing else.

The same no-narration rule applies here. "Verified 2026-03-10 by reading `code.py` at `main`" is
a citation, so keep it as a short trailing link. It is not a paragraph of method.

## Decisions note — `projects/<name>/knowledge/<name>-decisions.md`

This is the one place a dated log belongs. It's a single table, newest first:
`| Date | Decision | Who decided | Why | Source |`. The project page shows the top 7. Decisions that
stopped mattering stay here; they don't clutter the page. Past 50 KB, move the oldest rows to
`<name>-decisions-YYYY.md`.

## Domain index — `topics/<domain>/<domain>.md` (cross-project domains only)

Frontmatter with at least `kind: index`: the knowledge graph skips a note that has none, and every
`parent:` naming it then links nothing. Add it to an index that lacks it.

A short intro line, then every topic note in the folder grouped under 3–6 plain headings, one line
each saying what the note answers. Link it from `[[topics]]`. A topic domain must not share a
basename with a project page (`topics/widgets/widgets.md` would collide with
`projects/widgets/widgets.md` and make bare `[[widgets]]` links ambiguous), so name it for the
subject, e.g. `widgets-platform`.

## Restructuring an existing over-long page

The `dreaming-nightly` run's KB pass rebuilds one project page a night this way, the one
`scripts/scoutctl kb structure --next` picks. Do the same by hand for any page you restructure. The pass skips a page labelled private, shared or
local-only (`kb classify`), because a new copy could widen it or hit a hard privacy block, and a folder
where a rebuild could write into a share; restructure those by hand. The pass only trims a
shared page that is over budget or carries narration: it cuts whole lines (never a heading), and
moves a line only into an existing note in the folder that isn't shared. On a local-only project nothing leaves the folder: keep source notes and moved files
inside it. The pass doesn't start a full rebuild of a page over `kb_structure.nightly_max_bytes`
(12 KB by default): that waits for an interactive session, where it gets rebuilt in one sitting. It
orders the rest by priority × days since `as_of`. A page too big for one session takes several nights:
archive it once, on the first night, move one area into `knowledge/` a night (the page only has to
shrink), and rewrite it once the rest fits.

1. Copy the page verbatim to `projects/<name>/archive/<name>-YYYY-MM-DD-pre-restructure.md`. Lint
   skips `archive/`, so the copy's size and old headings are fine.
2. Move the durable knowledge into topic notes in `projects/<name>/knowledge/` (cited, at most
   10 KB each) and the decisions into the decisions note. An old `decision-log.md` merges into it.
   Meetings, docs, PRs and decision threads go in source notes. Sort every other loose file in the
   folder into `documents/`, `research/` or `archive/` (or out of the folder) with `mv`: an old
   `nav-history.md` goes to `archive/`. Find path-style links with `scripts/scoutctl kb search --all --fixed
   'projects/<name>/'` and repoint them in the same commit, and name both paths of each move when you
   commit with `scripts/git-safe-commit.sh`. Leave a loose file labelled private, shared or local-only
   where it is. Don't drop facts. Superseded facts go into a topic's
   **History** section or stay only in the archive.
3. Check the current state against a live source before writing "Where it stands": its status, next
   dates, open questions and people. The old page is a lead, not a fact: the existing KB is claims
   to verify, never facts to preserve.
4. Rewrite the page in place, at the same path, to this standard, so inbound links keep working.
   If other notes link to `[[<name>#<heading>]]`, keep that heading or repoint the links.
5. `scripts/scoutctl kb lint --report` and `scripts/scoutctl kb validate` must not get worse: count
   each before you start and again before you commit, and fix any dangling-link warning the commit's
   lint prints. Run `scripts/scoutctl kb lint --lossless-rev HEAD --lossless-path <page>`. It doesn't
   count archive copies, so each token it reports reached no live note: restore it, or name it in the
   commit message as deliberately dropped.
