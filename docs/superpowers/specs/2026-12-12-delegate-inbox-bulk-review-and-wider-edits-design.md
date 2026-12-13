# Delegate inbox: bulk review and wider edits — design

Status: **draft, revision 3, for the maintainer's review.** Calls the spec author made are marked
*(author's call)*; the choices only the maintainer can make are in §15.
Builds on: the vault-access spec (`2026-10-31-vault-access-for-agents-design.md`, §7.1a and §7.1b, on the
spec branch) and #718, #725, #735, #738, #739, #740, #741, plus the `note_edit` kind and the MCP propose
tools that shipped with `scoutctl mcp serve` (v0.18.28).

**Changes in revision 3** (after the coordinator's review of revision 2):

- **§3.2's H1 fix is rebuilt on regions.**
  - **Regions.** Owner directives, HTML comments, `%%` comments, fenced blocks, `scout: user:` lines
    and the frontmatter are now *regions*. No replaced span may lie inside one, overlap one or contain
    one. That blocks rewording an owner directive, deleting a lone closer, and deleting a directive
    outright.
  - **Sequence, not counts.** Tokens are compared as a sequence by position, not as a multiset of
    kinds, which could be swapped.
- **Phase 0 gains three more holes:**
  - link-reference definitions (hidden when rendered, read raw by runs) are banned (H9);
  - accepted notes' `about` becomes a private search term, which hides that entity's lines from
    every delegate and refuses sends naming it (H10);
  - a run's commit could pass itself off as an accept commit: the run-commit ledger now always wins
    in `lane_of`.
- **Reconciliation can't be forged** (§7.3). It now needs a signed intent written before the commit,
  a commit not in the run ledger, and the expected bytes.
- **Filed notes, tightened** (§9.2):
  - delegates are never served `subject:`;
  - delegate and elsewhere readers never touch the subject index;
  - claims in agent notes are never fact-checked: named as a residual, with a new decision (D12).
- **Claims and links get a hold** (`claim_marks`), and `show` warns on them.
- **Corrected:** how an older engine fails on a filed note; the session lock moves to the residuals;
  older engines drop rows in the new lane.
- **The threat model** grows to 40 rows.

**Changes in revision 2** (after the coordinator's adversarial review of revision 1):

- **Phase 0 stands alone** (§3), shippable before anything else. It is rebuilt around one rule:
  check the *composed* result of all edits, not each edit alone. The reason is that edits placed side
  by side can mint a directive, a link or a comment that no single edit holds.
- **Phase 0 gains four holes the review found in shipped code:**
  - raw HTML passes every ban;
  - Scout's own record files can be edited;
  - an MCP probe oracle;
  - delegates learning review outcomes through `changes`.
- **H3 is corrected:** `source: shared:` notes are already invisible to delegates.
- **Filed text moves out of the subject note's body** (§5, §9.2). An observation filed under a note
  becomes an agent note in its own file, linked to its subject. Blocks in the body would leak through
  MCP reads, sit past the classifier's 64 KiB window, be published by older engines and the Agnes
  indexer, and stall runs' front-page rewrites.
- **Corrections to revision 1's claims:**
  - expiry lives in the owner store, not `scout-config.yaml`, which runs can write;
  - authorization stays "mirror copy **and** current view";
  - `base` is defined per serving path, so it can actually match;
  - `inbox review --json` keeps its shape.
- **The threat model** (§11) is rebuilt to match: 35 rows, with Phase 0's rows marked.
- **Folded in from the review:** crash reconciliation, per-item failures leaving the item waiting,
  the signing of `batches.json`, one mirror snapshot per delegate, a new entry kind for filed notes,
  narrower suggestions and warm-up, the comment-batch caveat, and the bulk-accept residual named
  outright.

## 1. Why

The Health panel says: *Delegate inbox `<id>`: 15 proposals have waited over a week for your review
(observations and comments).* The inbox works, but reviewing it one card at a time doesn't keep up with
one agent, and the owner wants it rethought in two ways:

1. **Fast bulk review.** Accept all, accept everything of one kind, reject all, accept with filters, so
   a backlog doesn't build up. Bulk accept must stay safe. That means deciding which kinds are low
   risk, which checks still run per item, how a bulk accept is reviewed afterwards and undone, and how
   the app shows one digest instead of fifteen cards.
2. **Wider reach.** Accepted observations land only in `knowledge-base/from-agents/`, a folder runs
   read but KB tooling skips. The owner wants accepted proposals to update the project, person or
   topic note they are about.

Shapes from the maintainer's vault on 2026-12-12 (counts only; read with `inbox review --json` and
`delegate status --json`):

- One delegate, 10 waiting proposals, all observations. They are 0–4 days old and 400–1300 characters
  long. None has look-alike words.
- 7 of the 10 name a subject (`about`) that resolves to an existing KB note.
- 5 accepted observations, none promoted. No note edit has been proposed yet.

## 2. What exists today (mapped on `main` at 75c0411c)

- **Kinds** (`delegate_proposals.py`, `schema_version` 1):
  - `observation`: `text`, `about`, `source`;
  - `action_item_op`: six ops, addressed by `[#TAG]`;
  - `note_edit`: `path` under `knowledge-base/`, 1–10 exact `{old, new}` replacements, and a `reason`.
  - `REVIEWED_KINDS` (observation, note_edit) are never applied by `inbox apply`.
- **`inbox review`** (`delegate_review.py`) has list, accept, reject, promote and unpromote. One item at a
  time, each confirmed by its ULID (`--confirm <ULID>`), between runs, under the session and inbox
  locks, one commit per change, recorded by ULID in the signed state.
  - A `limited` op can only be rejected there. Apply retries it on a later day, where it ends `stale`,
    because apply takes today's file only (§6.1).
- **What accepting a `note_edit` checks today:**
  - every `old` was in a signed mirror copy of the note **and** is in what the delegate would be shown
    from HEAD now;
  - every `old` occurs exactly once in the body;
  - the spans don't overlap, though they may touch: the check is `nxt < end`;
  - the frontmatter, and so the label, is unchanged.

  The edited note keeps its label, so the agent's words reach whoever can read the note. Nothing in the
  note marks them as an agent's; only the commit subject names the delegate.
- **Where agents read notes.**
  - **A delegate mirror clone:** a redacted tree.
  - **`scoutctl mcp serve`:** it serves the vault's working tree whole-note through the delegate
    reader (`read_file` gates by label and does not redact lines). Search, related and links serve
    raw bytes the same way.
- **What a run can write.** A run can write `scout-config.yaml` (`sandbox/launch.py`). Owner-only
  switches live in the owner store, a protected engine root, written only from an owner session.
  `kb/delegate_trust.py` is the pattern.
- **The signed state.** `load_state` ignores unknown top-level keys, but `save_state` writes back only
  the fields it knows. Two engine versions, the app-bundled one and a dev CLI, can write one vault.
- **The app** (`InboxReviewSheet`, `InboxReviewService`) shows one card per item. It can accept an
  observation or a held comment, and promote or unpromote. It can only **reject** a `note_edit`.

## 3. Phase 0: holes in shipped code (standalone, ship first)

This phase is independent of every decision in §15 except D10. It changes no contract and no UI. It hardens what
an agent can already do today through `note_edit`, `observation` and the MCP propose tools.

### 3.1 The holes

- **H1: minting markup by composition.** `old` may hold markup (it is matched, never written), and the
  bans run on each `new` alone. Two problems follow:
  - **Adjacent edits.** The overlap check allows touching spans. Three edits whose `new` texts are
    `//==`, `<< …instruction… >>==` and `//` each pass the bans, and together they write a well-formed
    owner directive, which deep-work runs act on as the owner's instruction. This was reproduced end
    to end through `_accept_note_edit`. The same works for `[[…]]`, `<!--`, `%%`,
    `%%privacy:allow%%` and `[#TAG]`.
  - **Neighbouring bytes.** One edit can combine with the bytes around it: `Talk to Bob` becomes
    `[x] Talk to Bob` after an existing `- `, which forges a checked task.
  - **Cutting a boundary.** An `old` can cut through an existing token: end inside `>>==//`, start
    inside a fence, delete a comment opener. That extends a directive over the agent's text, or
    reveals or hides text.
  - **Working inside a region.** An edit wholly inside an owner directive rewrites the owner's
    instruction while every marker stays put. An edit that deletes a lone closer (say
    `old = " >>==//\n\nSome owner prose"`) extends the directive over the prose that follows. An edit
    that contains a whole directive deletes the owner's instruction. Rules that look only at markers
    miss all three.
- **H2: raw HTML passes every ban.** `<img src=https://…>` loads a remote image in a renderer;
  `<span style="display:none">` and `<details>` hide text; `<a href="obsidian://…">` runs an Obsidian
  action.
- **H3: `scout: user:` and `[!` aren't banned.** The changes map counts a `scout: user:` line, in an
  interactive commit, as the owner's own inline comment. Accept commits (`inbox: …`) fall into the
  `interactive` lane (`changes/scan.lane_of`), so accepted agent text holding the marker counts as the
  owner's engagement. `[!` opens an Obsidian callout.
- **H4: shared notes can take an edit.** Accept refuses a widening, but not a note that is already
  shared with people.
  - `source: shared:` notes are **not** affected: delegates never see them (`kb/privacy.py`, the
    `visible_to` rule), so no `old` can match.
  - **Affected:** a note federated by a declared or folder-default scope, a note in a
    `shared_files_add` overlay, and, for a delegate with the owner's trust, `local_only` notes, which
    such a delegate can see.
- **H5: Scout's record files can be edited.** `note_edit` takes any `knowledge-base/…` note but
  `from-agents/`. That includes Scout's own record files, which runs read as their state:
  - the mistake audit, the review queue, the research queue and the session log;
  - `connector-health.md` and `channels.md`;
  - `lab/**` and the change map.
- **H6: the MCP propose check is a probe oracle.** `_check_note_edit` answers one way when `old` isn't
  in the agent's view, and another when it is in the view but not exactly once in the whole note. So
  an agent can learn whether hidden lines contain a string. *(Low.)*
- **H7: delegates learn review outcomes.** The `changes` verb shows commit subjects, and an accept's
  subject names the proposal. That tells the agent what was accepted, contradicting the
  no-feedback-channel decision (§15 D7). *(Low.)*
- **H8: no audience for an edit.** Promote shows exactly who will see a note. Accepting a note edit,
  which publishes the same way, shows no one.
- **H9: link-reference definitions pass every ban.** A line such as `[x]: https://… "text"` is hidden
  when the note is rendered, but runs read it raw: a URL and text the owner never sees.
- **H10: `about` becomes a private search term.**
  - **How.** Accepting an observation writes `title: <about>` into the private agent note
    (`delegate_review.py`). The outbound term extractor (`kb/outbound.py`, `note_from_text`) turns
    every private note's `name`, `aliases` and `title` into terms (`private_terms`). Nothing subtracts
    a name that visible notes also carry.
  - **The effect.** Once an agent writes `about: <an entity>`, every line naming that entity is
    likely to be:
    - redacted from every delegate's mirror;
    - refused in outbound sends;
    - refused in shared-note edits.

    So an agent can hide an entity from the other agents, and the owner's sends about it get
    refused.
  - **Probably live already:** the maintainer's vault holds accepted observations whose `about` names
    existing notes.
- **H11: a run's commit can pass as an accept commit.** This is a hole in revision 2's own §3.2 rule
  7, not in shipped code. Rule 7 put any commit with an `inbox:` subject or a `Scout-Proposal` trailer
  in the `agent_accepted` lane. A run could then label its own commit that way, and the run's verdicts
  and auto-rollback, which work by lane, would skip it.

### 3.2 The fixes

1. **Edits never touch.** The span check becomes `nxt <= end`: two edits that meet are refused, with
   "merge them into one edit".
2. **The composed-result check** runs at propose (agent side and MCP) and again at accept. It works on
   the result of applying every edit:
   - **Regions are untouchable.** The tokenizer first marks the original note's *regions*, each from
     its opener through its closer:
     - the frontmatter;
     - an owner directive (`//==<<` … `>>==//`);
     - an HTML comment (`<!--` … `-->`) and a `%%` comment;
     - a fenced block (```` ``` ```` or `~~~` line through its matching fence);
     - a `scout: user:` line.

     An opener with no closer makes a region running to the end of the note, which fails closed.
     **No replaced span may lie inside a region, overlap one, or contain one.** That covers
     rewording an owner instruction, deleting a lone closer, and deleting a directive whole. An
     agent never edits inside the owner's directives or comments, and never removes them.
   - **The tokens.** Outside regions, the tokenizer lists the inline structural tokens, with their
     positions:
     - `[[` and `]]`, and `[#TAG]`;
     - `[!` and `[from-agent`;
     - `![` and `](`;
     - a raw HTML opener (`<` followed by a letter, `/`, `!` or `?`);
     - a task checkbox at a line's start;
     - a link-reference-definition line (H9);
     - every region's opener and closer, so a region can't appear either.
   - **No cut tokens.** No replaced span may start or end inside an original token.
   - **The same sequence.** The result's tokens, in order, must equal the original's tokens outside
     the replaced spans, in order, each by kind and text. This is compared by position, not as a
     multiset of kinds, so an edit can't swap one token for another of the same count. Since every
     `new` is banned from holding any token, a token can only appear by joining across a boundary,
     and this rule catches that.
   - **Neighbouring bytes.** Every changed region, widened to whole lines in the result, passes the
     line-start rules (checkbox, fence, `scout: user:`, link-reference definition).
   - **The old rules stay:** the label and `note_facts` unchanged; each `old` exactly once.
3. **New text bans** in every text field of every kind:
   - raw HTML (`<` followed by a letter, `/`, `!` or `?`);
   - fence lines;
   - `scout: user:` (any case, whitespace squeezed, as the directive marker is matched);
   - `[!`;
   - a link-reference-definition line: optional indent of up to three spaces, `[label]:`, then
     anything (H9).
4. **Note folders by allowlist, not denylist** (H5).
   - **Allowed:** a note edit (and a filing subject, §9) must sit under `knowledge-base/projects/`,
     `people/`, `topics/`, `ontology/entities/` or `sources/` *(author's call; §15 D10)*.
   - **Also refused**, compared NFC and case-folded at any depth: a file whose stem names one of
     Scout's record files.
   - **Unchanged:** `from-agents/` stays refused.
5. **Off-limits by label** (H4): a note whose effective `federation_scope` isn't `none`, a
   `shared_file` note, a note matched by `shared_files_add`, a note with a declared `federation_scope`
   key, a `local_only` note, and an agent's own note (`delegate_source` or `promoted_from`).
   - **The ceiling is not the test.** `defaults/privacy.yaml` gives `projects/**`, `topics/**` and
     `ontology/entities/**` the ceiling `org`, so a ceiling test would refuse the very notes this spec
     is for.
6. **One answer at propose** (H6). Whether `old` is missing from the view, or found more than once in
   the view or in the whole note, the agent gets the same code and message: *edit N's old text must
   appear exactly once in the part of the note you may edit*. A hidden or missing note gets one
   refusal too.
7. **Accept commits get their own lane** (H3, H7).
   - **Trailers.** Every accept commit carries Scout-written trailers:
     - `Scout-Proposal: <ULID>`;
     - `Scout-Delegate: delegate-<id>`;
     - `Scout-Landing: <landing>`;
     - for bulk only, `Scout-Batch: <id>`.
   - **The ledger wins** (H11). `lane_of` already puts a commit with a run-commit ledger row
     (`changes/run_commits`, which the runner writes and a run can't) in that run's lane, whatever
     its subject says. That check stays first, and now also overrides trailers. A run's commit can
     never reach the new lane, so verdicts and auto-rollback always see it.
   - **The lane.** Only a commit with no ledger row as a run or the broker goes in the new
     `agent_accepted` lane, when its subject starts `inbox:` or it has the trailer. It is never
     `interactive`, so never counted as the owner's engagement.
   - **Older engines.** An older engine's changes ledger refuses an unknown lane
     (`changes/models._check`) and drops those rows, so accept commits vanish from its changes map.
     That is harmless, since they aren't the owner's engagement, but the builder notes it in the
     release notes.
   - **What delegates see.** For a delegate reader, the `changes` verb shows such a commit's paths
     (when visible) with a generic subject ("edited"), never the proposal or outcome.
8. **The audience** (H8): accept's output (and `--json`) lists the delegates whose `visible_to` admits
   the edited note, plus "runs". This is the computation promote's preview already uses.
9. **`about` is never a private term** (H10).
   - **New notes.** An accepted agent note gets a neutral title, `Observation <ULID>`, and keeps the
     agent's `about` under the key `about:`, which the term extractor ignores. Promote's preview and
     the app show `about` from there.
   - **Every note, existing ones included.** For a `delegate_source` note, `note_from_text` skips
     `name`, `aliases` and `title` and keeps only its path terms. This fixes notes accepted before
     P0 without rewriting them, so their accepted hashes and undo still hold.
   - **A test** checks that an accepted note whose `about` names a visible entity leaves that
     entity's lines in a delegate's mirror, and doesn't change outbound refusals.

**Done when.** A hostile-edit corpus is refused at propose and at accept. It holds:

- every adjacency and neighbour-byte probe from the review's repro;
- a cut fence, comment and directive;
- an edit inside a directive, one deleting a lone closer, and one containing a whole directive;
- a swap of two tokens of the same kind;
- raw HTML, and a link-reference definition, in each field;
- `scout: user:` and `[!`;
- a record file and a shared note.

Also:

- legitimate edits next to existing links and directives still pass;
- the changes map leaves accept commits out of engagement;
- a run's commit with an `inbox:` subject or a `Scout-Proposal` trailer stays in its run's lane;
- a delegate's `changes` shows no proposal subject;
- an accepted note's `about` no longer redacts or refuses anything.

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
  - **it leaks:** MCP `get`, search, related and links serve the note's raw bytes to any delegate that
    can read the note, so every block would need stripping in every read path;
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
| held `add-comment` | `comment`: a `delegate-<id>:` comment in today's daily file | §15 D3: if allowed, at most 10 a batch, full text shown, and any `<` holds it | short and marked by author, but sending runs read the daily file, which is why #725 held it |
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
| `secret_like` | a credential shape (`redact.py`'s patterns plus common key prefixes); also refused at accept (§9.6) |
| `claim_marks` | the text carries Scout's verification markers (`[verified]`, `[single-source]` and the rest of the KB's set), a citation in the KB's own form (`per [<source> …]`), or a URL. Runs read these as evidence, so the owner looks at each one |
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
4. **One commit per item** (#725's rule), with the trailers (§3.2 7).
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
- **Why this shape.** Runs can see waiting ULIDs, and they reach the network. Trusting any commit's
  trailer would let a hijacked run mark a waiting proposal accepted and so suppress it. A run can't
  write the intent (a protected root), can't keep its commit out of the ledger, and can only match
  the hash by writing exactly what the owner was accepting.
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
- **Fact-checking.** Deep work's fact-check skips `from-agents/` (`kb-management.md`), so claims in
  agent notes are never checked against sources. That is named as a residual (§11), and P3 asks the
  maintainer whether fact-check should read agent notes *as claims* (§15 D12).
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
- **Delegates are never served `subject:`.** Every delegate path drops the key: mirror copies, MCP
  `get` (which serves frontmatter scalars), search, related and links. Promote's audience is a
  snapshot, and a subject visible at promote may be hidden later; dropping the key means a promoted
  note can never name a hidden note. A test pins this for each path.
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
     it is refused at propose with the single refusal (§3.2 6).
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
  - for `edit`: every delegate whose `visible_to` admits the note, by id, plus runs.
- **`holds`.**
- **`warnings`:** what an edit adds that runs would read as evidence:
  - a verification marker or a citation in the KB's own form (`claim_marks`);
  - every URL the edit adds that the note didn't have, listed by host. In `sources/` an added URL is a
    new source, and the warning says so in those words.

  The app shows them above the diff. An edit with a warning needs the per-item accept it already
  needs, so a warning is never a way into a batch.

**Pinning.** A single accept of an `edit` takes `--previewed <result_sha256>` and refuses
(`note_changed`) if the note moved in between. The app always passes it.

### 9.5 When the note changed since the agent read it

**What `base` is.** It is the SHA-256 of the exact bytes the agent was served, defined per serving
path. It **describes**; it never authorizes:

- **Through `scoutctl mcp serve`:** the raw bytes `read_file` returned. MCP doesn't redact lines.
  - Matched against: `HEAD:<path>`, and `<c>:<path>` for each signed seen commit `c` (`_Seen` gives
    commit ids, and `git show` gives that commit's blob).
- **Through a mirror clone:** the checked-out file's bytes, which are redacted.
  - Matched against: today's redaction for that delegate (`redact_lines`, as `shown_to` uses) of
    `HEAD:<path>` and of each seen commit's blob. If the redaction rules changed since, it reads as
    `unknown_base`, which is safe.

A test for each path checks that an unchanged note reads as `clean`.

**Authorization doesn't change** (as today): every `old` must be in a signed mirror copy **and** in
what the delegate would be shown from HEAD now.

| State | Meaning | Accept |
|---|---|---|
| `clean` | `base` matches HEAD as above (version 1: every `old` in both views) | allowed |
| `changed` | `base` matches a seen commit only, and every `old` still applies under Phase 0's rules | per item, with the seen-vs-now diff |
| `unknown_base` | `base` matches nothing Scout can compute, and every `old` still applies | per item, with no seen-vs-now diff |
| `conflict` | an `old` is gone, occurs twice, or now breaks Phase 0's rules | refused; reject it or let it expire |
| `missing` | the subject note was moved or deleted | an observation can be filed elsewhere or kept private; an edit is a conflict |

There is never a fuzzy or three-way merge.

### 9.6 What is off-limits

**Checked twice.** At propose (agent side and MCP), with one refusal for "hidden", "missing" and
"off-limits" alike, and again at accept on the bytes being written.

**Paths:**

1. **Only the allowed note folders** (§3.2 4). Everything else is out, including:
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

3. **Shared notes** (§3.2 5): effective federation scope other than `none`, `shared_file`,
   `shared_files_add`, a declared `federation_scope` key, or `local_only`.
4. **Agents' own notes:** `delegate_source` or `promoted_from`.
5. **Notes the agent didn't see.** For an agent-named subject or a `note_edit`, a note its mirror never
   showed or wouldn't show now. An owner-chosen subject needs no delegate visibility.

**Spans and text:**

6. **Edits:** Phase 0's composed-result rules (§3.2 1–3).
7. **Credentials:** a credential shape anywhere is refused at accept (`secret_like`).

### 9.7 Provenance

- **Git:** every accept commit carries the trailers (§3.2 7). `scoutctl kb provenance <note>` lists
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

## 11. Threat model

**The attacker** is a delegate agent, either malicious (its platform, or a prompt injection on it) or
confused (a wrong note, a stale read, a repeated fact).

- It controls every byte of its proposals and their timing, and nothing on the laptop.
- Separately, a scheduled run may be hijacked by text it read.

**Earlier layers stay.** #718 to #741 built the locked-down pull, the HMAC-signed record, the copies
kept from runs, the text bans, the owner-only gates and the session lock. This model covers what bulk
accept and wider edits add, and the shipped holes Phase 0 closes. Every row names its block and where
the block lives. **P0** marks the rows Phase 0 closes in shipped code.

**Minting markup and forging the owner**

| # | Attack | Block | Where |
|---|---|---|---|
| T1 | Minting by adjacency: edits side by side whose `new` texts join into a directive, a link, a comment, `%%privacy:allow%%` or `[#TAG]` (H1) | Edits may not touch; the composed result may hold no token the original didn't, minus replaced ones (§3.2 1–2) | engine, at propose and accept; **P0** |
| T2 | Minting with neighbouring bytes: a `new` that combines with the bytes around it, such as `[x] …` after `- ` (H1) | Changed regions widened to whole lines pass the line-start rules (§3.2 2) | engine; **P0** |
| T3 | Cutting or working inside a region: an `old` that starts, ends or lies inside a directive, comment, fence or `%%`, or that deletes a lone closer or a whole directive, to reword the owner's instruction, extend it over agent text, delete it, or reveal or hide text (H1) | Regions are untouchable: no replaced span may lie inside, overlap or contain one; tokens are compared as a positional sequence (§3.2 2) | engine; **P0** |
| T4 | Raw HTML: a remote image that reports when it's read, hidden text, an `obsidian://` action (H2) | `<` followed by a letter, `/`, `!` or `?` is banned in every field; the app renders verbatim | engine, app; **P0** |
| T5 | Faking the owner's engagement: `scout: user:` in accepted text, counted as an owner inline comment (H3) | Ban; accept commits go in the `agent_accepted` lane by subject and trailer, never ahead of the run ledger | engine, changes map; **P0** |
| T6 | Forging provenance: `[from-agent`, `[!`, `subject:` or `agent_edits` in text, to make text look like another agent's, promoted, or the owner's | Bans on `[from-agent` and `[!`; frontmatter is never agent-edited; `subject` and `agent_edits` are written by Scout only; lint refuses runs changing either | engine, lint |
| T7 | Impersonation: claiming to be another delegate, `author`, or the owner | Per-inbox key and delegate-id binding (today); `author` reserved (#741); trailers written by Scout from the signed record, never from the proposal | engine |

**Steering runs**

| # | Attack | Block | Where |
|---|---|---|---|
| T8 | Editing Scout's own record files (mistake audit, review and research queues, session log, connector health, lab, change map) that runs read as their state (H5) | The note-folder allowlist, plus record-file stems refused at any depth (§3.2 4) | engine; **P0** |
| T9 | Injecting runs through filed text | Filed notes are agent notes: marked on every read, the data-not-instructions notice, skipped by deep work; the subject's footer and the front-page count line never carry their text | kb read, hooks, session context, phases |
| T10 | Laundering: a run paraphrasing a filed note into the subject's prose, unmarked | Filed notes sit in a protected tree runs can't write; the privacy phase's rule; paraphrase is the known residual | sandbox, hooks, phases |
| T11 | Crowding: many filed notes about one subject, so agent text drowns out the owner's | The footer lists paths and dates, at most 10, then "and N more"; filed notes are never inlined into what runs read about the subject | kb read |
| T12 | Bulk comments reaching sending runs through the daily file (D3) | Only if D3 allows: at most 10 a batch, full text in the digest, any `<` holds the item; otherwise comments stay per item | engine, app |

**Reaching other agents and people**

| # | Attack | Block | Where |
|---|---|---|---|
| T13 | Filed text spreading to every delegate | A filed note is a `delegate_source` note: hidden by `visible_to` from every delegate in every serving path (mirror, MCP get, search, related, links), until promoted; promote is per note and never bulk | classifier, mirror, MCP |
| T14 | Naming a hidden note to another agent through a promoted filed note's `subject`, including a subject that turns hidden after promote | Delegates are never served `subject:` in any path; delegate and elsewhere readers never touch the subject index; promote's audience needs both visible at promote | engine, mirror, MCP |
| T15 | Reaching people: an edit in a shared, federated, `shared_files_add` or (for a trusted delegate) `local_only` note (H4) | Off-limits by effective sharing, not the folder ceiling (§3.2 5); filed notes are federation `none` (#738); corpus cases for the Agnes indexer | engine, classifier; **P0** for edits |
| T16 | An older engine or the Agnes indexer mishandling a filed note | The file is an ordinary agent note in `from-agents/`, which every released classifier already hides and never federates; with the entry kind `filed_observation`, an older engine's promote refuses it, and its `inbox revert` stops on a `KeyError` before writing anything | classifier, signed state |
| T17 | Widening privacy through frontmatter | Frontmatter is never agent-edited; the label must be equal after (today); Scout's `agent_edits` and `subject` writes are checked to leave `note_facts` unchanged | engine |
| T18 | Probing hidden lines or notes: different refusals for "not in your view" and "not exactly once in the note" (H6) | One code and one message for every case, at propose; the owner sees the real reason at accept, the agent never does | MCP, agent side; **P0** |
| T19 | Learning outcomes: reading accept subjects through `changes` (H7) | For a delegate reader, an `agent_accepted` commit shows a generic subject, never the proposal or outcome | changes verb; **P0** |

**Plumbing and races**

| # | Attack | Block | Where |
|---|---|---|---|
| T20 | Reaching plumbing (brain files, config, `.scout-state`, hooks, `.claude/`, `from-agents/`) through path tricks: case, NFC, dot parts, links | The note-folder allowlist; NFC and case-folded comparison; `protected_roots`; no-follow, plain-file and hard-link checks | engine |
| T21 | Swapping the target between preview and accept: a symlink, or someone else's edit | `--previewed <result_sha256>`; no-follow reads; writes through mkstemp and replace; `dirty` and HEAD-moved checks | engine |
| T22 | A stale or conflicting edit, or a false `base` claiming the agent saw the current note | `base` describes and never authorizes; it is matched per serving path; anything unmatched is `unknown_base`; `changed` and `unknown_base` are per item only; `conflict` is refused; never a merge | engine |
| T23 | A crash between an accept's commit and its state save, then a second accept of the same item | Reconciliation before any decision, from a signed intent (§7.3) | engine |
| T24 | Replaying a `state.json` signature as `batches.json`, or editing `batches.json` to steer an undo | Its own sign kind; undo's authority is the signed `applied[…].batch` entries | engine |
| T25 | Abusing undo to write old text over the owner's newer work | Undo writes only bytes the signed state hashed: an agent note or an edited note must be byte-identical to what was accepted, or it is skipped | engine |
| T26 | A hijacked run accepting, filing, refiling or undoing | `headless_gate`; the run gate and prefilter refuse `inbox review *` and `delegate inbox`. (The session lock is no block here: a run holds it. See the residuals.) | engine, run gate |
| T27 | Racing a run: accepting while a run writes the same note | The session lock (today); `dirty`; the commit helper's HEAD-moved check | engine |

**Bulk review**

| # | Attack | Block | Where |
|---|---|---|---|
| T28 | Smuggling one bad item into a batch of benign ones | Holds keep anomalies out; the digest lists every item's first line and subject; edits and promotes are never bulk; one commit per item; batch undo; the next day's wrap line | engine, app, runs |
| T29 | A different set than previewed: a pull lands, or an item is decided, between preview and accept | The digest hash covers ULID, HMAC, landing and subject; `batch_changed` refuses before anything is written | engine |
| T30 | Flooding until bulk accept becomes a reflex, or review impossible | Today's caps (50 a pull, 200 a day); the `burst` hold; a batch cap of 50; optional expiry, which only rejects; health counts | engine, health |
| T31 | Wedging a batch with an item that breaks the accept | The per-item catch-all; a failed item stays waiting; only a structural failure stops the batch | engine |
| T32 | Look-alikes in `about` or `reason`, to mislead the owner about which note or why | Note paths are ASCII by grammar; look-alikes hold the item; the subject is shown as the vault path, not the agent's words | engine, app |
| T33 | A credential pasted into an observation | `secret_like` holds it in the digest and is refused at accept | engine |
| T34 | Agent text rendered as markup in the app | `Text(verbatim:)` for the text and the diff; tinting by a line's first character only | app |
| T35 | A confused agent repeating a fact, or proposing text already in the note | The `duplicate` hold; an edit whose result equals HEAD is `no_op` | engine |

**Added in revision 3**

| # | Attack | Block | Where |
|---|---|---|---|
| T36 | Hiding text from the owner with a link-reference definition (`[x]: https://… "text"`), invisible when rendered but read raw by runs (H9) | Banned in every text field; a token in the composed-result check | engine; **P0** |
| T37 | Hiding an entity from other agents, and blocking the owner's sends about it, by naming it in `about`, which becomes a private term (H10) | A neutral title for new agent notes, `about` in a key the extractor ignores, and no `name`/`aliases`/`title` terms from any `delegate_source` note | engine, outbound terms; **P0** |
| T38 | A run's commit passing as an accept commit (an `inbox:` subject or a `Scout-Proposal` trailer), to dodge verdicts and auto-rollback (H11) | The run-commit ledger always wins in `lane_of`; only an unledgered commit reaches `agent_accepted` | changes map; **P0** |
| T39 | A run forging reconciliation: a commit carrying a waiting proposal's ULID, so the proposal is recorded accepted and suppressed | Reconciliation needs a signed intent from before the commit, a commit outside the run ledger, and the expected bytes; any other trailer commit is reported as a stray | engine, health |
| T40 | Dressing a claim as checked: verification markers, KB-style citations, or new URLs (above all a new source in `sources/`) | The `claim_marks` hold keeps such items out of a batch; `show` lists them, and every added URL, as warnings above the diff | engine, app |

**Residuals, accepted.**

- **The bulk-accept residual** (§4): a batch vouches for text the owner may not have read closely, and
  runs treat its claims as facts, labelled.
- **Paraphrase** of agent text by a run (the same class as #733 and #738).
- **`git log -p`** prints agent text unlabelled.
- **On Linux,** the hooks are the only layer for run writes. On macOS the sandbox already denies
  writes under `from-agents/`, and with filing there it now covers filed text too.
- **The session lock doesn't stop a hijacked run** from reaching review: the run holds the lock. What
  stops it is the owner-only gate and the run gate's refusal, so a gap in the gate's shell modelling
  is the residual (T26).
- **Claims in agent notes are never fact-checked.** Deep work's fact-check skips `from-agents/`.
  They stay labelled, but nothing tests them against sources unless the maintainer chooses it (D12).

## 12. Contract changes

- **`inbox-review.json`** (canonical `plugin/engine/tests/fixtures/contract/inbox-review.json`, the
  app's byte copy, and the `contract.yml` step 11 compare).
  - **Unchanged:** the existing `review` document (`inbox review --json`), as asked.
  - **New documents:** `digest` (items with `landing`, `bulk`, `holds`, `subject`), `show`,
    `batch_preview`, `batch_accept`, `batch_reject`, `batches`, `undo_preview` and `undo`.
  - **The builder vault gains:** a filed observation, a `note_edit` in each state, an item for each
    hold, a batch, an interrupted batch, and an undo that skips a changed item.
  - Regenerated with `SCOUT_REGEN_CONTRACT=1`. The app copy and the pins in `InboxReviewTests` change
    in the same commit.
- **`delegate-status.json`.** The per-delegate `inbox` gains `bulk_ready`, `held` and `expired` counts.
  These are additive, so `schema_version` stays 1. The fixture, its app copy and the
  `DelegateStatusTests` pins change in one commit.
- **The proposal schema:** version 2 (§9.3); the MCP tools' input schemas gain `subject`.
- **The privacy corpus:** one case for a filed agent note (`source: delegate:`, `subject:` set, in
  `from-agents/`, label as #739's case 2) and one for an `agent_edits` note (label unchanged).
  - The process: regenerate, set `EXPECTED_SHA256`, and tell the Agnes indexer owners.
  - Neither changes a published label, so `CLASSIFIER_VERSION` moves only if the builder adds
    `subject` to `NoteFacts`.
- **Phase 0 changes no contract.**

## 13. Migration

- **Waiting proposals.** Their bytes are unchanged. Landing, bulk and holds are computed at list time.
- **Accepted private notes.** They stay where they are. `refile <ULID> --under <path>` turns an
  accepted, unpromoted, unchanged one into a filed note. In one commit and one state save, it:
  - adds `subject:`;
  - re-runs **every current rule**: the text bans, the composed checks, the subject rules (§9.6), and
    the credential check;
  - updates the accepted hash;
  - changes the entry's kind to `filed_observation`.

  A note promoted, edited by hand, or failing a rule is refused. `undo` of a refile removes the
  `subject` line again while the note is as refile left it.
- **Accepted note edits.** Nothing is backfilled by default. `kb provenance` reads trailers going
  forward and the signed state for older edits. An optional `inbox review provenance --backfill
  --preview` adds `agent_edits` to notes edited before P4. The maintainer's vault has none.
- **The signed state:** `batches.json` is new; entries only gain keys, which older engines carry
  through; filed entries use the new kind.
- **The minimum engine.** The agent side writes version-2 proposals only to a laptop that reads them
  (§9.3).

## 14. Phases

Each phase is one PR, and starts only on the maintainer's go. Engine work runs only the affected tests
locally; CI is the gate.

| Phase | Ships | Done when |
|---|---|---|
| **P0 Shipped holes** (engine; §3) | no-touch spans, untouchable regions and the positional token check, the new bans (link-reference definitions included), the folder allowlist, shared-note refusals, one propose refusal, trailers, the `agent_accepted` lane behind the run ledger, delegate `changes` without subjects, an audience on accept, `about` out of the private terms | §3.2's done-when |
| **P1 Batches** (engine + contract) | landings, holds, `apply now`, the digest, `accept`/`reject --all`, `show`, `batches`, `undo`, `batches.json`, crash reconciliation, health wording, `delegate_changes` review entries, expiry in the owner store; the contract additions with app byte copies and decoder pins | a 50-item batch accepts in one confirmation, one commit each; a changed set refuses; a crash between commit and save reconciles; batch undo skips a changed item |
| **P2 The app digest** (app) | the digest sheet, selection, filters, bulk confirmation, Recently accepted with undo, the `note_edit` diff view and accept | the app clears a backlog without a terminal; the source scans pass |
| **P3 Filing** (engine + app + contract) | proposal v2 `subject`/`base`, the MCP `subject`, `--file-under` and suggestions, the `filed_observation` kind, the subject index, the `kb read` footer, `subject:` dropped from every delegate path, promote's subject-aware audience, `refile` | a filed note is invisible to every delegate (mirror, MCP `get`, search, related, links), stays out of sharing, shows on its subject's `kb read`, and undoes cleanly; no delegate or elsewhere reader ever sees `subject:` or a footer |
| **P4 Adopted provenance** (engine) | `agent_edits`, `kb provenance`, the `[agent-edited]` mark and its lint, the phase rule with its eval seed, the optional backfill | an accepted edit is traceable from the note, from git and from `kb read` |
| **P5 Later, only if wanted** | the agent feedback channel (D7), new-note proposals (D8), `meetings/` subjects, shared subjects with an explicit people audience | — |

P0 closes holes in shipped code and is worth doing whatever is decided below. P1 and P2 deliver the
backlog fix; P3 and P4 the wider reach.

## 15. Decisions for the maintainer

1. **D1: the approach.** A2 (batches) plus B2 (linked agent notes, and `note_edit` kept per item),
   accepting §4's residual? *Recommended.*
2. **D2: filing in bulk.** May a batch file observations under subjects, or only make private notes?
   *Recommended:* yes, when the agent or the owner named the subject. Suggested subjects go in a batch
   only by an explicit switch, they come only from notes that delegate can see, and the digest lists
   each one.
3. **D3: comments in bulk.** This reverses #725's reason for holding comments: sending runs read the
   daily file, and a batch vouches for text read quickly. If allowed: at most 10 a batch, the full
   text in the digest, and any `<` holds the item. *Recommended:* allow it with those limits, or keep
   comments per item if the reversal isn't wanted; it is the owner's call.
4. **D4: expiry.** Off, or reject after N days per delegate, from the owner store? *Recommended:* 30
   days, reject only. Never accept.
5. **D5: adopted edits.** A note-level `agent_edits` key and trailers only, or inline marks around the
   adopted text too? *Recommended:* note-level only. Inline marks fragment prose and bring back
   revision 1's body-block problems.
6. **D6: warm-up.** Should a delegate's first 10 per-item decisions gate its bulk eligibility?
   *Recommended:* yes.
7. **D7: telling the agent.** Should the agent learn outcomes (ids and codes) through its mirror?
   *Recommended:* later (P5). Phase 0 also stops the leak through `changes`.
8. **D8: new notes.** *Recommended:* later, and only as a private draft the owner turns into a note.
9. **D9: shared targets.** Keep shared, federated, `shared_files_add` and `local_only` notes
   off-limits for every agent change, edits included (this closes H4 in shipped code)?
   *Recommended:* yes.
10. **D10: the note-folder allowlist.** `projects/`, `people/`, `topics/`, `ontology/entities/` and
    `sources/`: add or remove any? Vaults with other folders get none until listed. An owner-store
    setting could widen it later.
11. **D11: is linking enough?** B2a attaches agent text to its subject without writing the subject
    note. Text inside the note itself comes only from adopted edits. Is that the "wider reach" wanted?
    *Recommended:* yes. Body blocks (B3) would need four more safety mechanisms.
12. **D12: fact-checking agent notes.** Deep work's fact-check skips `from-agents/` today, so a filed
    claim is never tested against sources. Should fact-check read agent notes *as claims*: check
    them and report, never rewrite them? *Recommended:* yes, in P3. Until then this is a named
    residual (§11).

## 16. Left to the builder

- **The tokenizer:** reuse an existing parser (kb-lint's, the action-items parser) or write a small
  one, as long as §3.2 holds and the review's repro probes are in the test corpus.
- **Trailers:** how `git-safe-commit.sh` carries them, and the `lane_of` test.
- **The subject index:** where it lives (a derived cache beside the privacy index), and how it
  invalidates.
- **Fixtures:** splitting the builder vaults for the two contract fixtures so the diffs stay readable.

## 17. Calls made in this spec (check while reading)

- **Bulk accept** covers private and filed agent notes, limited ops, and (if D3) comments; never edits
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
  sharing, not the folder ceiling (§3.2 5).
- **Batches** live in their own signed file with its own sign kind; `applied[…].batch` is the
  authority (§7.4).
- **`base`** describes and never authorizes (§9.5).
- **`kb provenance`** reads git and the subject index only (§9.7).
- **Regions:** the frontmatter, owner directives, HTML and `%%` comments, fenced blocks and
  `scout: user:` lines are regions no edit may touch (§3.2 2).
- **New agent notes** get the neutral title `Observation <ULID>`, with `about` in its own key (§3.2 9).
- **`subject:`** is dropped from every delegate path, rather than checked on each read (§9.2).
- **Reconciliation** needs a signed intent, which `batches.json` holds for every accept (§7.3).
- **The `claim_marks` hold** covers verification markers, KB-style citations and URLs (§6).
