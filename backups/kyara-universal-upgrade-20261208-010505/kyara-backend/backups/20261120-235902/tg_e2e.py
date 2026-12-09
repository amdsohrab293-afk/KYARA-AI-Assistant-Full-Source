from __future__ import annotations

import asyncio
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import telegram_bot as tb
from config import settings


def update_for(chat_id: int, text: str, update_id: int = 1) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": 0,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id, "is_bot": False, "first_name": "Sohrab"},
            "text": text,
        },
    }


async def main() -> int:
    chat_id = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    text = sys.argv[2] if len(sys.argv) > 2 else "Reply with only: Kyara telegram ok"
    if not chat_id:
        print("usage: tg_e2e.py CHAT_ID [TEXT]")
        return 2
    bot = tb.Telegram()
    try:
        me = await bot.call("getMe")
        print(f"bot: @{(me or {}).get('username')}")
        print(f"backend: {settings.backend_url}")
        print(f"chat: {chat_id}")
        print(f"inbound: {text!r}")
        await bot.handle(update_for(chat_id, text))
        print("handle() completed without raising")
        return 0
    finally:
        await bot.aclose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
