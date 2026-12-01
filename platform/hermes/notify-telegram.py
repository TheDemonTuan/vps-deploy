#!/usr/bin/env python3
"""Shell hook on_human_input_request (config.yaml.j2, web agents): when a session outside Telegram
(the Webapp) waits for its user (an approval, a clarify question, sudo, a form), say so in the
agent's Telegram home chat. Hermes redacts the prompt before a hook sees it; the bot token and the
chat come from the profile's .env, then the agent's managed one over it, as Hermes loads them.
Usage: notify-telegram <webapp url> [bot api base]: the base defaults to the cloud Bot API; a bot on
its local telegram-bot-api passes that server's. Output and failures go nowhere: a hook never
blocks the prompt.
"""
import json
import os
import sys
import urllib.parse
import urllib.request

ENVS = (os.path.join(os.environ.get("HERMES_HOME", "/opt/data"), ".env"), "/etc/hermes-policy/.env")
KINDS = {"approval": "duyệt lệnh", "clarify": "câu hỏi", "sudo": "mật khẩu sudo", "elicitation": "điền form"}


def env() -> dict:
    values = {}
    for path in ENVS:
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    key, sep, value = line.strip().partition("=")
                    if sep and not key.startswith("#"):
                        values[key] = value.strip("'\"")
        except FileNotFoundError:
            pass
    return values


def main() -> None:
    event = json.load(sys.stdin)
    extra = event.get("extra") or {}
    if extra.get("platform") == "telegram":
        return  # Telegram shows the prompt itself
    cfg = env()
    chat = cfg.get("TELEGRAM_HOME_CHANNEL") or cfg.get("TELEGRAM_ALLOWED_USERS", "").split(",")[0]
    kind = extra.get("kind", "")
    prompt = (extra.get("prompt") or "").strip()
    text = (f"🔔 Hermes trên web đang chờ bạn ({KINDS.get(kind, kind)}):\n{prompt[:1500]}\n\nTrả lời ở {sys.argv[1]}\n"
            "Muốn trả lời ngay trên Telegram: trên web chat trong cuộc trò chuyện ở mục TELEGRAM, "
            "hoặc gõ /handoff telegram trong phiên web.")
    body = urllib.parse.urlencode({"chat_id": chat.strip(), "text": text, "disable_web_page_preview": "true"}).encode()
    api = sys.argv[2] if len(sys.argv) > 2 else "https://api.telegram.org"
    urllib.request.urlopen(f"{api}/bot{cfg['TELEGRAM_BOT_TOKEN']}/sendMessage", body, timeout=10)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - a notification must never break the wait it reports
        pass
