#!/usr/bin/env python3
"""
Claude Code PermissionRequest hook — Telegram two-way integration.
Auto-allows safe Bash commands; sends risky commands to Telegram for approval.
"""
import sys, json, time, os, re
import urllib.request

_SECRETS_PATH = os.path.expanduser("~/.claude/telegram-secrets.json")
with open(_SECRETS_PATH) as _f:
    _secrets = json.load(_f)
BOT_TOKEN = _secrets["BOT_TOKEN"]
CHAT_ID   = _secrets["CHAT_ID"]
RESPONSE_DIR = os.path.expanduser("~/.claude/telegram-responses")
ALLOWLIST_FILE = os.path.expanduser("~/.claude/telegram-allowlist.json")
POLL_INTERVAL_S = 0.5
ALLOWLIST_TTL_S = 4 * 3600  # 4 hours — entries older than this are ignored

# ── Smart filtering ──────────────────────────────────────────────────
# Bash commands containing any of these binaries → send to Telegram.
# Everything else (ls, echo, python, git status, …) → auto-allow.
RISKY_BINARIES = {
    # Network
    "curl", "wget", "http", "httpie",
    "scp", "rsync", "ssh", "sftp", "ftp",
    "nc", "netcat", "ncat", "nmap", "telnet",
    # Destructive
    "rm", "rmdir", "shred",
}

# Multi-word patterns (checked separately)
RISKY_PATTERNS = [
    r"\bgit\s+push\b",
    r"\bgit\s+commit\b",
]


def _command_needs_telegram(command):
    """Return True if any risky binary/pattern appears in the command."""
    for binary in RISKY_BINARIES:
        if re.search(r"\b" + re.escape(binary) + r"\b", command):
            return True
    for pattern in RISKY_PATTERNS:
        if re.search(pattern, command):
            return True
    return False


def _make_allowlist_key(tool_name, tool_input):
    """Build a stable key for the allowlist from tool name + input."""
    if tool_name == "Bash":
        return f"Bash:{tool_input.get('command', '')}"
    elif tool_name in ("Edit", "Write", "Read"):
        return f"{tool_name}:{tool_input.get('file_path', '')}"
    elif tool_name == "WebFetch":
        return f"WebFetch:{tool_input.get('url', '')}"
    else:
        return f"{tool_name}:{json.dumps(tool_input, sort_keys=True)}"


def _load_allowlist_raw():
    """Load raw allowlist entries (list of dicts or legacy strings)."""
    try:
        with open(ALLOWLIST_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _is_entry_valid(entry, session_id):
    """Check if an allowlist entry is still valid (same session + not expired)."""
    if isinstance(entry, str):
        return False  # Legacy flat string — ignore after format migration
    if entry.get("session_id") != session_id:
        return False
    ts = entry.get("timestamp", 0)
    if time.time() - ts > ALLOWLIST_TTL_S:
        return False
    return True


def _check_allowlist(key, session_id):
    """Return True if key is in the allowlist for this session and not expired."""
    for entry in _load_allowlist_raw():
        if isinstance(entry, dict) and entry.get("key") == key:
            if _is_entry_valid(entry, session_id):
                return True
    return False


def _save_to_allowlist(key, session_id):
    """Add a session-scoped, timestamped entry to the allowlist."""
    entries = _load_allowlist_raw()
    # Prune expired / other-session entries while we're here
    now = time.time()
    entries = [
        e for e in entries
        if isinstance(e, dict)
        and e.get("session_id") == session_id
        and now - e.get("timestamp", 0) <= ALLOWLIST_TTL_S
    ]
    # Add new entry if not already present
    if not any(e.get("key") == key for e in entries):
        entries.append({
            "key": key,
            "session_id": session_id,
            "timestamp": now,
        })
    with open(ALLOWLIST_FILE, "w") as f:
        json.dump(entries, f, indent=2)


def _auto_allow():
    """Output an allow decision and exit immediately (no Telegram round-trip)."""
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PermissionRequest",
            "decision": {"behavior": "allow"},
        }
    }))
    sys.exit(0)


# ── Telegram helpers ─────────────────────────────────────────────────
def api(method, data):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(data).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


