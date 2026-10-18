"""
Diagnostic script: connect to the Kibbutz bot, send 'hi', and print all
inline-keyboard buttons from the response. No clicks are performed.
"""

import asyncio
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from telethon import TelegramClient, events
from telethon.tl.types import ReplyInlineMarkup, KeyboardButtonCallback, KeyboardButtonUrl
import config

SESSION_NAME = "session_name"
TRIGGER_MESSAGE = "hi"
RESPONSE_TIMEOUT = 15
TARGETS = ["תפריט ראשי", "אורח בשער"]


def extract_buttons(markup: ReplyInlineMarkup) -> list[dict]:
    buttons = []
    for row_idx, row in enumerate(markup.rows):
        for col_idx, btn in enumerate(row.buttons):
            entry = {"row": row_idx, "col": col_idx, "text": btn.text}
            if isinstance(btn, KeyboardButtonCallback):
                entry["callback_data"] = btn.data.decode()
            elif isinstance(btn, KeyboardButtonUrl):
                entry["url"] = btn.url
            buttons.append(entry)
    return buttons


def check_targets(buttons: list[dict]) -> None:
    found = {t: False for t in TARGETS}
    for btn in buttons:
        for target in TARGETS:
            if target in btn["text"]:
                found[target] = True
    print("\n--- Target button check ---")
    for target, ok in found.items():
        status = "FOUND ✓" if ok else "NOT FOUND ✗"
        print(f"  '{target}': {status}")


async def main() -> None:
    async with TelegramClient(SESSION_NAME, config.API_ID, config.API_HASH) as client:
        me = await client.get_me()
        print(f"[*] Logged in as: {me.first_name} (id={me.id})")

        print(f"[*] Resolving bot: {config.KIBBUTZ_BOT_USERNAME}")
        bot = await client.get_entity(config.KIBBUTZ_BOT_USERNAME)
        print(f"[*] Bot resolved → {bot.username} (id={bot.id})")

        response_event = asyncio.Event()
        last_message = None

        @client.on(events.NewMessage(from_users=bot.id))
        async def handler(event):
            nonlocal last_message
            last_message = event.message
            response_event.set()

        print(f"[*] Sending trigger message: '{TRIGGER_MESSAGE}'")
        await client.send_message(config.KIBBUTZ_BOT_USERNAME, TRIGGER_MESSAGE)

        print(f"[*] Waiting up to {RESPONSE_TIMEOUT}s for a reply ...")
        try:
            await asyncio.wait_for(response_event.wait(), timeout=RESPONSE_TIMEOUT)
        except asyncio.TimeoutError:
            print("[!] No response received within timeout.")
            return

        print(f"\n[+] Bot reply received (message id={last_message.id})")
        print(f"    Text: {last_message.text!r}")

        if not last_message.reply_markup:
            print("[!] No reply markup found in the message.")
            return

        if not isinstance(last_message.reply_markup, ReplyInlineMarkup):
            print(f"[!] Markup type: {type(last_message.reply_markup)} (not inline keyboard)")
            return

        buttons = extract_buttons(last_message.reply_markup)

        print(f"\n[+] Found {len(buttons)} inline button(s):")
        for btn in buttons:
            extras = []
            if "callback_data" in btn:
                extras.append(f"callback_data={btn['callback_data']!r}")
            if "url" in btn:
                extras.append(f"url={btn['url']!r}")
            extra_str = "  " + ", ".join(extras) if extras else ""
            print(f"  [row {btn['row']}, col {btn['col']}] text={btn['text']!r}{extra_str}")

        check_targets(buttons)


if __name__ == "__main__":
    asyncio.run(main())
