import asyncio
import logging
from datetime import datetime

from pyrogram import Client

import config
from web.database import (
    get_due_scheduled_entries, claim_scheduled_entry, finish_scheduled_entry, log_run,
)
from web.bot_runner import run_bot_for_space
from bot.plugins.handlers import _notify_owner

log = logging.getLogger(__name__)

POLL_INTERVAL = 30  # seconds


async def _run_due_entry(client: Client, entry: dict) -> None:
    entry_id = entry["id"]
    car_number = entry["car_number"]
    created_by = entry["created_by"]
    space_id = entry["space_id"]
    if not await claim_scheduled_entry(entry_id):
        return  # already claimed by a previous poll iteration
    try:
        response = await run_bot_for_space(car_number, space_id)
        success = "הזמנתך נקלטה" in response
        await finish_scheduled_entry(entry_id, "done" if success else "failed", response)
        await log_run(space_id, car_number, entry.get("name"), response, triggered_by=created_by if success else None)
        if success:
            await _notify_owner(client, space_id, created_by, car_number, entry.get("name"))
        icon = "✅" if success else "⚠️"
        try:
            await client.send_message(
                created_by,
                f"{icon} התזמון עבור רכב **{car_number}** בוצע:\n\n{response}",
            )
        except Exception:
            pass
    except Exception as e:
        log.exception("[scheduler] failed to run entry %s", entry_id)
        await finish_scheduled_entry(entry_id, "failed", str(e))
        try:
            await client.send_message(created_by, f"❌ תזמון עבור רכב {car_number} נכשל: {e}")
        except Exception:
            pass


async def _poll_loop(client: Client) -> None:
    while True:
        try:
            due = await get_due_scheduled_entries(datetime.now())
            for entry in due:
                await _run_due_entry(client, entry)
        except Exception:
            log.exception("[scheduler] poll loop error")
        await asyncio.sleep(POLL_INTERVAL)


def start_scheduler(client: Client) -> asyncio.Task:
    return asyncio.get_event_loop().create_task(_poll_loop(client))
