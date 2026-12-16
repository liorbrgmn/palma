"""Lets a space owner connect their own Telegram account (the one registered
with the kibbutz bot) from inside the bot: phone -> login code -> 2FA password.

The session is built under a pending name and only moved to the space's
session path after the login succeeds and is verified to be the owner's own
account, so a half-finished login never replaces a working session."""
import asyncio
import logging
import os
from pathlib import Path

from telethon import TelegramClient, errors

import config
from web.bot_runner import SESSIONS_DIR, space_session_path, _lock_for

log = logging.getLogger(__name__)

_pending: dict[int, dict] = {}


class LoginError(Exception):
    pass


def _pending_path(space_id: int) -> str:
    return str(SESSIONS_DIR / f"{space_id}.pending")


def _remove_session_files(path: str) -> None:
    for suffix in (".session", ".session-journal"):
        Path(path + suffix).unlink(missing_ok=True)


def normalize_phone(text: str) -> str | None:
    digits = "".join(ch for ch in text if ch.isdigit())
    if text.strip().startswith("+"):
        phone = "+" + digits
    elif digits.startswith("0"):
        phone = "+972" + digits[1:]
    elif digits.startswith("972"):
        phone = "+" + digits
    else:
        return None
    return phone if 11 <= len(phone) <= 16 else None


async def cancel(space_id: int) -> None:
    p = _pending.pop(space_id, None)
    if p:
        try:
            await p["client"].disconnect()
        except Exception:
            pass
    _remove_session_files(_pending_path(space_id))


async def start(space_id: int, phone: str) -> None:
    """Sends the login code to the user's Telegram app."""
    await cancel(space_id)
    SESSIONS_DIR.mkdir(exist_ok=True)
    client = TelegramClient(_pending_path(space_id), config.API_ID, config.API_HASH)
    await client.connect()
    try:
        sent = await client.send_code_request(phone)
    except errors.PhoneNumberInvalidError:
        await client.disconnect()
        _remove_session_files(_pending_path(space_id))
        raise LoginError("מספר הטלפון לא תקין.")
    except errors.FloodWaitError as e:
        await client.disconnect()
        _remove_session_files(_pending_path(space_id))
        raise LoginError(f"טלגרם חוסם ניסיונות נוספים כרגע. נסה שוב בעוד {e.seconds // 60 + 1} דקות.")
    except Exception:
        await client.disconnect()
        _remove_session_files(_pending_path(space_id))
        raise
    _pending[space_id] = {"client": client, "phone": phone, "hash": sent.phone_code_hash}


async def submit_code(space_id: int, code: str) -> bool:
    """Returns True when done, False when a 2FA password is still needed."""
    p = _pending.get(space_id)
    if not p:
        raise LoginError("תהליך ההתחברות פג. התחל מחדש.")
    try:
        await p["client"].sign_in(p["phone"], code, phone_code_hash=p["hash"])
    except errors.SessionPasswordNeededError:
        return False
    except (errors.PhoneCodeInvalidError, errors.PhoneCodeEmptyError):
        raise LoginError("הקוד שגוי. נסה שוב.")
    except errors.PhoneCodeExpiredError:
        await cancel(space_id)
        raise LoginError("הקוד פג תוקף. התחל מחדש.")
    await _finish(space_id)
    return True


async def submit_password(space_id: int, password: str) -> None:
    p = _pending.get(space_id)
    if not p:
        raise LoginError("תהליך ההתחברות פג. התחל מחדש.")
    try:
        await p["client"].sign_in(password=password)
    except errors.PasswordHashInvalidError:
        raise LoginError("הסיסמה שגויה. נסה שוב.")
    await _finish(space_id)


async def _finish(space_id: int) -> None:
    p = _pending.pop(space_id)
    client = p["client"]
    me = await client.get_me()
    if me.id != space_id:
        # Someone logged in with a different account than the space owner's.
        try:
            await client.log_out()
        except Exception:
            await client.disconnect()
        _remove_session_files(_pending_path(space_id))
        raise LoginError("התחברת עם חשבון טלגרם אחר מזה שממנו אתה משתמש בבוט. יש להתחבר עם החשבון שלך.")
    await client.disconnect()
    final = space_session_path(space_id)
    async with _lock_for(final):
        _remove_session_files(final)
        os.replace(_pending_path(space_id) + ".session", final + ".session")
    log.info("[login] space %s connected", space_id)


async def logout(space_id: int) -> None:
    """Ends the session on Telegram's side too (it disappears from the user's
    active devices) and deletes the local file."""
    path = space_session_path(space_id)
    async with _lock_for(path):
        if Path(path + ".session").exists():
            client = TelegramClient(path, config.API_ID, config.API_HASH)
            try:
                await asyncio.wait_for(client.connect(), timeout=15)
                if await client.is_user_authorized():
                    await client.log_out()
            except Exception as e:
                log.warning("[login] log_out for space %s failed: %s", space_id, e)
            finally:
                try:
                    await client.disconnect()
                except Exception:
                    pass
        _remove_session_files(path)
