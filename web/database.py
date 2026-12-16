import aiosqlite
from pathlib import Path
from typing import Optional
from datetime import datetime, timedelta

import config

DB_PATH = Path(__file__).parent.parent / "palma.db"

# allowed_days encoding: comma-separated Python weekday() numbers
# weekday(): Mon=0 Tue=1 Wed=2 Thu=3 Fri=4 Sat=5 Sun=6
DAYS_SUN_THU = "6,0,1,2,3"

# Every row of data belongs to a space, identified by its owner's Telegram ID.
# config.OWNER_ID's space uses the default session; other spaces are listed in
# the `spaces` table and use their owner's own session.
_SPACED_TABLES = ("saved_numbers", "run_log", "allowed_users", "scheduled_entries")


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS saved_numbers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                car_number TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS run_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                car_number TEXT NOT NULL,
                name TEXT,
                ran_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                bot_response TEXT,
                triggered_by INTEGER
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS allowed_users (
                user_id INTEGER PRIMARY KEY,
                note TEXT DEFAULT '',
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS scheduled_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                car_number TEXT NOT NULL,
                name TEXT,
                scheduled_at TIMESTAMP NOT NULL,
                created_by INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                executed_at TIMESTAMP,
                bot_response TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS spaces (
                owner_id INTEGER PRIMARY KEY,
                note TEXT DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        for col, definition in [
            ("triggered_by", "INTEGER"),
        ]:
            try:
                await db.execute(f"ALTER TABLE run_log ADD COLUMN {col} {definition}")
            except Exception:
                pass
        for col, definition in [
            ("expires_at",        "TIMESTAMP"),
            ("allowed_days",      "TEXT"),
            ("fixed_car_number",  "TEXT"),
            ("can_view_contacts", "INTEGER DEFAULT 1"),
            ("can_add_contact",   "INTEGER DEFAULT 1"),
            ("daily_limit",       "INTEGER"),
        ]:
            try:
                await db.execute(f"ALTER TABLE allowed_users ADD COLUMN {col} {definition}")
            except Exception:
                pass
        # Rows from before spaces existed belong to the owner's space.
        for table in _SPACED_TABLES:
            try:
                await db.execute(f"ALTER TABLE {table} ADD COLUMN space_id INTEGER")
            except Exception:
                pass
            await db.execute(
                f"UPDATE {table} SET space_id = ? WHERE space_id IS NULL", (config.OWNER_ID,)
            )
        # Admin role was removed — former admins become unrestricted users.
        async with db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'admins'"
        ) as cursor:
            has_admins = await cursor.fetchone() is not None
        if has_admins:
            await db.execute(
                "INSERT OR IGNORE INTO allowed_users (user_id, note, space_id) "
                "SELECT user_id, note, ? FROM admins",
                (config.OWNER_ID,),
            )
            await db.execute("DROP TABLE admins")
        await db.commit()


# ── spaces ─────────────────────────────────────────────────────
async def get_space(owner_id: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM spaces WHERE owner_id = ?", (owner_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def list_spaces() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM spaces ORDER BY created_at") as cursor:
            return [dict(r) for r in await cursor.fetchall()]


async def add_space(owner_id: int, note: str = "") -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO spaces (owner_id, note) VALUES (?, ?)", (owner_id, note)
        )
        await db.commit()


async def set_space_enabled(owner_id: int, enabled: bool) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE spaces SET enabled = ? WHERE owner_id = ?", (1 if enabled else 0, owner_id)
        )
        await db.commit()


