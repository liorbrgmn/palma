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


class SpaceNotConnected(Exception):
    pass


_AUTH_ERRORS = (
    SessionNotAuthorized,
    errors.AuthKeyUnregisteredError,
    errors.UserDeactivatedBanError,
    errors.UserDeactivatedError,
    errors.SessionRevokedError,
    errors.SessionExpiredError,
)

_NOT_CONNECTED_MSG = "חשבון פלמחים של המרחב לא מחובר. בעל המרחב צריך להתחבר דרך 🔑 חשבון פלמחים."


def space_session_path(space_id: int) -> str:
    """Telethon path (without .session) of a non-owner space's own account."""
    return str(SESSIONS_DIR / str(space_id))


def is_space_connected(space_id: int) -> bool:
    if space_id == config.OWNER_ID:
        return True
    return Path(space_session_path(space_id) + ".session").exists()


async def run_bot_for_space(car_number: str, space_id: int) -> str:
    """Owner's space uses the default session. Any other space uses only its
    owner's session — never the default one, so an entry is never registered
    under the wrong person."""
    if space_id == config.OWNER_ID:
        return await run_bot(car_number)
    if not is_space_connected(space_id):
        raise SpaceNotConnected(_NOT_CONNECTED_MSG)
    try:
        return await _run_bot_with_session(car_number, space_session_path(space_id))
    except _AUTH_ERRORS as e:
        log.warning("[bot_runner] space %s session unusable: %s", space_id, e)
        raise SpaceNotConnected(_NOT_CONNECTED_MSG) from e
