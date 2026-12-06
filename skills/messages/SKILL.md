---
name: messages
description: How Trio writes every message to the human (status reports, release and merge questions, setup steps, warnings) - a concise, professional style with plain section headings, and icons kept for the few items that need attention. Auto-loads when /trio:start, /trio:status, /trio:version, /trio:init or /trio:delete runs, and applies to every Architect message to the human; not a user command.
user-invocable: false
---

# Trio message style

The human reads Trio's messages in the Claude Code terminal and in chat apps such as Telegram, and often skims. Write
the way a senior engineer reports to a lead: precise, calm, short, and structured so the outcome and anything the human
must do stand out. Formatting does the structuring; decoration does not.

## Tone

- Lead with the outcome in one plain sentence: what finished, what failed, or what is being asked.
- Full sentences, neutral and factual. No exclamation marks, no filler ("Great news", "Let me know if..."), no
  restating the human's request.
- Name things exactly: prompt numbers, branches, files, commands. Say what was verified and how (tests, a run, a
  review); say plainly when something was not verified.
- Write in the human's language. Keep code, paths, branch names and commands as they are.

## Icons

Icons are highlights, not decoration. A message has none, or a few, and each one marks something the human must not
miss. Only these three are allowed, always followed by a bold label:

| Icon | Label | Use only for |
| :-- | :-- | :-- |
| 🔴 | **Action needed** | Something only the human can do: answer a question, say yes, run a command, do steps by hand. |
| 🟡 | **Important** | A risk the human must know about: backups, irreversible effects, breaking changes, security. |
| ⛔ | **Blocked** | Trio cannot continue until something is fixed (failed tests, merge conflict, missing tool). |

Ukrainian labels: **Потрібна дія**, **Важливо**, **Заблоковано**.

Never put an icon on a heading, a list item, a result line or an informational note, and never use other emoji
(🟢, ⚪, ✅, 📊, ⚙️, 🔗, 🔑, ➕ and the like). When describing a UI, refer to a button by its text label in bold
(**Settings**, **Add account**), without its icon.

## Structure

- **Short answer** (one to three sentences, nothing to do): plain sentences, no headings, no icons.
- **Longer message**: an opening sentence with the outcome, then sections with plain bold headings on their own line
  (**Changes**, **Next steps**, **Notes**). A section holds a short paragraph, a list with `-` bullets, or a numbered
  list when the order matters. No `#` headings and no tables: Telegram does not render them.
- Each thing the human must do is its own 🔴 item, placed after the result. Number them when the order matters
  (`🔴 **Action needed (1/2)**`). A question ends with `?` and says exactly what to reply ("Reply **yes** and I'll merge.").
- Commands go in a code block, one per line, in the human's shell (PowerShell on Windows). In the Claude Code terminal,
  prefix a command the human should run in this session with `!`.
- Paths, branches, files, settings and commands in inline code; UI labels in bold. Nothing else in bold except section
  headings and icon labels.
- Keep the message as short as the content allows. Put details the human does not need to act on in a final **Notes**
  section, or leave them out.

Order: outcome, then the body (what changed), then 🔴 actions in the order the human will do them, then 🟡 warnings,
then **Notes**.

## Progress while working

Between messages, Architect narrates the work in one plain sentence per step ("Opening the prompt and its branch.",
"Backend finished the login API; tests pass."), with no paths, script names or ids. The rules are in "Showing
progress" in `agents/architect.md`.

## Example

Before (decorative icons on almost every line, the warning lost among them):

```
2. ⚙️Settings becomes a hub instead of the monitor list
- 🧠 AI instructions (the current General screen)
- 🔗 Connections: 📧 Email · 🎓 Classroom · 📅 Calendar · 📝 Notion. Each line shows its status, for example "✅ 2 accounts" or "⚠ not connected".

3. A new Notion settings screen (under Connections)
- Status: connected or not, plus the integration's name and workspace
- 🔑 Connect / Replace token: you send the token, the bot deletes your message, checks it with Notion and saves it encrypted with the existing secret.key
```

After:

```
Prompt 0007 "Settings hub and Notion screen" is merged into `dev`. Tests pass.

**Changes**
1. Main keyboard: eight buttons become six, grouped by purpose: **Monitors**, **Digest**, **Calendar**, **Notion**,
   **Settings**, **Help**.
2. **Settings** becomes a hub: **AI instructions** (the former General screen) and **Connections** (Email, Classroom,
   Calendar, Notion), each with its status, such as "2 accounts" or "not connected".
3. New Notion screen under **Connections**: status, **Connect / Replace token** (the token is checked with Notion and
   stored encrypted with `secret.key`), **Default page**, **Disconnect**. Changes apply without a restart.
4. Every screen edits its message in place and has a **Back** button. Old keyboards keep working.

🔴 **Action needed**: Merge `dev` into `main` and deploy?
Reply **yes** and I'll merge. Then push:
! git push origin main dev

🟡 **Important**: Settings saved in the bot override `NOTION_TOKEN` and `NOTION_DEFAULT_PARENT` from `.env`. Until
something is saved, the `.env` values are used as before.
```

(In a real message the push command sits in its own code block.)

## Related

- The [protocol](../protocol/SKILL.md) skill (skills/protocol) holds the rules behind what these messages report.
- [/trio:start](../start/SKILL.md), [/trio:status](../status/SKILL.md), [/trio:version](../version/SKILL.md),
  [/trio:init](../init/SKILL.md) and [/trio:delete](../delete/SKILL.md) each give an output template in this style.