async def delete_space(owner_id: int) -> None:
    """Removes the space with its users, saved cars and pending schedules.
    Its run_log rows are kept as history."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM allowed_users WHERE space_id = ?", (owner_id,))
        await db.execute("DELETE FROM saved_numbers WHERE space_id = ?", (owner_id,))
        await db.execute(
            "UPDATE scheduled_entries SET status = 'cancelled' "
            "WHERE space_id = ? AND status = 'pending'",
            (owner_id,),
        )
        await db.execute("DELETE FROM spaces WHERE owner_id = ?", (owner_id,))
        await db.commit()


async def count_space_users(space_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM allowed_users WHERE space_id = ?", (space_id,)
        ) as cursor:
            return (await cursor.fetchone())[0]


# ── saved numbers ──────────────────────────────────────────────
async def get_saved_numbers(space_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM saved_numbers WHERE space_id = ? ORDER BY name", (space_id,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def add_saved_number(space_id: int, name: str, car_number: str) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO saved_numbers (name, car_number, space_id) VALUES (?, ?, ?)",
            (name, car_number, space_id),
        )
        await db.commit()
        return cursor.lastrowid


async def delete_saved_number(space_id: int, number_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM saved_numbers WHERE id = ? AND space_id = ?", (number_id, space_id)
        )
        await db.commit()
        return cursor.rowcount > 0


async def update_saved_number(space_id: int, number_id: int, name: str, car_number: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE saved_numbers SET name = ?, car_number = ? WHERE id = ? AND space_id = ?",
            (name, car_number, number_id, space_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_saved_number(space_id: int, number_id: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM saved_numbers WHERE id = ? AND space_id = ?", (number_id, space_id)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


# ── run log ────────────────────────────────────────────────────
async def log_run(
    space_id: int,
    car_number: str,
    name: Optional[str],
    bot_response: str,
    triggered_by: Optional[int] = None,
) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO run_log (car_number, name, bot_response, triggered_by, space_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (car_number, name, bot_response, triggered_by, space_id),
        )
        await db.commit()


async def reset_user_daily_count(user_id: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE run_log SET triggered_by = NULL WHERE triggered_by = ? AND date(ran_at) = date('now', 'localtime')",
            (user_id,),
        )
        await db.commit()


async def count_user_today(user_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM run_log WHERE triggered_by = ? AND date(ran_at) = date('now', 'localtime')",
            (user_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0


async def count_today(space_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM run_log WHERE space_id = ? AND date(ran_at) = date('now', 'localtime')",
            (space_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0


async def get_run_log(space_id: int, limit: int = 10) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM run_log WHERE space_id = ? ORDER BY ran_at DESC LIMIT ?",
            (space_id, limit),
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


# ── allowed users ──────────────────────────────────────────────
async def get_user(user_id: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM allowed_users WHERE user_id = ?", (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def add_allowed_user(
    user_id: int,
    note: str = "",
    *,
    space_id: int,
    expires_at: Optional[datetime] = None,
    allowed_days: Optional[str] = None,
    fixed_car_number: Optional[str] = None,
    can_view_contacts: bool = True,
    can_add_contact: bool = True,
    daily_limit: Optional[int] = None,
) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT OR REPLACE INTO allowed_users
               (user_id, note, expires_at, allowed_days, fixed_car_number,
                can_view_contacts, can_add_contact, daily_limit, space_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                user_id, note,
                expires_at.isoformat() if expires_at else None,
                allowed_days,
                fixed_car_number,
                1 if can_view_contacts else 0,
                1 if can_add_contact else 0,
                daily_limit,
                space_id,
            ),
        )
        await db.commit()


async def remove_allowed_user(space_id: int, user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM allowed_users WHERE user_id = ? AND space_id = ?", (user_id, space_id)
        )
        await db.commit()
        return cursor.rowcount > 0


async def is_allowed_user(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT expires_at, allowed_days FROM allowed_users WHERE user_id = ?",
            (user_id,),
        ) as cursor:
            row = await cursor.fetchone()
    if row is None:
        return False
    expires_at, allowed_days = row
    if expires_at and datetime.now() > datetime.fromisoformat(expires_at):
        return False
    if allowed_days:
        today = str(datetime.now().weekday())
        if today not in allowed_days.split(","):
            return False
    return True


async def list_allowed_users(space_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM allowed_users WHERE space_id = ? ORDER BY added_at", (space_id,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def update_user_note(space_id: int, user_id: int, note: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE allowed_users SET note = ? WHERE user_id = ? AND space_id = ?",
            (note, user_id, space_id),
        )
        await db.commit()
        return cursor.rowcount > 0


# ── scheduled entries ──────────────────────────────────────────
async def add_scheduled_entry(
    space_id: int,
    car_number: str,
    scheduled_at: datetime,
    created_by: int,
    name: Optional[str] = None,
) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO scheduled_entries (car_number, name, scheduled_at, created_by, space_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (car_number, name, scheduled_at.isoformat(), created_by, space_id),
        )
        await db.commit()
        return cursor.lastrowid


async def list_scheduled_entries(space_id: int, status: Optional[str] = "pending") -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        if status:
            query = "SELECT * FROM scheduled_entries WHERE space_id = ? AND status = ? ORDER BY scheduled_at"
            params = (space_id, status)
        else:
            query = "SELECT * FROM scheduled_entries WHERE space_id = ? ORDER BY scheduled_at"
            params = (space_id,)
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def get_due_scheduled_entries(now: datetime) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM scheduled_entries WHERE status = 'pending' AND scheduled_at <= ? "
            "ORDER BY scheduled_at",
            (now.isoformat(),),
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def claim_scheduled_entry(entry_id: int) -> bool:
    """Atomically flip pending -> running so the poll loop never runs an entry twice."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE scheduled_entries SET status = 'running' WHERE id = ? AND status = 'pending'",
            (entry_id,),
        )
        await db.commit()
        return cursor.rowcount > 0


async def finish_scheduled_entry(entry_id: int, status: str, bot_response: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE scheduled_entries SET status = ?, bot_response = ?, "
            "executed_at = CURRENT_TIMESTAMP WHERE id = ?",
            (status, bot_response, entry_id),
        )
        await db.commit()


async def cancel_scheduled_entry(space_id: int, entry_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE scheduled_entries SET status = 'cancelled' "
            "WHERE id = ? AND space_id = ? AND status = 'pending'",
            (entry_id, space_id),
        )
        await db.commit()
        return cursor.rowcount > 0


# ── stats ──────────────────────────────────────────────────────
async def get_stats(space_id: int) -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM run_log WHERE space_id = ? AND date(ran_at) = date('now', 'localtime')",
            (space_id,),
        ) as cur:
            today = (await cur.fetchone())[0]
        async with db.execute(
            "SELECT COUNT(*) FROM run_log WHERE space_id = ? AND ran_at >= datetime('now', '-7 days', 'localtime')",
            (space_id,),
        ) as cur:
            week = (await cur.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM run_log WHERE space_id = ?", (space_id,)) as cur:
            total = (await cur.fetchone())[0]
        async with db.execute(
            """SELECT r.triggered_by, u.note, COUNT(*) AS cnt
               FROM run_log r
               LEFT JOIN allowed_users u ON u.user_id = r.triggered_by
               WHERE r.triggered_by IS NOT NULL AND r.space_id = ?
               GROUP BY r.triggered_by
               ORDER BY cnt DESC
               LIMIT 3""",
            (space_id,),
        ) as cur:
            top = [dict(zip(["user_id", "note", "cnt"], row)) async for row in cur]
    return {"today": today, "week": week, "total": total, "top": top}
