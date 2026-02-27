#!/usr/bin/env python3
"""
Claude Code PreToolUse hook for AskUserQuestion — Telegram two-way.
Sends the question to Telegram, then blocks until the user responds.
Returns skipToolExecution=true with the answer so the IDE UI is never shown.
The daemon writes a response file; this hook polls for it.
"""
import sys, json, os, time

import urllib.request

_SECRETS_PATH = os.path.expanduser("~/.claude/telegram-secrets.json")
with open(_SECRETS_PATH) as _f:
    _secrets = json.load(_f)
BOT_TOKEN = _secrets["BOT_TOKEN"]
CHAT_ID   = _secrets["CHAT_ID"]
STATE_DIR    = os.path.expanduser("~/.claude/telegram-state")
RESPONSE_DIR = os.path.expanduser("~/.claude/telegram-responses")
POLL_INTERVAL_S = 0.5

os.makedirs(STATE_DIR, exist_ok=True)
os.makedirs(RESPONSE_DIR, exist_ok=True)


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


def build_telegram_message(question_input):
    """Build Telegram message text and inline keyboard from AskUserQuestion input.

    Uses HTML parse_mode for reliable formatting — Markdown breaks on
    special characters in option text.
    """
    questions = question_input.get("questions", [])
    if not questions:
        return None, None, None

    q = questions[0]  # Handle first question
    header = q.get("header", "")
    question_text = q.get("question", "")
    options = q.get("options", [])

    # Build message text (plain with minimal HTML — mirrors terminal layout)
    text = "\u2753 <b>Question from Claude</b>\n"
    if header:
        text += f"<i>{_esc(header)}</i>\n"
    text += f"\n{_esc(question_text)}\n"

    # Add options — clean layout like the terminal
    for i, opt in enumerate(options):
        label = opt.get("label", "")
        desc = opt.get("description", "")
        text += f"\n{i+1}.  {_esc(label)}"
        if desc:
            text += f"\n     {_esc(desc)}"

    text += "\n\nReply with text for a custom answer."

    # Build inline keyboard — one button per option
    buttons = []
    for i, opt in enumerate(options):
        label = opt.get("label", "")
        buttons.append([{
            "text": f"{i+1}. {label}"[:40],
            "callback_data": f"eq:{i}",
        }])

    keyboard = {"inline_keyboard": buttons}

    return text, keyboard, options


def _skip_with_answer(answer_text):
    """Output a PreToolUse response that skips tool execution with the given answer."""
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "skipToolExecution": True,
            "toolResult": answer_text,
        }
    }))
    sys.exit(0)


def main():
    payload = json.load(sys.stdin)
    session_id = payload.get("session_id", "")
    tool_input = payload.get("tool_input", {})

    # PreToolUse gives us tool_input directly — no transcript parsing needed
    if not tool_input or not tool_input.get("questions"):
        return

    text, keyboard, options = build_telegram_message(tool_input)
    if not text:
        return

    # Send the question to Telegram (split if over 4096 char limit)
    try:
        if len(text) <= TELEGRAM_MAX:
            resp = api("sendMessage", {
                "chat_id": CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
                "reply_markup": keyboard,
            })
        else:
            # Too long — send full text as plain text, then compact version with buttons
            for chunk in _split_text(text):
                try:
                    api("sendMessage", {"chat_id": CHAT_ID, "text": chunk})
                except Exception as e:
                    print(f"[telegram] chunk send failed: {e}", file=sys.stderr)

            # Build compact version: question + buttons only
            q = tool_input.get("questions", [{}])[0]
            compact = (
                f"\u2753 <b>Question from Claude</b>\n\n"
                f"{_esc(q.get('question', ''))}\n\n"
                f"<i>Choose below (full detail above):</i>"
            )
            resp = api("sendMessage", {
                "chat_id": CHAT_ID,
                "text": compact,
                "parse_mode": "HTML",
                "reply_markup": keyboard,
            })
    except Exception as e:
        print(f"[telegram] send failed: {e}", file=sys.stderr)
        return  # Fall through to normal IDE UI

    if not resp.get("ok"):
        return

    msg_id = resp["result"]["message_id"]

    # Write state file so daemon knows the option mapping for this message
    option_labels = [opt.get("label", "") for opt in options]
    state = {
        "msg_id": msg_id,
        "session_id": session_id,
        "options": option_labels,
        "option_count": len(options),
        "question": tool_input.get("questions", [{}])[0].get("question", ""),
    }
    state_path = os.path.join(STATE_DIR, str(msg_id))
    with open(state_path, "w") as f:
        json.dump(state, f)

    # Also write a "latest" pointer so daemon can find the active elicitation
    latest_path = os.path.join(STATE_DIR, "latest")
    with open(latest_path, "w") as f:
        json.dump(state, f)

    # ── Block until user responds via Telegram ──
    response_file = os.path.join(RESPONSE_DIR, f"eq-{msg_id}")

    # Clean stale response file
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
            _skip_with_answer(
                f"User has answered your questions: {answer}. "
                f"You can now continue with the user's answers in mind."
            )

        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()
