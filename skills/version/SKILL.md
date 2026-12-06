---
name: version
description: Show which Trio is installed and whether it fits this project - the plugin version, the .agents/ schema the project uses and the plugin version it needs, whether a migration is due or the plugin is too old, and what changed in this release. Read-only. Use when the user asks which Trio version they have, whether to update Trio, what's new in Trio, or after a plugin update to check the project still fits. For the open prompt, queue or workers, use /trio:status.
---

# /trio:version

A read-only check of the installed Trio plugin against the project in the current folder. It changes no files, starts
no workers and does not migrate or update anything.

## Usage

```text
/trio:version
```

## Input

No arguments; anything in `$ARGUMENTS` is ignored.

## Steps

1. Run the version script (use `python3` if `python` is not found or is Python 2):

   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/version.py"
   ```

2. If it exits non-zero, show the output exactly as printed and stop.
3. Read the `Compatibility:` token and reply in the format below. Take every version number from the output; never
   guess one or fill one in from memory, because the point of this command is to say what is really installed.
4. Do not act on what you find. Migrations go through `/trio:start`, which shows the plan and asks first; plugin
   updates are the human's to run.

| Token | Meaning | What to tell the human |
|---|---|---|
| `OK` | The plugin can run this project as it is | Nothing to do |
| `MIGRATION_NEEDED` | `.agents/` uses an older schema than this plugin | `/trio:start` will show the migration plan and ask before applying it |
| `PLUGIN_TOO_OLD` | The project was set up by, or needs, a newer plugin | Update Trio with `/plugin`, then run `/trio:version` again |
| `NOT_A_PROJECT` | No `.agents/` above this folder | Show the plugin version only; `/trio:init` sets the project up |
| `CONFIG_ERROR` | `.agents/trio.yaml` could not be read | Quote the error line; `/trio:init --repair` or fixing the file by hand |

## Output format

Use the Trio message format (`${CLAUDE_PLUGIN_ROOT}/skills/messages/SKILL.md`). The compatibility verdict comes first,
then the facts, then the changelog.

```text
🟢 **Done**: Trio <plugin version> fits this project (schema <n>)
   or
🔴 **Action needed**: Migration due: <from> → <to>, <description>. `/trio:start` shows the plan and asks first
   or
⛔ **Blocked**: Trio <plugin version> is older than this project needs (<required>). Update it with `/plugin`
   or
⚪ **Info**: Trio <plugin version> is installed. This folder is not a Trio project yet (`/trio:init`)

⚪ **Info**: Plugin <version>, supports `.agents/` schema <n>. Project schema <n>, needs plugin ≥ <min or any>

⚪ **Info**: What's new in <changelog heading>:
1. <first change, one line>
2. ...
```

Shorten each changelog bullet to one line in the human's language; keep at most five. The `Changelog` line gives the
total number of changes; say how many are not shown and that they are in `CHANGELOG.md`. If the output says no entry matched the installed version, say which entry is shown instead.

## Troubleshooting

- **The version looks old after `/plugin update`:** Claude Code loads plugins when a session starts; restart the session
  and run `/trio:version` again.
- **`plugin_min_version` is higher than the plugin:** someone set the project up with a newer Trio. Update the plugin
  rather than lowering the value in `trio.yaml`.

## Related

- [/trio:status](../status/SKILL.md) (skills/status) shows what Trio is doing: open prompt, queue, workers, release.
- [/trio:start](../start/SKILL.md) (skills/start) runs the migration check in preflight and applies migrations after asking.
- [/trio:init](../init/SKILL.md) (skills/init) sets up a folder that is not a Trio project yet.
