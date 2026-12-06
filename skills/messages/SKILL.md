---
name: messages
description: How Trio writes every message to the human (status reports, release and merge questions, setup steps, warnings) - labelled blocks with colour markers so results, actions and warnings are easy to tell apart. Auto-loads when /trio:start, /trio:status, /trio:version, /trio:init or /trio:delete runs, and applies to every Architect message to the human; not a user command.
user-invocable: false
---

# Trio message format

The human reads Trio's messages in the Claude Code terminal and in chat apps such as Telegram. Both show bold, inline
code and code blocks, but not tables or `#` headings, and the human often skims. So every message is a short stack of
**labelled blocks**: one block per thing the human needs to know or do, each opened by a coloured marker and a label.

## Markers

The marker is only a label. Never colour or style the text itself, and never use these markers for anything else.

| Marker | Label | Use for |
| :-- | :-- | :-- |
| 🟢 | **Done** | A result: what finished, merged, passed. Usually the first block. |
| 🔴 | **Action needed** | Something only the human can do: answer a question, say yes, run a command, do steps by hand. |
| 🟡 | **Important** | Something the human must know or it will hurt later: risks, backups, irreversible effects, breaking changes. |
| ⚪ | **Info** | Context that needs nothing from the human: what stayed the same, where things are, what happens next. |
| ⛔ | **Blocked** | Trio cannot go on until something is fixed (failed tests, merge conflict, missing tool). Say why, then add a 🔴 block with the fix. |

Write the labels in the human's language (Ukrainian: **Готово**, **Потрібна дія**, **Важливо**, **Інфо**,
**Заблоковано**). The markers stay the same in every language.

## Block shape

```
<marker> **<Label>**: <one-line headline>
<body: at most about 5 short lines>
```

- The headline alone must make sense: someone reading only the headlines knows what happened and what is asked.
- One block holds one thing. Two separate asks are two 🔴 blocks; number them when the order matters
  (`🔴 **Action needed (1/2)**`, `🔴 **Action needed (2/2, after the deploy)**`).
- Put a blank line between blocks and no blank lines inside a block.
- A question to answer is the headline of its 🔴 block, ends with `?`, and the body says exactly what to reply
  (for example "Reply **yes** and I'll merge.").
- Commands go in a code block, one per line, in the human's shell (PowerShell on Windows). In the Claude Code terminal,
  prefix a command the human should run in this session with `!`.
- Steps go in a numbered list inside their block. Names of buttons and screens are bold; paths, branches, files and
  commands are inline code.
- Use emoji the product itself shows (for example the bot's own button icons) only inside the body, never as a block
  marker.

## Order

1. 🟢 Done / ⛔ Blocked: the outcome, one line if possible.
2. 🔴 Action needed: everything the human has to do, in the order they will do it.
3. 🟡 Important.
4. ⚪ Info.

Leave out any block that has nothing in it. A message with an action is never only ⚪ blocks.

## When not to use blocks

A short direct answer to a question (one or two sentences, nothing for the human to do) is written as plain sentences.
As soon as a message holds two different kinds of content, such as a result and a question, use blocks.

## Example

Before (one block of text; three different things look alike):

```
Adding email accounts from Telegram (Prompt 0004) is finished and merged into dev, and the tests pass.

Merge dev into main and deploy? Say yes and I'll merge, then you push:
! git push origin main dev

After the deploy, send /start and tap 📧 Accounts → ➕ Add account:
1. Send the Gmail address.
2. Send its app password. The bot deletes your message, tests the login, and confirms with ✅.
3. It continues straight into creating that account's monitor: choose the folder (or Skip for Inbox), the interval, then ✅ Create.

Repeat for each extra account. Your existing main account from .env stays as it is.

The first time you add an account, the bot creates /opt/telebot/data/secret.key on the server. Back it up together with the database; without it, saved passwords can't be decrypted.
```

After:

```
🟢 **Done**: Prompt 0004 "Add email accounts from Telegram" is merged into `dev`. Tests pass.

🔴 **Action needed (1/2)**: Merge `dev` into `main` and deploy?
Reply **yes** and I'll merge. Then push:
! git push origin main dev

🔴 **Action needed (2/2, after the deploy)**: Add the extra email accounts in the bot
Send /start, then tap 📧 **Accounts** → ➕ **Add account**:
1. Send the Gmail address.
2. Send its app password. The bot deletes your message, checks the login and confirms with ✅.
3. Set up the monitor: choose the folder (or **Skip** for Inbox), the interval, then ✅ **Create**.
Repeat for each extra account.

🟡 **Important**: Back up the encryption key
Adding the first account creates `/opt/telebot/data/secret.key` on the server. Back it up together with the database:
without it, saved passwords can't be decrypted.

⚪ **Info**: Your `main` account from `.env` stays as it is.
```

(In a real message the push command sits in its own code block inside the 🔴 block.)

## Related

- The [protocol](../protocol/SKILL.md) skill (skills/protocol) holds the rules behind what these messages report.
- [/trio:start](../start/SKILL.md), [/trio:status](../status/SKILL.md), [/trio:version](../version/SKILL.md),
  [/trio:init](../init/SKILL.md) and [/trio:delete](../delete/SKILL.md) each give an output template in this format.