TELEGRAM_MAX = 4096


def _split_text(text, max_len=TELEGRAM_MAX):
    """Split text into chunks, preferring newline boundaries."""
    chunks = []
    while len(text) > max_len:
        split_at = text.rfind('\n', 0, max_len)
        if split_at < max_len // 2:
            split_at = max_len
        chunks.append(text[:split_at])
        text = text[split_at:].lstrip('\n')
    if text:
        chunks.append(text)
    return chunks or [""]


def _esc(text):
    """Escape HTML special characters for Telegram HTML parse_mode."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def send_with_buttons(text, reply_markup):
    """Send text with buttons, splitting into multiple messages if needed.

    If text fits in one message, sends as HTML with buttons.
    If too long, sends full content as plain text, then a short message with buttons.
    """
    if len(text) <= TELEGRAM_MAX:
        return api("sendMessage", {
            "chat_id": CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "reply_markup": reply_markup,
        })

    # Too long — send full content as plain text (safe from parse errors)
    for chunk in _split_text(text):
        try:
            api("sendMessage", {"chat_id": CHAT_ID, "text": chunk})
        except Exception as e:
            print(f"[telegram] chunk send failed: {e}", file=sys.stderr)

    # Send short button message (this is the tracked msg_id)
    return api("sendMessage", {
        "chat_id": CHAT_ID,
        "text": "\u2b06\ufe0f <i>Respond to the message above:</i>",
        "parse_mode": "HTML",
        "reply_markup": reply_markup,
    })


def format_detail(tool_name, tool_input):
    """Format tool details for the permission message (HTML-safe)."""
    if tool_name == "Bash":
        cmd  = _esc(tool_input.get("command", ""))
        desc = tool_input.get("description", "")
        return (f"<i>{_esc(desc)}</i>\n" if desc else "") + f"<code>{cmd}</code>"
    elif tool_name in ("Edit", "Write", "Read"):
        return f"<code>{_esc(tool_input.get('file_path', ''))}</code>"
    elif tool_name == "WebFetch":
        return f"<code>{_esc(tool_input.get('url', ''))}</code>"
    elif tool_name == "Task":
        atype = _esc(tool_input.get("subagent_type", ""))
        desc  = _esc(tool_input.get("description", ""))
        return f"{atype}: {desc}"
    else:
        return f"<code>{_esc(json.dumps(tool_input))}</code>"


# ── Main ─────────────────────────────────────────────────────────────
def main():
    payload    = json.load(sys.stdin)

    tool_name  = payload.get("tool_name", "Unknown")
    tool_input = payload.get("tool_input", {})
    session_id = payload.get("session_id", "")

    # ── AskUserQuestion → send question to Telegram, block for answer ──
    if tool_name == "AskUserQuestion":
        _handle_elicitation(tool_input)

    # ── Allowlist check: auto-allow if same session + not expired ──
    allowlist_key = _make_allowlist_key(tool_name, tool_input)
    if _check_allowlist(allowlist_key, session_id):
        _auto_allow()

    # ── Risky command or non-Bash tool → ask via Telegram ──
    _handle_permission(tool_name, tool_input, allowlist_key, session_id)


def _handle_elicitation(tool_input):
    """Send AskUserQuestion to Telegram and block until user answers.

    Returns a 'deny' decision with the user's answer embedded in the message.
    This prevents the IDE UI from appearing (tool is denied, not executed).
    Claude reads the answer from the denial message.
    """
    questions = tool_input.get("questions", [])
    if not questions:
        _auto_allow()  # No questions → let it through

    q = questions[0]
    header = q.get("header", "")
    question_text = q.get("question", "")
    options = q.get("options", [])

    # Build Telegram message
    text = "\u2753 <b>Question from Claude</b>\n"
    if header:
        text += f"<i>{_esc(header)}</i>\n"
    text += f"\n{_esc(question_text)}\n"

    for i, opt in enumerate(options):
        label = opt.get("label", "")
        desc = opt.get("description", "")
        text += f"\n{i+1}.  {_esc(label)}"
        if desc:
            text += f"\n     {_esc(desc)}"

    text += "\n\nReply with text for a custom answer."

    # Build inline keyboard
    buttons = []
    for i, opt in enumerate(options):
        label = opt.get("label", "")
        buttons.append([{
            "text": f"{i+1}. {label}"[:40],
            "callback_data": f"eq:{i}",
        }])

    reply_markup = {"inline_keyboard": buttons}

    try:
        resp = send_with_buttons(text, reply_markup)
    except Exception as e:
        print(f"[telegram] send failed: {e}", file=sys.stderr)
        _auto_allow()  # Telegram unreachable → fall through to IDE UI

    if not resp.get("ok"):
        _auto_allow()

    msg_id = resp["result"]["message_id"]

    # Write state file so daemon knows the option mapping
    state_dir = os.path.expanduser("~/.claude/telegram-state")
    os.makedirs(state_dir, exist_ok=True)
    option_labels = [opt.get("label", "") for opt in options]
    state = {
        "msg_id": msg_id,
        "options": option_labels,
        "option_count": len(options),
        "question": question_text,
    }
    with open(os.path.join(state_dir, str(msg_id)), "w") as f:
        json.dump(state, f)
    with open(os.path.join(state_dir, "latest"), "w") as f:
        json.dump(state, f)

    # Block until daemon writes response file
    response_file = os.path.join(RESPONSE_DIR, f"eq-{msg_id}")
    if os.path.exists(response_file):
        os.remove(response_file)

    while True:
        if os.path.exists(response_file):
            try:
                with open(response_file) as f:
                    data = json.load(f)
                os.remove(response_file)
            except (json.JSONDecodeError, OSError):
                time.sleep(POLL_INTERVAL_S)
                continue

            answer = data.get("answer", "")

            # Deny the tool so IDE UI never appears.
            # Embed the answer in the denial message — Claude reads it.
            print(json.dumps({
                "hookSpecificOutput": {
                    "hookEventName": "PermissionRequest",
                    "decision": {
                        "behavior": "deny",
                        "message": f"User answered via Telegram: {answer}",
                    },
                }
            }))
            sys.exit(0)

        time.sleep(POLL_INTERVAL_S)


def _handle_permission(tool_name, tool_input, allowlist_key, session_id):
    """Standard permission flow — send to Telegram, wait for allow/deny."""
    detail = format_detail(tool_name, tool_input)

    options = [
        ("allow",        "Yes"),
        ("allow_always", "Yes, don't ask again"),
        ("deny",         "No"),
    ]

    text = f"\U0001f510 <b>Permission Request</b>\n"
    text += f"Tool: <code>{_esc(tool_name)}</code>\n{detail}\n"
    for i, (_, label) in enumerate(options):
        text += f"\n{i+1}.  {label}"

    reply_markup = {
        "inline_keyboard": [
            [{"text": f"{i+1}. {label}", "callback_data": data}]
            for i, (data, label) in enumerate(options)
        ]
    }

    try:
        resp = send_with_buttons(text, reply_markup)
    except Exception as e:
        print(f"[telegram] send failed: {e}", file=sys.stderr)
        sys.exit(0)  # Telegram unreachable → fall through to terminal dialog

    if not resp.get("ok"):
        sys.exit(0)

    msg_id = resp["result"]["message_id"]
    response_file = os.path.join(RESPONSE_DIR, str(msg_id))

    if os.path.exists(response_file):
        os.remove(response_file)

    while True:
        if os.path.exists(response_file):
            try:
                with open(response_file) as f:
                    data = json.load(f)
                os.remove(response_file)
            except (json.JSONDecodeError, OSError):
                time.sleep(POLL_INTERVAL_S)
                continue

            decision = data.get("decision", "deny")

            if decision in ("allow", "allow_always"):
                if decision == "allow_always":
                    _save_to_allowlist(allowlist_key, session_id)
                print(json.dumps({
                    "hookSpecificOutput": {
                        "hookEventName": "PermissionRequest",
                        "decision": {"behavior": "allow"},
                    }
                }))
            else:
                print(json.dumps({
                    "hookSpecificOutput": {
                        "hookEventName": "PermissionRequest",
                        "decision": {
                            "behavior": "deny",
                            "message": "Denied via Telegram",
                        },
                    }
                }))
            sys.exit(0)

        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()
