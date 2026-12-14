---
status: accepted
supersedes: 0011 (in part)
---

# The layout v2 move keeps its compatibility links while anything calls an old path, and never loosens a label

ADR 0011 said the compatibility symlinks at the old entry points stay for one upgrade cycle, and the spec said every literal old path is rewritten everywhere. Jordan ran the move on a clone of his vault on 2026-12-11 and found both promises too broad. A custom LaunchAgent or a `CLAUDE.md` outside the vault that calls `<vault>/scripts/scoutctl` broke when the links went, because removal only checked Scout's own jobs. And note prose about other repositories ("run `scripts/build.sh` in the api repo") had its paths rewritten into Scout's `scout/` folder.

So the links now stay until no plist in `~/Library/LaunchAgents`, crontab line, engine pointer or git hook names an old entry point of the vault; what Scout can't read (a `CLAUDE.md` elsewhere, a shell alias) is listed in the move report and by doctor, and stops working when the links go. A vault with a stray job keeps its links indefinitely: that is the cost, and doctor shows it. In note text a bare vault-relative path is rewritten only when it starts with `knowledge-base/` or names something this vault moves; scripts, configs and brain skills are rewritten as before. The label parity check covers every knowledge-base note and compares `local_only`, the folder ceiling and the federation scope as well as visibility, and any loosening defers the move.

Rejected: removing the links only on an explicit command (a vault nobody looks at would keep them forever with no reason shown), and editing the user's own LaunchAgents or `CLAUDE.md` (the move never writes outside the vault). Decided with David on 2026-12-14; details in §4.5, §4.10 and §11.1 of [the layout v2 spec](../superpowers/specs/2026-11-26-vault-layout-v2-design.md).

## Consequences

- `scoutctl bootstrap doctor` warns while the links stand and names what still uses them.
- The rest of ADR 0011 stands.
