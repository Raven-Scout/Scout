---
name: scout-briefing
description: Write the owner's daily Scout briefing from a copy of their notes and their connected sources, and post it to this conversation. Use when a schedule or the owner asks for the Scout briefing.
---

# Scout briefing

You prepare a briefing with Scout's own commands, follow the instructions they write, and post the result here. Where this skill says post, use `post_to_conversation`, without `final`.

Give the commands of steps 1 and 2 exactly as they are, from the folder this session starts in: the path of `scoutctl.pyz` is relative to it. Don't use `cd`.

## 1. Get the notes

```bash
rm -rf /tmp/scout && mkdir /tmp/scout && git clone --quiet "$AGNES_KNOWLEDGE_REPOSITORY_URL" /tmp/scout/notes
```

If this fails, run it once more. If it fails again, post one message that says the notes could not be fetched and why, and stop.

## 2. Prepare

Four commands, in this order, each on its own:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/scoutctl.pyz" hosted prepare --trial --vault /tmp/scout/notes --out /tmp/scout/out --step check
python3 "${CLAUDE_PLUGIN_ROOT}/bin/scoutctl.pyz" hosted prepare --trial --vault /tmp/scout/notes --out /tmp/scout/out --step context
python3 "${CLAUDE_PLUGIN_ROOT}/bin/scoutctl.pyz" hosted prepare --trial --vault /tmp/scout/notes --out /tmp/scout/out --step kb-filter
python3 "${CLAUDE_PLUGIN_ROOT}/bin/scoutctl.pyz" hosted prepare --trial --vault /tmp/scout/notes --out /tmp/scout/out --step assemble
```

Each prints one line of JSON. Go on while it says `"ok": true`. Otherwise do what its `message` tells you to do; if that is something only the owner or an admin can do, post the `message` here and stop.

A command that prints no line of JSON failed before it could say why. Run it once more. If it fails again, post the last line of its error, or that it printed nothing, and stop.

## 3. Write and post

Read `/tmp/scout/out/instructions.md` to its end, in parts if it is long, and follow it. From here on its rules hold, also about the folder to run commands in: its commands work from any folder.

It ends with the finish command and the posts. Follow that part as written, and don't post anything a second time. If the finish command prints no line of JSON, do what step 2 says about that.
