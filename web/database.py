import aiosqlite
from pathlib import Path
from typing import Optional
from datetime import datetime, timedelta

DB_PATH = Path(__file__).parent.parent / "palma.db"

# allowed_days encoding: comma-separated Python weekday() numbers
# weekday(): Mon=0 Tue=1 Wed=2 Thu=3 Fri=4 Sat=5 Sun=6
DAYS_SUN_THU = "6,0,1,2,3"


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
            CREATE TABLE IF NOT EXISTS admins (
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
        await db.commit()


async def get_saved_numbers() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM saved_numbers ORDER BY name") as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def add_saved_number(name: str, car_number: str) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO saved_numbers (name, car_number) VALUES (?, ?)",
            (name, car_number),
        )
        await db.commit()
        return cursor.lastrowid


async def delete_saved_number(number_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM saved_numbers WHERE id = ?", (number_id,)
        )
        await db.commit()
        return cursor.rowcount > 0


async def log_run(
    car_number: str,
    name: Optional[str],
    bot_response: str,
    triggered_by: Optional[int] = None,
) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO run_log (car_number, name, bot_response, triggered_by) VALUES (?, ?, ?, ?)",
            (car_number, name, bot_response, triggered_by),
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
                can_view_contacts, can_add_contact, daily_limit)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                user_id, note,
                expires_at.isoformat() if expires_at else None,
                allowed_days,
                fixed_car_number,
                1 if can_view_contacts else 0,
                1 if can_add_contact else 0,
                daily_limit,
            ),
        )
        await db.commit()


async def remove_allowed_user(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM allowed_users WHERE user_id = ?", (user_id,)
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


async def list_allowed_users() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM allowed_users ORDER BY added_at"
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def count_today() -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM run_log WHERE date(ran_at) = date('now', 'localtime')"
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0


async def get_run_log(limit: int = 10) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM run_log ORDER BY ran_at DESC LIMIT ?", (limit,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def update_saved_number(number_id: int, name: str, car_number: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE saved_numbers SET name = ?, car_number = ? WHERE id = ?",
            (name, car_number, number_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_saved_number(number_id: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM saved_numbers WHERE id = ?", (number_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def update_user_note(user_id: int, note: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE allowed_users SET note = ? WHERE user_id = ?",
            (note, user_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_admin(user_id: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM admins WHERE user_id = ?", (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def add_admin(user_id: int, note: str = "") -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO admins (user_id, note) VALUES (?, ?)",
            (user_id, note),
        )
        await db.commit()


async def remove_admin(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM admins WHERE user_id = ?", (user_id,)
        )
        await db.commit()
        return cursor.rowcount > 0


async def is_admin(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT 1 FROM admins WHERE user_id = ?", (user_id,)
        ) as cursor:
            return (await cursor.fetchone()) is not None


async def list_admins() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM admins ORDER BY added_at"
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def add_scheduled_entry(
    car_number: str,
    scheduled_at: datetime,
    created_by: int,
    name: Optional[str] = None,
) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO scheduled_entries (car_number, name, scheduled_at, created_by) "
            "VALUES (?, ?, ?, ?)",
            (car_number, name, scheduled_at.isoformat(), created_by),
        )
        await db.commit()
        return cursor.lastrowid


async def list_scheduled_entries(status: Optional[str] = "pending") -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        if status:
            query = "SELECT * FROM scheduled_entries WHERE status = ? ORDER BY scheduled_at"
            params = (status,)
        else:
            query = "SELECT * FROM scheduled_entries ORDER BY scheduled_at"
            params = ()
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def get_scheduled_entry(entry_id: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM scheduled_entries WHERE id = ?", (entry_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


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


async def cancel_scheduled_entry(entry_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE scheduled_entries SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
            (entry_id,),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_stats() -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM run_log WHERE date(ran_at) = date('now', 'localtime')"
        ) as cur:
            today = (await cur.fetchone())[0]
        async with db.execute(
            "SELECT COUNT(*) FROM run_log WHERE ran_at >= datetime('now', '-7 days', 'localtime')"
        ) as cur:
            week = (await cur.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM run_log") as cur:
            total = (await cur.fetchone())[0]
        async with db.execute(
            """SELECT r.triggered_by, u.note, COUNT(*) AS cnt
               FROM run_log r
               LEFT JOIN allowed_users u ON u.user_id = r.triggered_by
               WHERE r.triggered_by IS NOT NULL
               GROUP BY r.triggered_by
               ORDER BY cnt DESC
               LIMIT 3"""
        ) as cur:
            top = [dict(zip(["user_id", "note", "cnt"], row)) async for row in cur]
    return {"today": today, "week": week, "total": total, "top": top}
