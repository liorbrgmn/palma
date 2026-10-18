import asyncio
import logging
from pathlib import Path
from telethon import TelegramClient, events, errors
from telethon.tl.types import ReplyInlineMarkup, KeyboardButtonCallback

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
import config

log = logging.getLogger(__name__)

DEFAULT_SESSION_PATH = str(Path(__file__).parent.parent / "session_name")
SESSIONS_DIR = Path(__file__).parent.parent / "sessions"
STEP_TIMEOUT = 20

_locks: dict[str, asyncio.Lock] = {}


def _lock_for(path: str) -> asyncio.Lock:
    return _locks.setdefault(path, asyncio.Lock())


class SessionNotAuthorized(Exception):
    pass


async def _run_bot_with_session(car_number: str, path: str) -> str:
    async with _lock_for(path):
        client = TelegramClient(path, config.API_ID, config.API_HASH)
        await client.connect()
        try:
            if not await client.is_user_authorized():
                raise SessionNotAuthorized(f"session {path} not authorized")

            bot = await client.get_entity(config.KIBBUTZ_BOT_USERNAME)

            # Register ONE queue before any action so no message is ever missed
            queue: asyncio.Queue = asyncio.Queue()

            @client.on(events.NewMessage(from_users=bot.id))
            async def handler(e):
                await queue.put(e.message)

            # Step 1: open main menu
            log.info("[bot] sending תפריט ראשי")
            await client.send_message(bot, "תפריט ראשי")
            msg1 = await asyncio.wait_for(queue.get(), timeout=STEP_TIMEOUT)
            log.info("[bot] main menu received")

            # Step 2: click אורח בשער
            clicked = False
            if isinstance(msg1.reply_markup, ReplyInlineMarkup):
                for row in msg1.reply_markup.rows:
                    for btn in row.buttons:
                        if isinstance(btn, KeyboardButtonCallback) and "אורח בשער" in btn.text:
                            log.info("[bot] clicking %r", btn.text)
                            try:
                                await msg1.click(data=btn.data)
                            except Exception as e:
                                log.warning("[bot] click error (ignored): %s", e)
                            clicked = True
                            break
                    if clicked:
                        break

            if not clicked:
                raise ValueError(f"'אורח בשער' not found. Bot said: {msg1.text!r}")

            # Step 3: drain messages until bot asks for the car number
            log.info("[bot] waiting for car number prompt...")
            while True:
                msg = await asyncio.wait_for(queue.get(), timeout=STEP_TIMEOUT)
                text = msg.text or ""
                log.info("[bot] got: %r", text[:80])
                if "מספר הרכב" in text:
                    break

            # Step 4: send the car number
            log.info("[bot] sending car number: %s", car_number)
            await client.send_message(bot, car_number)

            # Step 5: wait for final confirmation
            msg_final = await asyncio.wait_for(queue.get(), timeout=STEP_TIMEOUT)
            log.info("[bot] final: %r", (msg_final.text or "")[:80])
            return msg_final.text or ""
        finally:
            await client.disconnect()


async def run_bot(car_number: str) -> str:
    """Unchanged contract — always the default/shared session."""
    return await _run_bot_with_session(car_number, DEFAULT_SESSION_PATH)


# Only errors that can occur before any message is sent to the kibbutz bot
# belong here — anything raised after a real side effect must propagate as a
# normal error instead of triggering a retry (which could double-submit the
# car number / open the gate twice under a different identity).
_FALLBACK_ERRORS = (
    SessionNotAuthorized,
    errors.AuthKeyUnregisteredError,
    errors.UserDeactivatedBanError,
    errors.UserDeactivatedError,
    errors.SessionRevokedError,
    errors.SessionExpiredError,
)


async def run_bot_for(car_number: str, session_path: str | None) -> str:
    """Session-aware entry point. Falls back to the default session if there's
    no personal session or it's unusable, so the gate always opens."""
    if session_path is None:
        return await run_bot(car_number)
    try:
        return await _run_bot_with_session(car_number, session_path)
    except _FALLBACK_ERRORS as e:
        log.warning("[bot_runner] session %s unusable (%s) — falling back to default", session_path, e)
        return await run_bot(car_number)
