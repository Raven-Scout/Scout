# Delegate inbox: bulk review and wider edits — design

Status: **partly shipped.** Phase 0 (§3) is on `main` in #1043 (2026-12-14). P1 (§14) is built: the engine and
the contract, with no app view. P2 to P5 are not built, and each starts only on the maintainer's go. The maintainer accepted every recommendation on
2026-12-12 (§15, D1–D12). Calls the spec author made are marked *(author's call)*.

Builds on: the vault-access spec (`2026-10-31-vault-access-for-agents-design.md`, #550, §7) and #718,
#725, #735, #738, #739, #740, #741, plus the `note_edit` kind and the MCP propose tools that shipped with
`scoutctl mcp serve` (v0.18.28).

**What `main` has changed since the design was accepted**, already folded in below:

- **#1043** shipped Phase 0. §3 describes the rules as built.
- **#1048** serves a delegate's live reads (MCP, `scoutctl query`, `scoutctl kb`) from a view of the last
  commit, holding what its mirror would hold, and drops `subject:` from every delegate copy. So §9.2's rule
  about `subject:` already holds, and §9.5 defines `base` on that view.
- **#1137** hides an agent's note from scheduled runs until its frontmatter records `accepted_at` or a
  promotion. A filed note (§9.2) records `accepted_at`, as an accepted observation does today.
- **#1143 and #1175** bring home research notes an Agnes agent saved, and give the owner `scoutctl inbox
  review research`, `research-accept` and `research-reject` for them. This design predates them. They keep
  their own commands, and P1 decides whether its digest lists them.
- **#1078** made the app's tests read the engine's contract fixtures directly, so there is no app copy to
  keep in step (§12).

## 1. Why

The Health panel can say that a delegate inbox has proposals waiting over a week for review. The inbox
works, but reviewing it one card at a time doesn't keep up with one agent, and the owner wants it rethought
in two ways:

1. **Fast bulk review.** Accept all, accept everything of one kind, reject all, accept with filters, so
   a backlog doesn't build up. Bulk accept must stay safe. That means deciding which kinds are low
   risk, which checks still run per item, how a bulk accept is reviewed afterwards and undone, and how
   the app shows one digest instead of a card per item.
2. **Wider reach.** Accepted observations land only in `knowledge-base/from-agents/`, a folder runs
   read but KB tooling skips. The owner wants accepted proposals to update the project, person or
   topic note they are about.

## 2. What exists today (on `main`, 2026-12-22)

- **Kinds** (`delegate_proposals.py`, `schema_version` 1):
  - `observation`: `text`, `about`, `source`;
  - `action_item_op`: six ops, addressed by `[#TAG]`;
  - `note_edit`: `path` in one of the allowed note folders, 1–10 exact `{old, new}` replacements, and a
    `reason`.
  - `REVIEWED_KINDS` (observation, note_edit) are never applied by `inbox apply`.
- **`inbox review`** (`delegate_review.py`) has list, accept, reject, promote and unpromote. One item at a
  time, each confirmed by its ULID (`--confirm <ULID>`), between runs, under the session and inbox
  locks, one commit per change, recorded by ULID in the signed state.
  - A `limited` op can only be rejected there. Apply retries it on a later day, where it ends `stale`,
    because apply takes today's file only (§6.1).
- **`inbox review research`** (`research_review.py`, #1175) is a separate list for the research notes an
  Agnes agent saved.
- **What accepting a `note_edit` checks today:**
  - every `old` was in a signed mirror copy of the note **and** is in what the delegate would be shown
    from HEAD now;
  - every `old` occurs exactly once in the body;
  - Phase 0's rules on the composed result, the text, the folder and the readers (§3);
  - the frontmatter, and so the label, is unchanged.

  Only the commit subject names the delegate; §9.7 adds a mark in the note.
- **Where agents read notes.** A mirror clone and the live reads (`scoutctl mcp serve`, `scoutctl query`,
  `scoutctl kb` as a delegate) hold the same thing: the notes that delegate may see, at the last commit,
  without the lines that name a note hidden from it (`delegate_view.py`, #1048). The owner's own agent
  (`profile: owner`, #888) reads the vault live.
- **Owner-only switches** live in the owner store, a protected engine root, written only from an owner
  session. `kb/delegate_trust.py` is the pattern.
- **The signed state.** `load_state` ignores unknown top-level keys, but `save_state` writes back only
  the fields it knows. Two engine versions, the app-bundled one and a dev CLI, can write one vault.
- **The app** (`InboxReviewSheet`, `InboxReviewService`) shows one card per item. It can accept an
  observation or a held comment, and promote or unpromote. It can only **reject** a `note_edit`.

## 3. Phase 0: the rules a proposal passes (shipped in #1043)

Phase 0 was independent of every decision in §15 except D9 and D10. It hardened `note_edit`, `observation`
and the MCP propose tools; the PR has the full account. These are the rules the later phases build on, as
built.

1. **Edits never touch.** Two edits of one note that meet are refused.
2. **An edit keeps the note's structure** (`delegate_markup.py`). It is checked on the result of applying
   every edit, at propose over MCP and again at accept.
   - **Regions are untouchable.** No edit may lie inside, overlap or contain the frontmatter, an owner
     directive, a comment, a code or HTML block, a tag, callout, `scout: user:` or link-definition line, a
     link or its target, a web address, or a checkbox. An unclosed one runs to the end of the note.
   - **Tokens keep their places.** The result's structural tokens must be the original's, each where the
     edits moved it, compared by position.
   - **The parsed structure is the same.** The note is parsed before and after with the options the app's
     reader uses, and the two structures are compared.
3. **Text bans** in every text field of every kind: links, tags, comments, directives, raw HTML, fences,
   callouts, link definitions, `scout: user:` and Scout's own `[from-agent` mark. Web addresses are banned
   too, except as an observation's `source`. An `old` holds none of it either.
4. **Note folders by allowlist** (D10): `knowledge-base/projects/`, `people/`, `topics/`,
   `ontology/entities/` and `sources/`. A name like one of Scout's record files is refused at any depth,
   and so is a match of the vault's own `log_globs` at accept.
5. **Off-limits notes** (D9): a note that is shared, federated (declared or effective), in
   `shared_files_add` or `local_only`; one from a shared source, or an agent's own; and, stricter than the
   design, **a note any other delegate reads**.
   - The folder ceiling is not the test. `defaults/privacy.yaml` gives `projects/**`, `topics/**` and
     `ontology/entities/**` the ceiling `org`, so a ceiling test would refuse the very notes this spec is
     for.
6. **One answer at propose.** Every edit that doesn't apply gets the same code and message, whatever the
   reason.
7. **Accept commits have their own lane.** An `inbox:` commit is `agent_accepted` in the changes map, never
   the owner's engagement. The run-commit ledger is checked first, so a run's commit stays in its run's
   lane. A delegate's `changes` shows such a commit as "edited".
   - **Not built: trailers.** The design also gave every accept commit Scout-written trailers. P1 adds
     them, since §7.3 and §9.7 need them: `Scout-Proposal: <ULID>`, `Scout-Delegate: delegate-<id>`,
     `Scout-Landing: <landing>` and, for bulk only, `Scout-Batch: <id>`. A trailer never outranks the
     ledger.
8. **The audience.** The review list and accept say who reads the note: the owner, runs and the delegate.
9. **`about` is not a private search term.** An accepted observation is titled `Observation <ULID>` and
   keeps the agent's `about` in its own key. No name, alias or title of an unpromoted agent's note becomes
   a term, earlier notes included.

`scoutctl inbox review audit` counts accepted text the rules would refuse today, without printing it.

Not built: an owner-store setting to widen the folder allowlist (D10 left it for later).

## 4. Goals, non-goals, anti-goals

Goals
- A backlog of low-risk proposals clears in one deliberate step, from the app or the terminal, with
  every per-item check still run.
- Every bulk step is previewed, pinned by a digest, recorded as a batch, visible afterwards, and undone
  as one batch.
- Accepted agent text reaches the note it is about, traceably, by the owner's choice: attached as a
  linked agent note, or adopted into the prose after reading its diff.
- The owner always sees the exact change against the note as it is now, and who will read it after.

Non-goals
- Agents creating new notes or entities (§15 D8).
- Agent text inside a note's body, except as prose the owner adopted item by item (§5, B2b).
- Agents editing frontmatter, links, action-item files (other than through the existing ops), or anything
  outside the allowed note folders.
- A channel that tells the agent what happened to its proposals (§15 D7).
- Changing how `inbox pull`, `apply` or `sync` take and apply proposals.

Anti-goals: what would make this a failure even if it works
- **Auto-accept.** Any rule that writes agent text into the vault without an owner's decision. The
  owner's review is the only gate between agent text and runs (§7.1b). Expiry may reject; nothing may
  accept on its own.
- **A merge the owner didn't see.** Agent text merged fuzzily or three-way into a note that changed
  since the agent read it.
- **Agent text that passes as the owner's:** unmarked, re-attributed by a run, or counted as owner
  engagement.
- **Bulk as a way around per-item rules.** A batch that skips a check, takes a kind that needs a
  per-item look, or accepts a set other than the one the owner was shown.
- **Agent text reaching people or other agents** through a path the owner didn't choose item by item.

**The residual bulk accept can't remove.** A bulk accept vouches for text the owner may not have read
closely, and runs then read that text and may treat its claims as fact. It stays labelled as an
agent's everywhere a run reads it, and runs are told it is data, not instructions. But labelled facts
still shape what runs write. The holds, the batch caps, the warm-up and the next day's wrap line
narrow this; they don't remove it. Choosing bulk accept (§15 D1) is choosing this trade.

## 5. Approaches

### Bulk review

- **A1. An app-side loop over today's accept.** There is no digest, no batch record and no batch
  undo. The app would have to supply every `--confirm <ULID>` itself, which breaks the rule that
  confirmation is a deliberate act. *Rejected.*
- **A2. Engine-side batches (recommended).**
  - The engine classes each item by risk and lists the *holds* that keep it out of a batch.
  - It previews a batch as a digest pinned by a hash, and executes it item by item, one commit each,
    with every per-item check.
  - It records the batch and undoes it as one.
- **A3. Standing auto-accept rules.** *Rejected:* it is the first anti-goal. §7.6 offers expiry
  (auto-*reject*) for the backlog instead.

### Wider reach

- **B1. `note_edit` alone.** It is shipped and right for corrections, but it needs a per-item diff, so
  it can't drain a backlog, and its adopted text carries no mark.
- **B2. Linked agent notes plus hardened `note_edit` (recommended).**
  - **B2a, filing.** An observation filed under a subject stays an agent note in its own file, in
    `from-agents/`. Scout writes a `subject:` link into it, and every read of the subject note lists
    the agent notes about it. Everything #738 built applies per file, unchanged:
    - the label (`delegate_source`) and the mark;
    - hidden from every delegate until promoted;
    - never federated;
    - a protected tree runs can't write;
    - left out by KB tooling;
    - revertible.

    Filing adds a file and changes nothing the owner wrote, so it can be bulk-accepted.
  - **B2b, adopting.** `note_edit` stays the per-item way to change the owner's prose, after Phase 0.
    It gains a diff preview, an audience, conflict states and provenance.
- **B3. Marked blocks in the subject note's body** (revision 1's design). *Rejected after the review.*
  A block is a region inside a file whose label is the note's, so:
  - **it spreads:** a block carries the note's label, so every read path a delegate has would need to strip
    each block;
  - **it hides:** the classifier reads the first 64 KiB, and blocks sit at the end;
  - **older engines and the Agnes indexer** don't know blocks, so they publish unpromoted ones;
  - **runs rewrite front pages** and would have to keep blocks verbatim. Agent text would also sit in
    what sending runs read, the reason #725 held `add-comment`.

  Making it safe needs a lint-protected Scout flag in the first 64 KiB, stripping in every delegate
  read path, the signed state as the authority for promotion, and a minimum engine version. B2a gets
  all of that from the file boundary.
- **B4. Unified diffs with three-way merge** (§7.1a's original `kb_note_proposal`). *Rejected:* the
  merge results are text the owner never saw.
- **B5. New notes for unknown subjects.** *Deferred* (§15 D8). A new note is a graph entity, and #738
  made agent notes non-entities on purpose.

**Recommendation: A2 + B2.**

## 6. Landings, risk classes and holds

Every waiting item gets, computed by the engine at list time, never stored:

- **`landing`**: where accepting it writes.
- **`bulk`**: whether a batch may accept it.
- **`holds`**: the reasons it needs a per-item look.

A held item can always be bulk-*rejected*.

| Item | Landing | Bulk accept | Why |
|---|---|---|---|
| observation | `private_note`: `from-agents/<id>/<ULID>.md`, as today | yes | private, hidden from every delegate, never shared, revertible, changes no existing text |
| observation with a subject | `filed`: the same agent note, with a `subject:` link (§9.2) | yes, when the subject is explicit (§9.3) | the same file and label as `private_note`, plus a link |
| held `add-comment` | `comment`: a `delegate-<id>:` comment in today's daily file | yes (§15 D3): at most 10 a batch, full text shown, and any `<` holds it | short and marked by author, but sending runs read the daily file, which is why #725 held it |
| `limited` op | `op`: applied now by the owner (§6.1) | yes, at most 5 of one op a batch | fixed commands by id, revertible; the digest shows each task's title |
| `note_edit` | `edit`: replacements adopted as the note's text | **never** | changes the owner's prose and publishes under the note's label |
| promote | (not an item) | **never** | widens who reads it |
| unpromote | (not an item) | yes | only narrows |
| reject, expire | nothing written | yes | no vault write |

**Holds.** Any one keeps an item out of a bulk accept:

| Hold | When |
|---|---|
| `look_alikes` | a look-alike word in any text field (today's detector) |
| `escaped` | a character that is not printable ASCII, not a letter, and not in a small typographic allowlist |
| `long` | text over 2000 characters *(author's call)* |
| `secret_like` | a credential shape (`redact.py`'s patterns plus common key prefixes); accept refuses it too (§9.6) |
| `claim_marks` | the text carries Scout's verification markers (`[verified]`, `[single-source]` and the rest of the KB's set), a citation in the KB's own form (`per [<source> …]`), or a URL as its source. The owner looks at each one |
| `duplicate` | the same normalised text as another waiting item, or as an accepted note from the same delegate |
| `burst` | the delegate had more than 20 proposals taken in one hour *(author's call)* |
| `warm_up` | the delegate has fewer than 10 per-item owner decisions (§15 D6) |
| `subject_suggested` | the subject came from resolving `about`, not from the agent or the owner (§9.3) |
| `subject_off_limits` | the named subject is in §9.6's list; the item may still go to `private_note` |

**More on `escaped`.** The typographic allowlist *(author's call)* covers dashes, curly quotes, the
ellipsis, bullets, `×`, `°`, `€ £ ¥` and the arrows block. Model-written text is full of those, and
holding them would hold nearly everything. Any space but U+0020 always holds, since it can pass for a
plain space. P1 measures the hold on the live vault (counts only) before shipping.

**More on `warm_up`.** Only decisions made one at a time count, accept or reject; batch decisions and
expiries don't. Decisions made before the phase ships count.

### 6.1 Limited ops: "apply now" is new

**Today**, an op over its daily cap (`DAILY_CAPS`, or `BURST` = 5 of one op in one apply) is
`limited`, and the owner can only reject it. Apply retries it on a later day, where it ends `stale`
(`not_today`), so in practice a limited op lives until midnight.

**`apply now`** is review's accept for a `limited` op dated today. It runs the op through apply's own
path and checks, and makes one commit with the trailers. Then:

- **The outcome** becomes `applied`, with `by: owner`, so apply's retry never touches it again.
- **The cap.** It doesn't count toward the delegate's daily cap, which bounds what an agent does
  unsupervised.
- **A batch** takes at most `BURST` of one op.
- **A limited op from an earlier day** stays reject-only.

## 7. Bulk review

### 7.1 Preview: the digest

```
scoutctl inbox review accept --all [--delegate <id>] [--kind observation|comment|op] \
    [--landing private_note|filed] [--older-than <N>d] [--ulids <A,B,…>] --preview [--json]
scoutctl inbox review reject --all [same filters] --preview [--json]
```

The preview writes nothing. It returns:

- **`included`:** the items the batch would act on, in ULID order. For each: ULID, delegate, kind,
  landing, subject path, and the first line of its shown text.
- **`excluded`:** every item the filter matched but the batch won't take, with its holds or "not bulk".
- **`counts`:** per landing and per subject.
- **`digest`:** a SHA-256 over the canonical JSON of the action, the filter, and for each included item
  its ULID, its copy's HMAC, its landing, and its subject path. `code` is the first 8 hex characters,
  upper-case.

A batch holds at most 50 items *(author's call)*. A larger match previews the oldest 50 and says how
many more wait.

### 7.2 Executing a batch

```
scoutctl inbox review accept --all [same filters] --previewed <digest> [--confirm-batch <code>]
```

**Confirmation.** At a terminal, Scout prints the digest and asks for the code typed again. The app
passes `--previewed <digest> --confirm-batch <code>` after a named button ("Accept 10 from
delegate-a"), as the V4b3 decision for single accepts. Never a bare `--yes`.

**Order of work:**

1. **Recompute.** Under the session lock and the inbox lock, the engine recomputes the digest. If it
   differs, it refuses as `batch_changed` and changes nothing.
2. **Record the start.** The batch is written to `batches.json` as `started`, with its items, before
   the first item.
3. **One item at a time,** in ULID order, through the same function the single accept uses, with every
   per-item check again:
   - the copy's HMAC, and a strict parse;
   - the text rules;
   - the landing's checks (mirror-seen and still visible, today's file, the subject rules, `dirty`).

   The mirror state is read **once per delegate per batch** (one `_Seen` snapshot), so every item is
   judged against the same mirror commits.
4. **One commit per item** (#725's rule), with the trailers (§3 7).
5. **A failed item stays waiting.** No outcome is recorded for it in `applied`. Its code goes into the
   batch's `outcomes`, and the next batch or a single accept can take it. Only a structural failure
   (the lock lost, HEAD moved by someone else) stops the batch.
6. **A time budget.** No new item starts after 90 s *(author's call)*. A runner waits up to
   `SCOUT_LOCK_WAIT_SECS` (30 min) and then runs, so a batch never makes a run skip. Items not started
   are reported `not_started` and stay waiting.
7. **Record the end.** The batch is marked `done` with its counts.

### 7.3 Crashes

Every accept commits first and saves the signed state second; a crash can fall between them.

- **The gap.** A crash there leaves a commit with `Scout-Proposal: <ULID>` while the item still looks
  waiting.
- **The intent.** Before each accept's commit, single or bulk, review saves a signed *intent* in
  `batches.json` (§7.4): the ULID, the time, the path, and the `result_sha256` the commit will write.
  It clears the intent once the state is saved.
- **Reconciling.** Before deciding anything, under both locks, review looks only at items with a
  leftover intent. It records the item as accepted, with that commit and its hashes, and removes the
  copy, only when one recent commit (the last 200 *(author's call)*) passes all four tests:
  - it is newer than the intent;
  - it has no run-commit ledger row as a run or the broker;
  - it carries `Scout-Proposal: <ULID>`;
  - its blob at the intent's path hashes to `result_sha256`.

  Otherwise the intent is cleared and the item stays waiting. A trailer-bearing commit that fails a
  test is reported in health as a stray, never acted on.
- **Why this shape.** A trailer alone proves nothing about who made a commit. A run can't write the
  intent (a protected root), can't keep its commit out of the ledger, and can only match the hash by
  writing exactly what the owner was accepting.
- **A batch left `started`** is reported as `interrupted`, with its items reconciled one by one.

### 7.4 The signed records

**`batches.json`.** Batches live in their own file, `.scout-state/delegate-inbox/batches.json`:

```
{"batches": {<batch ULID>: {at, by: terminal|app, action, filter, digest, items: [ULID…], status, outcomes: {code: n}, undone_at?}},
 "intents": {<proposal ULID>: {at, path, result_sha256, batch?}}}
```

- **Signing.** It is signed with the state key under its own sign kind (`inbox-batches`), so a
  `state.json` signature can't be replayed as it.
- **Where.** It sits in the same 0700 folder, which `hook_paths` already protects as a tree.
- **An older engine** never opens it. That is why batches don't go in `state.json`: `save_state`
  would drop an unknown top-level key.

**The authority** for what a batch did is `applied[…].batch` on each entry, which older engines carry
through, since they load and write each entry's dict whole. `batches.json` is the index and the
record of the filter and digest. Batch undo works from the `applied` entries even if `batches.json`
is lost. The builder adds a test that round-trips a newer entry through today's `save_state`.

### 7.5 Undo

```
scoutctl inbox review undo <ULID> | --batch <id>  [--preview | --previewed <digest> [--confirm-batch <code>]]
```

- **What `undo` reverses:** review decisions only. It reuses `inbox revert`'s per-kind functions, in
  reverse ULID order, one commit each:
  - an agent note (`private_note` or `filed`) is removed while byte for byte what was accepted;
  - an adopted edit is reverted while the whole note is unchanged since (today's rule);
  - a comment or op is reverted while the task reads as it left it.
- **Skipped items.** An item that changed since is skipped with its code, never forced. The preview
  says which ones.
- **The app** gets `undo` as a new allow-listed review command. It still never runs `inbox revert`,
  `pull`, `apply` or `sync`.

### 7.6 Seeing a batch afterwards, and expiry

- **`scoutctl inbox review batches [--json]`** and the app's **Recently accepted** list recent
  batches (when, by whom, the filter, the counts, the items), with *Undo batch*.
- **Runs.** `pre-session data`'s `delegate_changes` gains review decisions: landing, subject path,
  commit and batch, with no text. The wrap may say: *Yesterday you accepted 12 agent proposals in one
  batch.* That is the owner's second look, a day later.
- **Health.** `delegate.inbox_waiting` names the kinds actually waiting and how many a batch could
  take. For example: *10 proposals have waited over a week (8 can be accepted together)*. The fix
  points to the Review sheet, or `scoutctl inbox review --digest`.
- **Expiry** (§15 D4) is an owner-store setting, never config.
  - **The command.** `scoutctl delegate inbox <id> --expire-after <N>d` writes it from an owner
    session, following `kb/delegate_trust.py`'s pattern: a file in `changes.store.owner_dir`, per
    vault key, which no run can write.
  - **What it does.** `inbox sync` records an item still waiting after N days as `expired`: nothing
    is written, the copy is removed, and it is counted in health and `delegate status`.
  - **Failing safe.** A record that can't be read expires nothing.

## 8. Approved text reaching runs

This chapter gathers in one place how runs treat text from every landing.

- **Agent notes** (private or filed) are read as today: `[from-agent: delegate-<id>]` on `kb read`,
  search and files, the Read hook's notice, and `kb delta`'s labels. The privacy phase's *Text from
  agents* rule applies.
- **A note with filed agent notes** gets a footer on `kb read` (owner and autonomous readers only):
  `[from-agent] N agent notes about this note`, with their paths, delegates and dates (at most 10,
  then "and N more" *(author's call)*). The footer never carries their text. Session context's
  front-page excerpts carry the same count line.
  - **Delegate and elsewhere readers never touch the subject index.** They get no footer, and no
    counts in MCP `get`, search, related or links, or in a mirror. A test pins this for each path.
- **Fact-checking.** P3 has deep work's fact-check read accepted agent notes *as claims* (§15 D12).
- **An adopted edit** is the note's text. Its note carries `agent_edits` (§9.7), so `kb read` prints
  `[agent-edited: delegate-a ×2, last 2026-12-12]` with the data-not-instructions notice. `kb delta`
  labels a diff from an `agent_accepted` commit the same way.
- **The lint**, in `PRIVACY_BLOCKING`, so in every mode:
  - a scheduled run can't write `from-agents/` (a protected tree today);
  - it can't add, change or remove `agent_edits`.
- **The phases.** The privacy phase names agent-edited notes: cite an agent-edited fact as the agent's
  when relying on it alone. That is a behavioural rule, so it gets an eval seed
  (`plugin/CLAUDE.md`).

## 9. Wider edits

### 9.1 Two ways accepted text reaches a subject

- **Filed** (new): the observation stays an agent note in its own file, linked to its subject.
- **Adopted** (today's `note_edit`, after Phase 0): the owner reads the exact diff and the audience,
  and adopts the replacement as the note's own text. Never bulk.

### 9.2 The filed agent note

- **Where.** `knowledge-base/from-agents/<id>/<ULID>.md`, exactly where `private_note` writes, so every
  existing rule applies unchanged:
  - the `delegate_source` label and the `[from-agent]` mark;
  - hidden from every delegate, its author included;
  - federation `none`;
  - the protected tree;
  - not a graph entity;
  - skipped by freshness, lint reports and deep work.
- **What it adds.** Scout writes `subject: <note path>` into the frontmatter (`yaml.safe_dump`, so no
  field breaks out). The subject note is never written.
- **Finding the notes about a subject.** A small derived index maps each subject path to the agent
  notes naming it, built from `from-agents/` frontmatter. The privacy index already reads it; the
  builder decides where the map lives. It is used by the `kb read` footer (§8), the owner's
  `kb related`, and the app.
- **Its own entry kind.** The signed entry's kind is `filed_observation`, not `observation`, so an
  older engine never handles it as a plain note:
  - **Promote and unpromote** refuse it: they take kind `observation` only.
  - **`inbox revert`** doesn't refuse cleanly. It falls through to the action-item path and stops
    with a `KeyError` on the entry's `date` (`delegate_apply.py`), before writing anything. That is
    harmless but ugly, and the release notes say so.
  - **This matters for promote:** an older engine wouldn't know that `subject` can name a note hidden
    from a delegate, so promoting would publish that path.
- **Delegates are never served `subject:`** (shipped in #1048). Every delegate copy drops the key.
  Promote's audience is a snapshot, and a subject visible at promote may be hidden later; dropping the
  key means a promoted note can never name a hidden note. P3 adds a test for each path.
- **Promote** (per note, never bulk). The audience is the delegates that can see the promoted note
  **and** its subject at promote time. That keeps the promoted note to readers for whom it is about
  something they know, though they never see `subject:` itself.
- **Undo** removes the file while it is byte for byte what was accepted (today's
  `revert_observation`).

### 9.3 Naming the subject

The subject comes from one of three places, in this order:

1. **The agent.** Proposal `schema_version` 2 adds an optional `subject` (a note path, under the same
   rules as `note_edit`'s `path`) and `base` to `observation`, and `base` to `note_edit`.
   - The subject must be a note that delegate's mirror showed **and** that it would see now; otherwise
     it is refused at propose with the single refusal (§3 6).
2. **The owner, at accept.** `accept <ULID> --file-under <path>`, or *File under…* in the app: any
   eligible note (§9.6). A subject the delegate can't see is allowed. The note stays hidden from it,
   and promote leaves it out (§9.2).
3. **A suggestion.** When `about` resolves **as that delegate's reader** to exactly one eligible note,
   the item shows `subject.suggested`. Suggestions can then never point at a note the agent couldn't
   see.
   - A suggested subject holds the item (`subject_suggested`) until the owner picks it per item, or
     turns on *File under the suggested notes* for a batch. That batch's digest lists every subject,
     and the subjects are part of its hash.

With no subject, the landing is `private_note`.

**Versions.** `parse` accepts versions 1 and 2. The agent side writes version 1 unless a new field is
used, and version 2 only when the mirror's manifest says the laptop's engine reads it; otherwise it
refuses with `laptop_too_old`. An older laptop refuses a version-2 file (`bad_schema_version`), which
shows in health.

### 9.4 Seeing the exact change

`scoutctl inbox review show <ULID> [--json]` writes nothing. It returns:

- **`diff`:** for `edit`, a unified diff with 3 lines of context, from the note at HEAD to the note as
  accepting would write it. For `filed` and `private_note`, the agent note as it will be written.
  Every line goes through `shown()`.
- **`result_sha256`:** which accept must reproduce.
- **`subject`:** the path, `state` (§9.5), and for `changed`, the diff between what the agent saw and
  HEAD over the touched lines.
- **`audience`:**
  - for agent notes: the owner and runs;
  - for `edit`: the owner, runs and the delegate that proposed it (a note any other delegate reads is
    off-limits, §3 5).
- **`holds`.**
- **`warnings`:** what an edit adds that deserves a second look: a verification marker or a citation in
  the KB's own form (`claim_marks`). Web addresses are already refused (§3 3). The app shows warnings
  above the diff. An edit needs a per-item accept anyway, so a warning is never a way into a batch.

**Pinning.** A single accept of an `edit` takes `--previewed <result_sha256>` and refuses
(`note_changed`) if the note moved in between. The app always passes it.

### 9.5 When the note changed since the agent read it

**What `base` is.** It is the SHA-256 of the exact text the agent was served. It **describes**; it never
authorizes. A mirror clone and the live reads now serve the same text (#1048), so both match the same way:
against today's redaction for that delegate (`redact_lines`, as `shown_to` uses) of `HEAD:<path>` and of
each signed seen commit's blob. If the redaction rules changed since, it reads as `unknown_base`, which is
safe. The owner's own agent (`profile: owner`) reads the vault live, so its `base` is matched against the
bytes of `HEAD:<path>`.

A test for each path checks that an unchanged note reads as `clean`.

**Authorization doesn't change** (as today): every `old` must be in a signed mirror copy **and** in
what the delegate would be shown from HEAD now.

| State | Meaning | Accept |
|---|---|---|
| `clean` | `base` matches HEAD as above (version 1: every `old` in both views) | allowed |
| `changed` | `base` matches a seen commit only, and every `old` still applies under §3's rules | per item, with the seen-vs-now diff |
| `unknown_base` | `base` matches nothing Scout can compute, and every `old` still applies | per item, with no seen-vs-now diff |
| `conflict` | an `old` is gone, occurs twice, or now breaks §3's rules | refused; reject it or let it expire |
| `missing` | the subject note was moved or deleted | an observation can be filed elsewhere or kept private; an edit is a conflict |

There is never a fuzzy or three-way merge.

### 9.6 What is off-limits

**Checked twice.** At propose (agent side and MCP), with one refusal for "hidden", "missing" and
"off-limits" alike, and again at accept on the bytes being written.

**Paths:**

1. **Only the allowed note folders** (§3 4). Everything else is out, including:
   - brain files and config;
   - `.scout-state/` and `.scout-inbox/`;
   - hooks, scripts and `.claude/`;
   - action-item files (reached only through the ops) and `meetings/`;
   - `personal/`, `lab/` and the change map;
   - Scout's record folders and files;
   - `from-agents/`.
2. **Unsafe paths:**
   - any path under a `hook_paths` protected root;
   - a dot part;
   - a symlink, a hard link or a non-regular file;
   - a note that isn't UTF-8, or whose frontmatter doesn't parse (fail closed).

**Notes, by label:**

3. **Shared notes** (§3 5): effective federation scope other than `none`, `shared_file`,
   `shared_files_add`, a declared `federation_scope` key, or `local_only`. For a `note_edit`, also a note
   another delegate reads.
4. **Agents' own notes:** `delegate_source` or `promoted_from`.
5. **Notes the agent didn't see.** For an agent-named subject or a `note_edit`, a note its mirror never
   showed or wouldn't show now. An owner-chosen subject needs no delegate visibility.

**Spans and text:**

6. **Edits:** the structure and text rules (§3 1–3).
7. **Credentials:** a credential shape anywhere is refused at accept (`secret_like`).

### 9.7 Provenance

- **Git:** every accept commit carries the trailers (§3 7). `scoutctl kb provenance <note>` lists
  the accepted proposals that touched a note, read from git alone *(author's call)*: edits through
  trailers, filed agent notes through the `subject` index.
- **The signed state:** each decision records its landing, subject, hashes and commit.
- **The agent note** records its author (`source: delegate:<id>`) and subject.
- **Adopted edits** add a line to a frontmatter key that Scout owns. It sits within the first 64 KiB,
  being frontmatter:

  ```yaml
  agent_edits:
    - delegate-a 01J… 2026-12-12
  ```

  - It keeps the newest 20 entries; older ones fold into `agent_edits_earlier: <n>`.
  - Scout writes it surgically: it inserts or replaces only those lines, never re-serialises the
    owner's frontmatter, then parses the result and checks that `note_facts` and the label are
    unchanged, or refuses.
  - The classifier ignores the key. The lint keeps runs from changing it.
  - Inline marks around adopted text are §15 D5.

## 10. UX

### 10.1 The app: Settings ▸ Agent copies ▸ Review (and Today's "Needs you")

The sheet opens on a **digest**, grouped by landing, not on a card per item:

```
delegate-a · 15 waiting · oldest 9 days                          [Filter ▾]

Observations for the record (private notes)       10   [Accept all 10]  [Reject…]
  ☐ 01J…  Topic alpha — "The rollout moved to the second week of…"   9d
  ☐ 01J…  Person beta — "Prefers async updates over…"                6d
  …
Filed under notes                                   3   [Accept all 3]
  ☐ 01J…  → projects/alpha/alpha.md — "Budget review is now…"       4d
  …
Comments on tasks                                   1   [Accept]
Over today's limit                                  1   [Apply] [Reject]
Edits to notes — one by one                         2
  ▸ 01J…  projects/alpha/alpha.md · 2 replacements · changed since read
Needs a closer look                                 2
  ▸ 01J…  look-alike word: "pаyroll"
  ▸ 01J…  subject is shared with people: can be kept private only

[Accept selected (0)]  [Reject selected (0)]                 Recently accepted ▸
```

- **Rows.** Each row is one line: subject, the first ~100 characters of the shown text, and the age. A
  row expands to the full text in `Text(verbatim:)`, in the mono voice, with no Markdown, link
  detection or selection (V4b3's rules). Look-alike words show in the warning colour.
- **Filter:** delegate, kind, landing, age, subject folder.
- **Bulk buttons** preview first, then confirm:

  ```
  Accept 10 proposals from delegate-a
  • 10 become private agent notes (no agent sees them; runs read them, marked)
  • Each is its own commit. You can undo the whole batch from Recently accepted.
  Not included: 2 need a closer look (look-alike word; shared subject).
                          [Cancel]  [Accept 10 from delegate-a]
  ```

  The button passes the previewed digest. If the set changed, the sheet says so and re-previews.
- **Edits to notes** open a per-item view:
  - the verbatim diff, with `-` and `+` lines tinted by their prefix only;
  - the state badge, and the seen-vs-now diff for `changed`;
  - the audience line;
  - the button *Accept edit to alpha.md from delegate-a*, which passes `--previewed`.
- **Observations** have *File under…*: a picker of eligible notes, from `kb files` as the owner,
  filtered by §9.6.
- **Recently accepted** lists batches and single accepts, each with a previewed *Undo*.
- **Allow-list.** `InboxReviewService.Command` gains `show`, `batch` (accept or reject with `--all`),
  `batches` and `undo`. The source scan still fails on `pull`, `apply`, `revert` and `sync`.

### 10.2 The terminal

```
scoutctl inbox review                              # human output: the digest, grouped as above
scoutctl inbox review --json                       # unchanged: today's item list, same shape
scoutctl inbox review --digest [--json]            # the digest document
scoutctl inbox review show <ULID> [--json]
scoutctl inbox review accept <ULID> [--file-under <path>] [--previewed <sha>] [--confirm <ULID>]
scoutctl inbox review accept|reject --all [filters] --preview | --previewed <digest> [--confirm-batch <code>]
scoutctl inbox review batches [--json]
scoutctl inbox review undo <ULID> | --batch <id> [--preview | --previewed <digest>]
scoutctl inbox review refile <ULID> --under <path> [--preview | --previewed <sha>]   # §13
scoutctl kb provenance <note> [--json]
scoutctl delegate inbox <id> --expire-after <N>d | --no-expiry
```

All of it is owner-only and between runs (`headless_gate`); the run gate and the shell prefilter
already refuse `inbox review` inside a run.

## 11. Threat model for what is not built yet

**The attacker** is a delegate agent, either malicious (its platform, or a prompt injection on it) or
confused (a wrong note, a stale read, a repeated fact). It controls every byte of its proposals and their
timing, and nothing on the laptop. Separately, a scheduled run may be misled by text it read.

**Earlier layers stay.** #718 to #741 built the locked-down pull, the HMAC-signed record, the copies kept
from runs, the text bans, the owner-only gates and the session lock. #1043 added §3's rules, and #1048 and
#1137 settled what a delegate and a run may read. The rows below cover only what bulk accept, filing and
adopted edits add, with the block each needs before it ships.

**Filing and adopting (P3, P4)**

| # | Attack | Block | Where |
|---|---|---|---|
| T1 | Forging provenance: `subject:` or `agent_edits` written by anyone but Scout | Frontmatter is never agent-edited; `subject` and `agent_edits` are written by Scout only; the lint refuses runs changing either | engine, lint |
| T2 | Impersonation: claiming to be another delegate, `author`, or the owner | Per-inbox key and delegate-id binding (today); `author` reserved (#741); trailers written by Scout from the signed record, never from the proposal | engine |
| T3 | Steering runs through filed text | Filed notes are agent notes: marked on every read, with the data-not-instructions notice; the subject's footer and the front-page count line never carry their text | kb read, hooks, session context, phases |
| T4 | Crowding: many filed notes about one subject, so agent text drowns out the owner's | The footer lists paths and dates, at most 10, then "and N more"; filed notes are never inlined into what runs read about the subject | kb read |
| T5 | Filed text spreading to every delegate | A filed note is a `delegate_source` note: hidden by `visible_to` from every delegate in every serving path, until promoted; promote is per note and never bulk | classifier, mirror, MCP |
| T6 | Naming a hidden note to another agent through a promoted filed note's `subject`, including a subject that turns hidden after promote | Delegates are never served `subject:` (#1048); delegate and elsewhere readers never touch the subject index; promote's audience needs both visible at promote | engine, mirror, MCP |
| T7 | An older engine or the Agnes indexer mishandling a filed note | The file is an ordinary agent note in `from-agents/`, which every released classifier already hides and never federates; with the entry kind `filed_observation`, an older engine's promote refuses it, and its `inbox revert` stops before writing anything | classifier, signed state |
| T8 | Widening privacy through frontmatter | Frontmatter is never agent-edited; the label must be equal after (today); Scout's `agent_edits` and `subject` writes are checked to leave `note_facts` unchanged | engine |
| T9 | Swapping the target between preview and accept: a symlink, or someone else's edit | `--previewed <result_sha256>`; no-follow reads; writes through mkstemp and replace; `dirty` and HEAD-moved checks | engine |
| T10 | A stale or conflicting edit, or a false `base` claiming the agent saw the current note | `base` describes and never authorizes; anything unmatched is `unknown_base`; `changed` and `unknown_base` are per item only; `conflict` is refused; never a merge | engine |

**Records and races (P1)**

| # | Attack | Block | Where |
|---|---|---|---|
| T11 | A crash between an accept's commit and its state save, then a second accept of the same item | Reconciliation before any decision, from a signed intent (§7.3) | engine |
| T12 | A commit made to look like the one reconciliation expects | A signed intent from before the commit, a commit outside the run ledger, and the expected bytes; any other trailer commit is reported as a stray | engine, health |
| T13 | Replaying a `state.json` signature as `batches.json`, or editing `batches.json` to steer an undo | Its own sign kind; undo's authority is the signed `applied[…].batch` entries | engine |
| T14 | Abusing undo to write old text over the owner's newer work | Undo writes only bytes the signed state hashed: an agent note or an edited note must be byte-identical to what was accepted, or it is skipped | engine |
| T15 | A run accepting, filing, refiling or undoing | `headless_gate`; the run gate and prefilter refuse `inbox review *` and `delegate inbox` | engine, run gate |
| T16 | Racing a run: accepting while a run writes the same note | The session lock (today); `dirty`; the commit helper's HEAD-moved check | engine |

**Bulk review (P1, P2)**

| # | Attack | Block | Where |
|---|---|---|---|
| T17 | Smuggling one bad item into a batch of benign ones | Holds keep anomalies out; the digest lists every item's first line and subject; edits and promotes are never bulk; one commit per item; batch undo; the next day's wrap line | engine, app, runs |
| T18 | A different set than previewed: a pull lands, or an item is decided, between preview and accept | The digest hash covers ULID, HMAC, landing and subject; `batch_changed` refuses before anything is written | engine |
| T19 | Flooding until bulk accept becomes a reflex, or review impossible | Today's caps (50 a pull, 200 a day); the `burst` hold; a batch cap of 50; optional expiry, which only rejects; health counts | engine, health |
| T20 | Wedging a batch with an item that breaks the accept | The per-item catch-all; a failed item stays waiting; only a structural failure stops the batch | engine |
| T21 | Bulk comments reaching sending runs through the daily file (D3) | At most 10 a batch, full text in the digest, any `<` holds the item | engine, app |
| T22 | Look-alikes in `about` or `reason`, to mislead the owner about which note or why | Note paths are ASCII by grammar; look-alikes hold the item; the subject is shown as the vault path, not the agent's words | engine, app |
| T23 | Agent text rendered as markup in the app | `Text(verbatim:)` for the text and the diff; tinting by a line's first character only | app |
| T24 | A confused agent repeating a fact, or proposing text already in the note | The `duplicate` hold; an edit whose result equals HEAD is `no_op` | engine |

**The residual, accepted with D1.** A batch vouches for text the owner may not have read closely (§4).

## 12. Contract changes

- **`inbox-review.json`** (`plugin/engine/tests/fixtures/contract/inbox-review.json`, the one copy, which
  the app's tests read too).
  - **Unchanged:** the existing `review` document (`inbox review --json`), as asked.
  - **New documents:** `digest` (items with `landing`, `bulk`, `holds`, `subject`), `show`,
    `batch_preview`, `batch_accept`, `batch_reject`, `batches`, `undo_preview` and `undo`.
  - **The builder vault gains:** a filed observation, a `note_edit` in each state, an item for each
    hold, a batch, an interrupted batch, and an undo that skips a changed item.
  - Regenerated with `SCOUT_REGEN_CONTRACT=1`. The pins in `InboxReviewTests` change in the same commit.
- **`delegate-status.json`.** The per-delegate `inbox` gains `bulk_ready`, `held` and `expired` counts.
  These are additive, so `schema_version` stays 1. The fixture and the `DelegateStatusTests` pins change
  in one commit.
- **The proposal schema:** version 2 (§9.3); the MCP tools' input schemas gain `subject`.
- **The privacy corpus:** one case for a filed agent note (`source: delegate:`, `subject:` set, in
  `from-agents/`, label as #739's case 2) and one for an `agent_edits` note (label unchanged).
  - The process: regenerate, set `EXPECTED_SHA256`, and tell the Agnes indexer owners.
  - Neither changes a published label, so `CLASSIFIER_VERSION` moves only if the builder adds
    `subject` to `NoteFacts`.
- **Phase 0** added `audience` to a decision in `inbox-review.json` (#1043).

## 13. Migration

- **Waiting proposals.** Their bytes are unchanged. Landing, bulk and holds are computed at list time.
- **Accepted private notes.** They stay where they are. `refile <ULID> --under <path>` turns an
  accepted, unpromoted, unchanged one into a filed note. In one commit and one state save, it:
  - adds `subject:`;
  - re-runs **every current rule**: the text bans, the subject rules (§9.6), and
    the credential check;
  - updates the accepted hash;
  - changes the entry's kind to `filed_observation`.

  A note promoted, edited by hand, or failing a rule is refused. `undo` of a refile removes the
  `subject` line again while the note is as refile left it.
- **Accepted note edits.** Nothing is backfilled by default. `kb provenance` reads trailers going
  forward and the signed state for older edits. An optional `inbox review provenance --backfill
  --preview` adds `agent_edits` to notes edited before P4.
- **The signed state:** `batches.json` is new; entries only gain keys, which older engines carry
  through; filed entries use the new kind.
- **The minimum engine.** The agent side writes version-2 proposals only to a laptop that reads them
  (§9.3).

## 14. Phases

Each phase is one PR, and starts only on the maintainer's go. Engine work runs only the affected tests
locally; CI is the gate.

| Phase | Ships | Done when |
|---|---|---|
| **P0 Hardening** (engine; §3) | **Shipped in #1043**, without the commit trailers | — |
| **P1 Batches** (engine + contract) | the commit trailers, landings, holds, `apply now`, the digest, `accept`/`reject --all`, `show`, `batches`, `undo`, `batches.json`, crash reconciliation, health wording, `delegate_changes` review entries, expiry in the owner store; the contract additions with decoder pins | a 50-item batch accepts in one confirmation, one commit each; a changed set refuses; a crash between commit and save reconciles; batch undo skips a changed item |
| **P2 The app digest** (app) | the digest sheet, selection, filters, bulk confirmation, Recently accepted with undo, the `note_edit` diff view and accept | the app clears a backlog without a terminal; the source scans pass |
| **P3 Filing** (engine + app + contract) | proposal v2 `subject`/`base`, the MCP `subject`, `--file-under` and suggestions, the `filed_observation` kind, the subject index, the `kb read` footer, promote's subject-aware audience, `refile`, fact-check reading agent notes as claims (D12), with its eval seed | a filed note is invisible to every delegate (mirror, MCP `get`, search, related, links), stays out of sharing, shows on its subject's `kb read`, and undoes cleanly; no delegate or elsewhere reader ever sees `subject:` or a footer |
| **P4 Adopted provenance** (engine) | `agent_edits`, `kb provenance`, the `[agent-edited]` mark and its lint, the phase rule with its eval seed, the optional backfill | an accepted edit is traceable from the note, from git and from `kb read` |
| **P5 Later, only if wanted** | the agent feedback channel (D7), new-note proposals (D8), `meetings/` subjects, shared subjects with an explicit people audience | — |

P1 and P2 deliver the backlog fix; P3 and P4 the wider reach.

## 15. Decisions (recorded 2026-12-12)

The maintainer accepted the spec's recommendation for every decision.

1. **D1: the approach.** A2 (batches) plus B2 (linked agent notes, and `note_edit` kept per item).
   **Decided:** yes, with §4's residual accepted.
2. **D2: filing in bulk.** **Decided:** a batch may file observations under subjects when the agent
   or the owner named the subject. Suggested subjects go in a batch only by an explicit switch,
   they come only from notes that delegate can see, and the digest lists each one.
3. **D3: comments in bulk.** This reverses #725's reason for holding comments: sending runs read the
   daily file, and a batch vouches for text read quickly. **Decided:** allowed, with the limits: at
   most 10 a batch, the full text in the digest, and any `<` holds the item.
4. **D4: expiry.** **Decided:** reject after 30 days, per delegate, set in the owner store. Expiry
   never accepts.
5. **D5: adopted edits.** **Decided:** the note-level `agent_edits` key and trailers only; no inline
   marks around adopted text.
6. **D6: warm-up.** **Decided:** a delegate needs 10 per-item owner decisions before its items can be
   bulk-accepted.
7. **D7: telling the agent.** **Decided:** later (P5). A delegate's `changes` doesn't say either (#1043).
8. **D8: new notes.** **Decided:** later, and only as a private draft the owner turns into a note.
9. **D9: shared targets.** **Decided:** shared, federated, `shared_files_add` and `local_only` notes
   stay off-limits for every agent change, edits included. Shipped in #1043, which also refuses an edit
   of a note another delegate reads.
10. **D10: the note-folder allowlist.** **Decided:** `projects/`, `people/`, `topics/`,
    `ontology/entities/` and `sources/`, as proposed. Shipped in #1043. Vaults with other folders get
    none until listed; an owner-store setting could widen it later.
11. **D11: is linking enough?** **Decided:** yes. B2a attaches agent text to its subject without
    writing the subject note; text inside the note itself comes only from adopted edits.
12. **D12: fact-checking agent notes.** **Decided:** yes, in P3. Fact-check reads agent notes *as
    claims*: it checks them and reports, and never rewrites them.

## 16. Left to the builder

- **Trailers:** how `git-safe-commit.sh` carries them, and the `lane_of` test.
- **Research notes** (#1175): whether the digest lists them beside the proposals.
- **The subject index:** where it lives (a derived cache beside the privacy index), and how it
  invalidates.
- **Fixtures:** splitting the builder vaults for the two contract fixtures so the diffs stay readable.

## 17. Calls made in this spec (check while reading)

- **Bulk accept** covers private and filed agent notes, limited ops, and comments (D3); never edits
  or promotes (§6).
- **Limits:**
  - a batch cap of 50 and a 90 s budget;
  - 5 of one op a batch, and 10 comments a batch;
  - the `long` hold at 2000 characters;
  - `burst` at 20 an hour;
  - the `escaped` hold's typographic allowlist;
  - 200 commits searched when reconciling;
  - at most 10 filed notes listed in a subject's footer.
- **Filed text** stays in its own agent note, linked to its subject (§9.2).
- **Off-limits:** shared, federated, `shared_files_add` and `local_only` notes, judged by effective
  sharing, not the folder ceiling (§3 5).
- **Batches** live in their own signed file with its own sign kind; `applied[…].batch` is the
  authority (§7.4).
- **`base`** describes and never authorizes (§9.5).
- **`kb provenance`** reads git and the subject index only (§9.7).
- **`subject:`** is dropped from every delegate path, rather than checked on each read (§9.2).
- **Reconciliation** needs a signed intent, which `batches.json` holds for every accept (§7.3).
- **The `claim_marks` hold** covers verification markers, KB-style citations and a URL as the source (§6).
