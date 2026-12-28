- **An agent can send Scout a whole document in one proposal** (`propose_document` on the MCP server,
  `scoutctl inbox propose document`). A document an agent keeps elsewhere used to reach the vault in pieces of
  4,000 characters, each one to accept. Now it is one proposal of up to 100,000 characters, with its links,
  tables, checklists and code blocks, and one thing to accept, in `scoutctl inbox review` or in the app.
  - Each document is one private note, `knowledge-base/from-agents/<agent>/document-<hash of its id>.md`, that says which
    revision it holds. A higher revision of the same document replaces it once you accept it; git keeps the
    earlier text, and `scoutctl inbox revert <ULID>` puts it back.
  - Nothing is accepted by itself, and a note you edited by hand is never replaced.
  - Update Scout on the computer that pulls the inbox before an agent sends a document: an older Scout refuses one.
