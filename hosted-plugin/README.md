# Scout (hosted) plugin

> **Draft, not released.** The plugin's name (`scout-hosted`) and the server address in `.mcp.json`
> (`https://scout-hosted.example.com/mcp`) and its privacy policy address are placeholders. The real name, domain and publisher are
> still to be decided, and the hosted server this plugin points at is not running yet.

This plugin lets Claude answer questions from your Scout knowledge base: the projects, people, topics,
meetings and decisions that Scout keeps in your vault. It works in Claude Code, in Claude chat and in
Cowork, because it holds only instructions and the address of Scout's hosted server. It runs no programs,
scripts or hooks on your computer and installs nothing.

## What it contains

| Part | What it does |
|---|---|
| `skills/scout-ask` | Answers "where are we on X", "who is Y" and "what's on my plate" from the right note, with its date |
| `skills/scout-catch-up` | Sums up what changed in your knowledge base since a time you name |
| `skills/scout-propose` | Files a proposed correction or task change for you to review; it never changes the knowledge base itself |
| `commands/scout-status.md` | `/scout-status`: what this connection can see, and the newest changes |
| `.mcp.json` | The address of Scout's hosted MCP server, the only place this plugin connects to |

## What it connects to and sends

- **One server:** Scout's hosted MCP server at the address in `.mcp.json`. Claude asks you to sign in to
  it the first time you use it. Nothing else is contacted by this plugin.
- **What goes to the server:** the tool calls Claude makes, such as a search's words, a note's name, a
  time window for changes, and the text of any change you ask Claude to propose. The server keeps a log of
  each call with your account, so you can see what was read.
- **What comes back:** notes from your own vault only, filtered by your privacy rules. Notes you marked
  private are returned only to your own account and are labeled `private`.
- **Your notes don't change** until you accept a proposal in Scout. Small changes to today's list (done, snoozed,
  an estimate, a time block) are made by Scout without asking, up to a daily limit, and you can undo them.

## Where your vault comes from

The hosted server holds a copy of your vault. If you run Scout's engine on your own computer (the full
`scout` plugin in this repository's `plugin/` folder), it keeps writing the vault there and uploads a
filtered copy to your hosted account. The scheduled runs, your connected tools and your Claude sign-in
stay on your computer.

## License

MIT, as the rest of this repository.

## Privacy

The hosted service's privacy policy will be at the `privacyPolicyUrl` in `.claude-plugin/plugin.json`
once the service runs. Until then, see the [current privacy policy](https://raven-scout.github.io/Scout/privacy.html),
which covers the local plugin.
