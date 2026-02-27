#!/usr/bin/env python3
"""
Telegram polling daemon for Claude Code hooks.
Handles:
  1. Permission requests (callback_query: allow/deny) → writes response file
  2. Elicitation responses (callback_query: eq:N or text reply) → writes response file
"""
import json, time, os, sys
import urllib.request
import urllib.error

_SECRETS_PATH = os.path.expanduser("~/.claude/telegram-secrets.json")
with open(_SECRETS_PATH) as _f:
    _secrets = json.load(_f)
BOT_TOKEN = _secrets["BOT_TOKEN"]
CHAT_ID   = _secrets["CHAT_ID"]
RESPONSE_DIR = os.path.expanduser("~/.claude/telegram-responses")
STATE_DIR    = os.path.expanduser("~/.claude/telegram-state")
POLL_TIMEOUT_S = 30

os.makedirs(RESPONSE_DIR, exist_ok=True)
os.makedirs(STATE_DIR, exist_ok=True)


def api(method, data, timeout=None):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(data).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout or (POLL_TIMEOUT_S + 10)) as r:
        return json.loads(r.read())


# ── Helpers ───────────────────────────────────────────────────────────
def _write_elicitation_response(msg_id, answer):
    """Write a response file that the elicitation hook is polling for."""
    response_path = os.path.join(RESPONSE_DIR, f"eq-{msg_id}")
    with open(response_path, "w") as f:
        json.dump({"answer": answer, "msg_id": msg_id}, f)


# ── Handlers ─────────────────────────────────────────────────────────
def handle_permission_callback(cq, msg_id, data, chat_id):
    """Handle allow/deny permission callbacks (existing behavior)."""
    response_path = os.path.join(RESPONSE_DIR, str(msg_id))
    with open(response_path, "w") as f:
        json.dump({"decision": data, "chat_id": chat_id, "message_id": msg_id}, f)

    ack_map = {
        "allow": "\u2705 Allowed",
        "allow_always": "\U0001f513 Allowed (always)",
        "deny": "\u274c Denied",
    }
    ack_text = ack_map.get(data, data)
    try:
        api("answerCallbackQuery", {
            "callback_query_id": cq["id"], "text": ack_text,
        }, timeout=10)
    except Exception:
        pass

    try:
        api("editMessageReplyMarkup", {
            "chat_id": chat_id, "message_id": msg_id,
            "reply_markup": {"inline_keyboard": []},
        }, timeout=10)
    except Exception:
        pass

    print(f"[{time.strftime('%H:%M:%S')}] PERMISSION msg_id={msg_id} decision={data}", flush=True)


def handle_elicitation_callback(cq, msg_id, data, chat_id):
    """Handle elicitation option button press (eq:N) → write response file."""
    option_index = int(data.split(":")[1])

    # Read state file for this message
    state_path = os.path.join(STATE_DIR, str(msg_id))
    state = {}
    try:
        with open(state_path) as f:
            state = json.load(f)
    except Exception:
        pass

    options = state.get("options", [])
    label = options[option_index] if option_index < len(options) else f"Option {option_index}"

    # Acknowledge button press
    try:
        api("answerCallbackQuery", {
            "callback_query_id": cq["id"],
            "text": f"\u2705 Selected: {label}"[:200],
        }, timeout=10)
    except Exception:
        pass

    # Remove buttons
    try:
        api("editMessageReplyMarkup", {
            "chat_id": chat_id, "message_id": msg_id,
            "reply_markup": {"inline_keyboard": []},
        }, timeout=10)
    except Exception:
        pass

    # Write response file for the elicitation hook to pick up
    _write_elicitation_response(msg_id, label)

    print(f"[{time.strftime('%H:%M:%S')}] ELICITATION msg_id={msg_id} option={option_index} "
          f"label={label}", flush=True)

    # Clean up state file
    try:
        os.remove(state_path)
    except OSError:
        pass


def handle_text_reply(message):
    """Handle a text reply to an elicitation message (free text answer)."""
    text = message.get("text", "").strip()
    chat_id = message["chat"]["id"]
    reply_to = message.get("reply_to_message", {})
    reply_msg_id = reply_to.get("message_id")

    if not text or str(chat_id) != CHAT_ID:
        return

    # Check if this is a reply to an elicitation message
    if reply_msg_id:
        state_path = os.path.join(STATE_DIR, str(reply_msg_id))
        if os.path.exists(state_path):
            _write_elicitation_response(reply_msg_id, text)

            print(f"[{time.strftime('%H:%M:%S')}] FREETEXT reply_to={reply_msg_id} "
                  f"text={text[:50]}", flush=True)

            try:
                api("sendMessage", {
                    "chat_id": chat_id,
                    "text": f"\u2705 Sent: <i>{text[:100]}</i>",
                    "parse_mode": "HTML",
                    "reply_to_message_id": message["message_id"],
                }, timeout=10)
            except Exception:
                pass

            # Clean up state
            try:
                os.remove(state_path)
            except OSError:
                pass
            return

    # Not a reply — check if there's a latest active elicitation
    latest_path = os.path.join(STATE_DIR, "latest")
    if os.path.exists(latest_path):
        try:
            with open(latest_path) as f:
                state = json.load(f)
            target_msg_id = state.get("msg_id")
        except Exception:
            return

        if target_msg_id:
            _write_elicitation_response(target_msg_id, text)

            print(f"[{time.strftime('%H:%M:%S')}] FREETEXT (latest) msg_id={target_msg_id} "
                  f"text={text[:50]}", flush=True)

            try:
                api("sendMessage", {
                    "chat_id": chat_id,
                    "text": f"\u2705 Sent: <i>{text[:100]}</i>",
                    "parse_mode": "HTML",
                    "reply_to_message_id": message["message_id"],
                }, timeout=10)
            except Exception:
                pass

        try:
            os.remove(latest_path)
        except OSError:
            pass


def handle_callback_query(cq):
    """Route callback queries to permission or elicitation handler."""
    msg_id = cq["message"]["message_id"]
    data = cq["data"]
    chat_id = cq["message"]["chat"]["id"]

    if data.startswith("eq:"):
        handle_elicitation_callback(cq, msg_id, data, chat_id)
    else:
        handle_permission_callback(cq, msg_id, data, chat_id)


# ── Main loop ────────────────────────────────────────────────────────
def main():
    print(f"Telegram daemon started. Polling every {POLL_TIMEOUT_S}s. "
          f"Responses → {RESPONSE_DIR}", flush=True)

    offset = None

    # Drain stale updates
    try:
        stale = api("getUpdates", {"timeout": 0}, timeout=10)
        if stale.get("ok") and stale.get("result"):
            offset = stale["result"][-1]["update_id"] + 1
            print(f"Drained {len(stale['result'])} stale update(s), offset now {offset}",
                  flush=True)
    except Exception as e:
        print(f"Warning: failed to drain stale updates: {e}", flush=True)

    while True:
        try:
            params = {
                "timeout": POLL_TIMEOUT_S,
                "allowed_updates": ["callback_query", "message"],
            }
            if offset is not None:
                params["offset"] = offset

            updates = api("getUpdates", params)

            for upd in updates.get("result", []):
                offset = upd["update_id"] + 1

                cq = upd.get("callback_query")
                if cq:
                    handle_callback_query(cq)
                    continue

                msg = upd.get("message")
                if msg and msg.get("text"):
                    handle_text_reply(msg)

        except KeyboardInterrupt:
            print("\nDaemon stopped.", flush=True)
            sys.exit(0)
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] Poll error: {e}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
