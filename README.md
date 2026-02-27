# Claude Code Telegram Bridge

Remote approval and question-answering for [Claude Code](https://docs.anthropic.com/en/docs/claude-code) via Telegram. Approve tool permissions and answer Claude's questions from your phone -- no need to be at the terminal.

## How It Works

Claude Code supports [hooks](https://docs.anthropic.com/en/docs/claude-code/hooks) -- shell commands that run in response to lifecycle events. This project uses a single **PermissionRequest** hook to intercept two types of events:

1. **Permission requests** -- when Claude wants to run a risky command (network calls, destructive operations, git push/commit), the hook sends the request to Telegram with Yes / No buttons. Claude blocks until you respond.

2. **Questions (AskUserQuestion)** -- when Claude asks a multiple-choice or free-text question, the hook sends it to Telegram with option buttons. You tap a button or reply with text, and the answer flows back to Claude.

A background **polling daemon** watches for your Telegram responses (button taps and text replies) and writes response files that the hook picks up.

## Architecture

```
Claude Code                    Telegram
    |                              |
    |-- PermissionRequest -------->|  "Permission Request"
    |   (hook blocks)              |   [Yes] [Yes, don't ask again] [No]
    |                              |
    |<-- response file ------------|  User taps button
    |   (allow / deny)             |
    |                              |
    |-- AskUserQuestion ---------->|  "Question from Claude"
    |   (hook blocks)              |   [Option A] [Option B] [Option C]
    |                              |
    |<-- response file ------------|  User taps button or replies with text
    |   (answer embedded)          |
```

Both flows use the same PermissionRequest hook entry point. The hook detects the tool name and routes accordingly:

- **Regular tools** -> permission flow (allow/deny buttons, response file in `telegram-responses/{msg_id}`)
- **AskUserQuestion** -> elicitation flow (option buttons, response file in `telegram-responses/eq-{msg_id}`)

The daemon long-polls Telegram and writes the appropriate response file. The hook is blocking in both cases -- Claude waits until you respond.

## Files

| File | Purpose |
|------|---------|
| `permission-telegram.py` | PermissionRequest hook -- sends permissions and questions to Telegram, blocks until response |
| `telegram-daemon.py` | Background polling daemon -- receives Telegram callbacks/replies, writes response files |
| `telegram-elicitation.py` | Standalone PreToolUse hook (unused -- kept as reference; elicitation is handled by the PermissionRequest hook) |
| `settings.json` | Claude Code hook configuration |

## Setup

### 1. Create a Telegram Bot

1. Message [@BotFather](https://t.me/BotFather) on Telegram
2. Send `/newbot` and follow the prompts
3. Copy the **bot token**
4. Send a message to your bot, then get your **chat ID**:
   ```
   curl -s https://api.telegram.org/bot<TOKEN>/getUpdates | python3 -m json.tool
   ```
   Look for `"chat": {"id": 123456789}` in the response.

### 2. Configure Secrets

Create `~/.claude/telegram-secrets.json` (never committed):

```json
{
  "BOT_TOKEN": "123456:ABC-DEF...",
  "CHAT_ID": "123456789"
}
```

### 3. Install Hook Files

Copy the files to `~/.claude/`:

```bash
cp permission-telegram.py telegram-daemon.py settings.json ~/.claude/
```

Or if you cloned directly into `~/.claude/`, the files are already in place.

> **Note:** If you already have a `~/.claude/settings.json`, merge the `hooks` block manually instead of overwriting.

### 4. Create State Directories

```bash
mkdir -p ~/.claude/telegram-responses ~/.claude/telegram-state
```

### 5. Run the Daemon

The daemon must be running for Telegram responses to reach Claude.

**Option A -- Direct:**
```bash
python3 ~/.claude/telegram-daemon.py
```

**Option B -- systemd user service (recommended):**

Create `~/.config/systemd/user/telegram-claude.service`:

```ini
[Unit]
Description=Telegram polling daemon for Claude Code hooks

[Service]
ExecStart=/usr/bin/python3 %h/.claude/telegram-daemon.py
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
```

Then:
```bash
systemctl --user daemon-reload
systemctl --user enable --now telegram-claude.service
```

### 6. Verify

Run any Claude Code command that triggers a permission request (e.g. `rm` or `git push`). You should receive a Telegram message within a second.

## Features

### Permission Requests

When Claude calls a tool that requires approval, you see a Telegram message with three buttons:

- **Yes** -- allows this one invocation
- **Yes, don't ask again** -- adds to the session-scoped allowlist (auto-allows identical commands for the rest of the session, up to 4 hours)
- **No** -- denies the tool call

### Questions (AskUserQuestion)

When Claude asks a question with options, the question and all options appear in Telegram. Tap a button to select a predefined option, or reply to the message with free text for a custom answer.

### Smart Filtering

Not every tool call goes to Telegram. Safe commands (`ls`, `echo`, `python`, `git status`, etc.) are auto-allowed. Only risky operations trigger a Telegram notification:

- **Network**: curl, wget, ssh, scp, rsync, nc, nmap, etc.
- **Destructive**: rm, rmdir, shred
- **Git**: git push, git commit

### Session-Scoped Allowlist

"Yes, don't ask again" entries are scoped to the current Claude Code session and expire after 4 hours. New session = fresh permissions. The allowlist is stored in `~/.claude/telegram-allowlist.json`.

### Message Splitting

Messages longer than Telegram's 4096-character limit are automatically split across multiple messages, with buttons attached to the final message.

## Runtime Directories

Created automatically -- transient IPC state, not committed to git:

| Path | Purpose |
|------|---------|
| `~/.claude/telegram-responses/` | Response files written by daemon, read by hook |
| `~/.claude/telegram-state/` | Elicitation question state, keyed by Telegram message ID |
| `~/.claude/telegram-allowlist.json` | Session-scoped auto-approve entries |
| `~/.claude/telegram-secrets.json` | Bot token and chat ID (never committed) |

## How the Elicitation Flow Works

The `AskUserQuestion` flow uses a "deny with answer" pattern:

1. Claude calls `AskUserQuestion`
2. The PermissionRequest hook fires (hooks fire for all tools)
3. The hook detects the tool name, sends the question to Telegram, and blocks
4. The daemon receives your button tap or text reply and writes a response file
5. The hook reads the response and returns a **deny** decision with the answer embedded: `"User answered via Telegram: Option A"`
6. Claude reads the answer from the denial message and continues

This pattern is necessary because PermissionRequest hooks can only return allow/deny decisions. By embedding the answer in the deny message, the question is fully handled via Telegram without the IDE UI appearing.

## Pre-approved Tools

Claude Code's own `settings.local.json` can pre-approve tools before the hook fires -- those won't appear in Telegram at all. If you want everything routed through Telegram, make sure the tools you care about are not in the `allow` list.

## Dependencies

- Python 3.8+ (stdlib only -- no pip packages required)
- A Telegram bot token and chat ID
- Claude Code with hooks support

## License

MIT
