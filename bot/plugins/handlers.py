from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from pyrogram import Client, filters
from pyrogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton,
)
import config
from web.database import (
    get_saved_numbers, add_saved_number, delete_saved_number, log_run,
    add_allowed_user, remove_allowed_user, is_allowed_user, list_allowed_users,
    get_user, count_user_today, reset_user_daily_count,
    get_run_log, update_saved_number, get_saved_number, update_user_note, get_stats,
    get_admin, add_admin, remove_admin, is_admin, list_admins,
    add_scheduled_entry, list_scheduled_entries, cancel_scheduled_entry,
    DAYS_SUN_THU,
)
from web.bot_runner import run_bot_for, SESSIONS_DIR

# Server clock runs in UTC (naive datetime.now() == naive UTC there), but users
# schedule things in Israel wall-clock time — convert at the input/display boundary
# and keep everything stored/compared in naive UTC, same reference as datetime.now().
IL_TZ = ZoneInfo("Asia/Jerusalem")


def _now_il() -> datetime:
    return datetime.now(IL_TZ).replace(tzinfo=None)


def _to_utc_naive(local_dt: datetime) -> datetime:
    return local_dt.replace(tzinfo=IL_TZ).astimezone(timezone.utc).replace(tzinfo=None)


def _to_il_local(utc_naive_dt: datetime) -> datetime:
    return utc_naive_dt.replace(tzinfo=timezone.utc).astimezone(IL_TZ).replace(tzinfo=None)


# ── in-memory FSM ──────────────────────────────────────────────
_states: dict = {}
IDLE                       = "idle"
WAITING_CAR                = "waiting_car"
WAITING_NAME               = "waiting_name"
WAITING_NUMBER             = "waiting_number"
WAITING_ADDUSER_ID         = "waiting_adduser_id"
WAITING_ADDUSER_NOTE       = "waiting_adduser_note"
WAITING_ADDUSER_EXP        = "waiting_adduser_exp"
WAITING_ADDUSER_DAYS       = "waiting_adduser_days"
WAITING_ADDUSER_CAR_NUMBER  = "waiting_adduser_car_number"
WAITING_ADDUSER_DAILY_LIMIT = "waiting_adduser_daily_limit"
WAITING_ADDADMIN_ID         = "waiting_addadmin_id"
WAITING_ADDADMIN_NOTE       = "waiting_addadmin_note"
EDITING_CAR_NUMBER          = "editing_car_number"
EDITING_USER_NOTE           = "editing_user_note"
EDITING_CONTACT_NAME        = "editing_contact_name"
EDITING_CONTACT_CAR         = "editing_contact_car"
WAITING_SCHEDULE_CAR        = "waiting_schedule_car"
WAITING_SCHEDULE_TIME       = "waiting_schedule_time"


def _state(uid: int) -> str:
    return _states.get(uid, {}).get("s", IDLE)


def _set(uid: int, s: str, **kw) -> None:
    _states[uid] = {"s": s, **kw}


def _dat(uid: int) -> dict:
    return _states.get(uid, {})


def _clr(uid: int) -> None:
    _states.pop(uid, None)


# ── helpers ────────────────────────────────────────────────────
def _fmt_log_entry(entry: dict) -> str:
    ran_at = entry.get("ran_at", "")
    try:
        dt = datetime.fromisoformat(ran_at)
        time_str = dt.strftime("%d/%m %H:%M")
    except Exception:
        time_str = ran_at[:16] if ran_at else "?"
    name = entry.get("name") or "ידני"
    car = entry.get("car_number", "")
    response = entry.get("bot_response") or ""
    ok = "✅" if "הזמנתך נקלטה" in response else "❌"
    return f"{ok} {name} ({car}) — {time_str}"


def _fmt_expiry(expires_at: str | None) -> str:
    if not expires_at:
        return "ללא הגבלה"
    dt = datetime.fromisoformat(expires_at)
    return f"עד {dt.strftime('%d/%m/%Y')}"


def _fmt_days(allowed_days: str | None) -> str:
    if not allowed_days:
        return "כל הימים"
    if allowed_days == DAYS_SUN_THU:
        return "ראשון–חמישי"
    return allowed_days


def _fmt_schedule_entry(e: dict) -> str:
    dt = _to_il_local(datetime.fromisoformat(e["scheduled_at"]))
    return f"🚗 {e['car_number']} — {dt.strftime('%d/%m %H:%M')}"


def _parse_schedule_time(text: str) -> datetime | None:
    """Accepts 'HH:MM' (Israel time; rolls to tomorrow if already passed today),
    'DD/MM HH:MM', or 'DD/MM/YYYY HH:MM' — all interpreted as Israel local time.
    Returns a naive UTC datetime, matching the server clock used for storage/comparison."""
    text = text.strip()
    now_local = _now_il()
    for fmt in ("%H:%M", "%d/%m %H:%M", "%d/%m/%Y %H:%M"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt == "%H:%M":
            candidate = now_local.replace(hour=parsed.hour, minute=parsed.minute, second=0, microsecond=0)
            if candidate <= now_local:
                candidate += timedelta(days=1)
        elif fmt == "%d/%m %H:%M":
            candidate = parsed.replace(second=0, microsecond=0, year=now_local.year)
            if candidate <= now_local:
                candidate = candidate.replace(year=now_local.year + 1)
        else:
            candidate = parsed.replace(second=0, microsecond=0)
        return _to_utc_naive(candidate)
    return None


# ── keyboards ──────────────────────────────────────────────────
def _main_kb(show_mgmt: bool = False, is_king: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("🚗  הכנס מספר רכב", callback_data="car_entry")],
        [InlineKeyboardButton("📋  אנשי קשר שמורים", callback_data="contacts")],
        [InlineKeyboardButton("➕  הוסף איש קשר", callback_data="add_contact")],
        [InlineKeyboardButton("📜  היסטוריית כניסות", callback_data="history")],
    ]
    if show_mgmt:
        rows.append([
            InlineKeyboardButton("🕒  תזמון הכנסת רכב", callback_data="schedule_entry"),
            InlineKeyboardButton("📅  תזמונים", callback_data="schedule_list"),
        ])
        rows.append([
            InlineKeyboardButton("👥  ניהול משתמשים", callback_data="users_mgmt"),
            InlineKeyboardButton("📊  סטטיסטיקות", callback_data="stats"),
        ])
    if is_king:
        rows.append([InlineKeyboardButton("👑  ניהול מנהלים", callback_data="admins_mgmt")])
    return InlineKeyboardMarkup(rows)


def _back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️  תפריט ראשי", callback_data="menu")]])


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌  ביטול", callback_data="menu")]])


def _cancel_users_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌  ביטול", callback_data="users_mgmt")]])


def _skip_note_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("דלג על שם", callback_data="users_add_skip")],
        [InlineKeyboardButton("❌  ביטול", callback_data="users_mgmt")],
    ])


def _expiry_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ללא הגבלה", callback_data="adduser_exp_none"),
            InlineKeyboardButton("יום", callback_data="adduser_exp_day"),
        ],
        [
            InlineKeyboardButton("שבוע", callback_data="adduser_exp_week"),
            InlineKeyboardButton("חודש", callback_data="adduser_exp_month"),
        ],
        [
            InlineKeyboardButton("3 חודשים", callback_data="adduser_exp_3mo"),
        ],
        [InlineKeyboardButton("❌  ביטול", callback_data="users_mgmt")],
    ])


def _days_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("כל הימים", callback_data="adduser_days_all")],
        [InlineKeyboardButton("ראשון–חמישי", callback_data="adduser_days_sun_thu")],
        [InlineKeyboardButton("❌  ביטול", callback_data="users_mgmt")],
    ])


def _car_restriction_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚗  כל מספר רכב", callback_data="adduser_car_any")],
        [InlineKeyboardButton("🔒  מספר קבוע בלבד", callback_data="adduser_car_fixed")],
        [InlineKeyboardButton("❌  ביטול", callback_data="users_mgmt")],
    ])


def _daily_limit_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ללא הגבלה", callback_data="adduser_limit_none"),
            InlineKeyboardButton("1", callback_data="adduser_limit_1"),
        ],
        [
            InlineKeyboardButton("2", callback_data="adduser_limit_2"),
            InlineKeyboardButton("3", callback_data="adduser_limit_3"),
        ],
        [
            InlineKeyboardButton("5", callback_data="adduser_limit_5"),
            InlineKeyboardButton("10", callback_data="adduser_limit_10"),
        ],
        [InlineKeyboardButton("❌  ביטול", callback_data="users_mgmt")],
    ])


def _schedule_time_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("בעוד 30 דק'", callback_data="schedin_30"),
            InlineKeyboardButton("בעוד שעה", callback_data="schedin_60"),
        ],
        [
            InlineKeyboardButton("בעוד שעתיים", callback_data="schedin_120"),
            InlineKeyboardButton("בעוד 3 שעות", callback_data="schedin_180"),
        ],
        [InlineKeyboardButton("❌  ביטול", callback_data="menu")],
    ])


async def _schedule_list_kb() -> tuple[InlineKeyboardMarkup, list]:
    entries = await list_scheduled_entries("pending")
    rows = []
    for e in entries:
        rows.append([
            InlineKeyboardButton(_fmt_schedule_entry(e), callback_data="noop"),
            InlineKeyboardButton("🗑", callback_data=f"schedcancel_{e['id']}"),
        ])
    rows.append([InlineKeyboardButton("⬅️  תפריט ראשי", callback_data="menu")])
    return InlineKeyboardMarkup(rows), entries


def _contacts_perm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅  צפייה + הוספה", callback_data="adduser_contacts_full")],
        [InlineKeyboardButton("👁  צפייה בלבד", callback_data="adduser_contacts_view")],
        [InlineKeyboardButton("🚫  ללא גישה לאנשי קשר", callback_data="adduser_contacts_none")],
        [InlineKeyboardButton("❌  ביטול", callback_data="users_mgmt")],
    ])


async def _contacts_kb() -> tuple[InlineKeyboardMarkup, list]:
    contacts = await get_saved_numbers()
    rows = []
    for c in contacts:
        rows.append([
            InlineKeyboardButton(
                f"🚗  {c['name']}  ({c['car_number']})",
                callback_data=f"run_{c['id']}",
            ),
            InlineKeyboardButton("✏️", callback_data=f"editc_{c['id']}"),
            InlineKeyboardButton("🗑", callback_data=f"del_{c['id']}"),
        ])
    rows.append([InlineKeyboardButton("⬅️  תפריט ראשי", callback_data="menu")])
    return InlineKeyboardMarkup(rows), contacts


def _contact_edit_kb(cid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ שנה שם", callback_data=f"editc_name_{cid}")],
        [InlineKeyboardButton("✏️ שנה מספר רכב", callback_data=f"editc_car_{cid}")],
        [InlineKeyboardButton("⬅️ חזרה לרשימה", callback_data="contacts")],
    ])


async def _users_mgmt_kb() -> tuple[InlineKeyboardMarkup, list]:
    users = await list_allowed_users()
    rows = []
    for u in users:
        label = u["note"] if u.get("note") else f"ID {u['user_id']}"
        has_restriction = bool(
            u.get("expires_at") or u.get("allowed_days") or
            u.get("fixed_car_number") or u.get("daily_limit") or
            not u.get("can_view_contacts", 1) or
            not u.get("can_add_contact", 1)
        )
        prefix = "🔒 " if has_restriction else "👤 "
        rows.append([
            InlineKeyboardButton(f"{prefix}{label}", callback_data=f"userinfo_{u['user_id']}"),
            InlineKeyboardButton("🔄", callback_data=f"resetlimit_{u['user_id']}"),
            InlineKeyboardButton("🗑", callback_data=f"delusr_{u['user_id']}"),
        ])
    rows.append([InlineKeyboardButton("➕  הוסף משתמש", callback_data="users_add")])
    rows.append([InlineKeyboardButton("⬅️  תפריט ראשי", callback_data="menu")])
    return InlineKeyboardMarkup(rows), users


async def _admins_mgmt_kb() -> tuple[InlineKeyboardMarkup, list]:
    admins = await list_admins()
    rows = []
    for a in admins:
        label = a["note"] if a.get("note") else f"ID {a['user_id']}"
        rows.append([
            InlineKeyboardButton(f"👑 {label}", callback_data=f"admininfo_{a['user_id']}"),
            InlineKeyboardButton("🗑", callback_data=f"deladmin_{a['user_id']}"),
        ])
    rows.append([InlineKeyboardButton("➕  הוסף מנהל", callback_data="admins_add")])
    rows.append([InlineKeyboardButton("⬅️  תפריט ראשי", callback_data="menu")])
    return InlineKeyboardMarkup(rows), admins


def _admin_skip_note_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("דלג על שם", callback_data="admins_add_skip")],
        [InlineKeyboardButton("❌  ביטול", callback_data="admins_mgmt")],
    ])


def _cancel_admins_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌  ביטול", callback_data="admins_mgmt")]])


# ── edit-user helpers ──────────────────────────────────────────
def _user_info_text(u: dict) -> str:
    note   = u.get("note") or "—"
    expiry = _fmt_expiry(u.get("expires_at"))
    days   = _fmt_days(u.get("allowed_days"))
    fixed  = u.get("fixed_car_number") or "כל מספר"
    cv, ca = u.get("can_view_contacts", 1), u.get("can_add_contact", 1)
    contacts = "צפייה + הוספה" if (cv and ca) else ("צפייה בלבד" if cv else "ללא גישה")
    limit  = f"{u['daily_limit']}/יום" if u.get("daily_limit") else "ללא הגבלה"
    return (
        f"👤 **{note}** (`{u['user_id']}`)\n\n"
        f"⏱ גישה: {expiry}\n"
        f"📅 ימים: {days}\n"
        f"🚗 רכב: {fixed}\n"
        f"📋 קשרים: {contacts}\n"
        f"🔢 מגבלה: {limit}"
    )


def _user_edit_kb(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✏️ שם",       callback_data=f"edit_note_{uid}"),
            InlineKeyboardButton("✏️ גישה",    callback_data=f"edit_exp_{uid}"),
        ],
        [
            InlineKeyboardButton("✏️ ימים",    callback_data=f"edit_days_{uid}"),
            InlineKeyboardButton("✏️ מספר רכב", callback_data=f"edit_car_{uid}"),
        ],
        [
            InlineKeyboardButton("✏️ קשרים",   callback_data=f"edit_contacts_{uid}"),
            InlineKeyboardButton("✏️ מגבלה יומית", callback_data=f"edit_limit_{uid}"),
        ],
        [InlineKeyboardButton("⬅️ חזרה לרשימה", callback_data="users_mgmt")],
    ])


def _edit_exp_kb(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ללא הגבלה", callback_data=f"do_edit_exp_{uid}_none"),
            InlineKeyboardButton("יום",       callback_data=f"do_edit_exp_{uid}_day"),
        ],
        [
            InlineKeyboardButton("שבוע",  callback_data=f"do_edit_exp_{uid}_week"),
            InlineKeyboardButton("חודש",  callback_data=f"do_edit_exp_{uid}_month"),
        ],
        [InlineKeyboardButton("3 חודשים", callback_data=f"do_edit_exp_{uid}_3mo")],
        [InlineKeyboardButton("❌  ביטול", callback_data=f"userinfo_{uid}")],
    ])


def _edit_days_kb(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("כל הימים",     callback_data=f"do_edit_days_{uid}_all")],
        [InlineKeyboardButton("ראשון–חמישי", callback_data=f"do_edit_days_{uid}_sun_thu")],
        [InlineKeyboardButton("❌  ביטול",    callback_data=f"userinfo_{uid}")],
    ])


def _edit_car_kb(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚗  כל מספר רכב",   callback_data=f"do_edit_car_{uid}_any")],
        [InlineKeyboardButton("🔒  מספר קבוע בלבד", callback_data=f"do_edit_car_{uid}_fixed")],
        [InlineKeyboardButton("❌  ביטול",          callback_data=f"userinfo_{uid}")],
    ])


def _edit_contacts_kb(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅  צפייה + הוספה",      callback_data=f"do_edit_contacts_{uid}_full")],
        [InlineKeyboardButton("👁  צפייה בלבד",         callback_data=f"do_edit_contacts_{uid}_view")],
        [InlineKeyboardButton("🚫  ללא גישה לאנשי קשר", callback_data=f"do_edit_contacts_{uid}_none")],
        [InlineKeyboardButton("❌  ביטול",              callback_data=f"userinfo_{uid}")],
    ])


def _edit_limit_kb(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ללא הגבלה", callback_data=f"do_edit_limit_{uid}_none"),
            InlineKeyboardButton("1",         callback_data=f"do_edit_limit_{uid}_1"),
        ],
        [
            InlineKeyboardButton("2", callback_data=f"do_edit_limit_{uid}_2"),
            InlineKeyboardButton("3", callback_data=f"do_edit_limit_{uid}_3"),
        ],
        [
            InlineKeyboardButton("5",  callback_data=f"do_edit_limit_{uid}_5"),
            InlineKeyboardButton("10", callback_data=f"do_edit_limit_{uid}_10"),
        ],
        [InlineKeyboardButton("❌  ביטול", callback_data=f"userinfo_{uid}")],
    ])


async def _refresh_userinfo(cb: CallbackQuery, edit_uid: int) -> None:
    u = await get_user(edit_uid)
    if u:
        await cb.message.edit_text(_user_info_text(u), reply_markup=_user_edit_kb(edit_uid))


# ── king / admin helper ─────────────────────────────────────────
async def _is_king_or_admin(uid: int) -> bool:
    return uid == config.OWNER_ID or await is_admin(uid)


async def _session_path_for(uid: int) -> str | None:
    if uid == config.OWNER_ID or not await is_admin(uid):
        return None  # ברירת המחדל
    path = SESSIONS_DIR / f"{uid}.session"
    return str(SESSIONS_DIR / str(uid)) if path.exists() else None


# ── owner (king) notification ───────────────────────────────────
async def _notify_owner(client: Client, uid: int, car_number: str, name: str | None) -> None:
    if uid == config.OWNER_ID:
        return
    user = await get_user(uid) or await get_admin(uid)
    label = user.get("note") if user and user.get("note") else f"ID {uid}"
    car_label = f"{name} ({car_number})" if name else car_number
    try:
        await client.send_message(
            config.OWNER_ID,
            f"🔔 **{label}** פתח את השער עבור רכב **{car_label}**",
        )
    except Exception:
        pass


# ── daily limit helper ────────────────────────────────────────
async def _check_limit(uid: int) -> tuple[bool, int, int]:
    """Returns (allowed, used_today, limit). allowed=True if OK to run."""
    if await _is_king_or_admin(uid):
        return True, 0, 0
    user = await get_user(uid)
    if not user:
        return True, 0, 0
    limit = user.get("daily_limit")
    if not limit:
        return True, 0, 0
    used = await count_user_today(uid)
    return used < limit, used, limit


# ── authorization filters ──────────────────────────────────────
async def _king_or_admin_filter(_, __, update) -> bool:
    from_user = getattr(update, "from_user", None)
    if from_user is None:
        return False
    return await _is_king_or_admin(from_user.id)


_king_or_admin_cb  = filters.create(_king_or_admin_filter)
_king_or_admin_msg = _king_or_admin_cb & filters.private

_king_only_msg = filters.user(config.OWNER_ID) & filters.private
_king_only_cb  = filters.user(config.OWNER_ID)


async def _is_authorized(_, __, update) -> bool:
    from_user = getattr(update, "from_user", None)
    if from_user is None:
        return False
    if await _is_king_or_admin(from_user.id):
        return True
    return await is_allowed_user(from_user.id)


_authorized     = filters.create(_is_authorized)
_authorized_msg = _authorized & filters.private


# ── /start ─────────────────────────────────────────────────────
@Client.on_message(filters.command("start") & filters.private & ~_authorized)
async def cmd_start_unauthorized(client: Client, message: Message):
    uid = message.from_user.id
    await message.reply(
        f"🔒 הבוט פרטי ואינו פתוח לשימוש כללי.\n\n"
        f"לבקשת גישה, פנה למנהל ושלח לו את המספר שלך:\n`{uid}`"
    )


_PERSISTENT_KB = ReplyKeyboardMarkup(
    [[KeyboardButton("🏠 תפריט ראשי")]],
    resize_keyboard=True,
    is_persistent=True,
)


@Client.on_message(filters.command("start") & _authorized_msg)
async def cmd_start(client: Client, message: Message):
    _clr(message.from_user.id)
    uid = message.from_user.id
    show_mgmt = await _is_king_or_admin(uid)
    is_king = uid == config.OWNER_ID
    await message.reply("🏠 פלמה – ניהול אורחים בשער", reply_markup=_PERSISTENT_KB)
    await message.reply("בחר פעולה:", reply_markup=_main_kb(show_mgmt, is_king))


# ── callback: תפריט ראשי ──────────────────────────────────────
@Client.on_callback_query(_authorized & filters.regex(r"^menu$"))
async def cb_menu(client: Client, cb: CallbackQuery):
    _clr(cb.from_user.id)
    await cb.answer()
    uid = cb.from_user.id
    show_mgmt = await _is_king_or_admin(uid)
    is_king = uid == config.OWNER_ID
    await cb.message.edit_text(
        "🏠 **פלמה – ניהול אורחים בשער**\n\nבחר פעולה:",
        reply_markup=_main_kb(show_mgmt, is_king),
    )


# ── callback: הכנסת מספר רכב ──────────────────────────────────
@Client.on_callback_query(_authorized & filters.regex(r"^car_entry$"))
async def cb_car_entry(client: Client, cb: CallbackQuery):
    uid = cb.from_user.id
    await cb.answer()
    if not await _is_king_or_admin(uid):
        user = await get_user(uid)
        if user and user.get("fixed_car_number"):
            fixed_car = user["fixed_car_number"]
            allowed, used, limit = await _check_limit(uid)
            if not allowed:
                await cb.message.edit_text(
                    f"🚫 הגעת למגבלת הכניסות להיום ({used}/{limit}).",
                    reply_markup=_back_kb(),
                )
                return
            await cb.message.edit_text(f"⏳ מאמת כניסה עבור רכב {fixed_car}...")
            try:
                response = await run_bot_for(fixed_car, await _session_path_for(uid))
                success = "הזמנתך נקלטה" in response
                await log_run(fixed_car, user.get("note") or None, response, triggered_by=uid if success else None)
                if success:
                    await _notify_owner(client, uid, fixed_car, user.get("note"))
                await cb.message.edit_text(
                    f"✅ רכב {fixed_car}\n\n{response}",
                    reply_markup=_back_kb(),
                )
            except Exception as e:
                await cb.message.edit_text(f"❌ שגיאה: {e}", reply_markup=_back_kb())
            return
    _set(uid, WAITING_CAR)
    await cb.message.edit_text(
        "🚗 **הכנסת מספר רכב**\n\nהקלד את מספר הרכב:",
        reply_markup=_cancel_kb(),
    )


# ── callback: רשימת אנשי קשר ──────────────────────────────────
@Client.on_callback_query(_authorized & filters.regex(r"^contacts$"))
async def cb_contacts(client: Client, cb: CallbackQuery):
    uid = cb.from_user.id
    if not await _is_king_or_admin(uid):
        user = await get_user(uid)
        if user and not user.get("can_view_contacts", 1):
            await cb.answer("🚫 אין לך הרשאה לצפות באנשי קשר", show_alert=True)
            return
    await cb.answer()
    kb, contacts = await _contacts_kb()
    text = "📋 **אנשי קשר שמורים:**\nלחץ על שם לאישור כניסה  |  🗑 למחיקה" if contacts else "📋 אין אנשי קשר שמורים עדיין."
    await cb.message.edit_text(text, reply_markup=kb)


# ── callback: הרצה לפי איש קשר ───────────────────────────────
@Client.on_callback_query(_authorized & filters.regex(r"^run_(\d+)$"))
async def cb_run(client: Client, cb: CallbackQuery):
    await cb.answer()
    cid = int(cb.matches[0].group(1))
    contacts = await get_saved_numbers()
    contact = next((c for c in contacts if c["id"] == cid), None)
    if not contact:
        await cb.message.edit_text("❌ איש הקשר לא נמצא.", reply_markup=_back_kb())
        return
    allowed, used, limit = await _check_limit(cb.from_user.id)
    if not allowed:
        await cb.message.edit_text(
            f"🚫 הגעת למגבלת הכניסות להיום ({used}/{limit}).",
            reply_markup=_back_kb(),
        )
        return
    await cb.message.edit_text(
        f"⏳ מאמת כניסה עבור **{contact['name']}** (רכב {contact['car_number']})..."
    )
    try:
        response = await run_bot_for(contact["car_number"], await _session_path_for(cb.from_user.id))
        success = "הזמנתך נקלטה" in response
        await log_run(contact["car_number"], contact["name"], response, triggered_by=cb.from_user.id if success else None)
        if success:
            await _notify_owner(client, cb.from_user.id, contact["car_number"], contact["name"])
        await cb.message.edit_text(
            f"✅ **{contact['name']}** (רכב {contact['car_number']})\n\n{response}",
            reply_markup=_back_kb(),
        )
    except Exception as e:
        await cb.message.edit_text(f"❌ שגיאה: {e}", reply_markup=_back_kb())


# ── callback: מחיקת איש קשר ──────────────────────────────────
@Client.on_callback_query(_authorized & filters.regex(r"^del_(\d+)$"))
async def cb_delete(client: Client, cb: CallbackQuery):
    cid = int(cb.matches[0].group(1))
    await delete_saved_number(cid)
    await cb.answer("✅ נמחק")
    kb, contacts = await _contacts_kb()
    text = "📋 **אנשי קשר שמורים:**\nלחץ על שם לאישור כניסה  |  🗑 למחיקה" if contacts else "📋 אין אנשי קשר שמורים עדיין."
    await cb.message.edit_text(text, reply_markup=kb)


# ── callback: הוספת איש קשר ──────────────────────────────────
@Client.on_callback_query(_authorized & filters.regex(r"^add_contact$"))
async def cb_add_contact(client: Client, cb: CallbackQuery):
    uid = cb.from_user.id
    if not await _is_king_or_admin(uid):
        user = await get_user(uid)
        if user and not user.get("can_add_contact", 1):
            await cb.answer("🚫 אין לך הרשאה להוסיף אנשי קשר", show_alert=True)
            return
    _set(uid, WAITING_NAME)
    await cb.answer()
    await cb.message.edit_text(
        "➕ **הוספת איש קשר**\n\nמה **שם** האיש קשר?",
        reply_markup=_cancel_kb(),
    )


# ── callback: תזמון הכנסת רכב (מנהלים בלבד) ──────────────────
@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^schedule_entry$"))
async def cb_schedule_entry(client: Client, cb: CallbackQuery):
    _set(cb.from_user.id, WAITING_SCHEDULE_CAR)
    await cb.answer()
    await cb.message.edit_text(
        "🕒 **תזמון הכנסת רכב**\n\nהקלד את מספר הרכב:",
        reply_markup=_cancel_kb(),
    )


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^schedin_(30|60|120|180)$"))
async def cb_schedule_quick_time(client: Client, cb: CallbackQuery):
    uid = cb.from_user.id
    data = _dat(uid)
    car_number = data.get("car_number")
    if not car_number:
        await cb.answer("שגיאה – התחל מחדש", show_alert=True)
        return
    minutes = int(cb.matches[0].group(1))
    scheduled_local = _now_il() + timedelta(minutes=minutes)
    _clr(uid)
    await add_scheduled_entry(car_number, _to_utc_naive(scheduled_local), uid)
    await cb.answer("✅ תוזמן")
    await cb.message.edit_text(
        f"✅ רכב **{car_number}** תוזמן להכנסה ב-{scheduled_local.strftime('%d/%m %H:%M')}.",
        reply_markup=_back_kb(),
    )


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^schedule_list$"))
async def cb_schedule_list(client: Client, cb: CallbackQuery):
    _clr(cb.from_user.id)
    await cb.answer()
    kb, entries = await _schedule_list_kb()
    text = "📅 **תזמונים ממתינים:**" if entries else "📅 אין תזמונים ממתינים כרגע."
    await cb.message.edit_text(text, reply_markup=kb)


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^schedcancel_(\d+)$"))
async def cb_schedule_cancel(client: Client, cb: CallbackQuery):
    entry_id = int(cb.matches[0].group(1))
    cancelled = await cancel_scheduled_entry(entry_id)
    await cb.answer("✅ התזמון בוטל" if cancelled else "❌ לא ניתן לבטל (כבר בוצע?)", show_alert=not cancelled)
    kb, entries = await _schedule_list_kb()
    text = "📅 **תזמונים ממתינים:**" if entries else "📅 אין תזמונים ממתינים כרגע."
    await cb.message.edit_text(text, reply_markup=kb)


@Client.on_callback_query(filters.regex(r"^noop$"))
async def cb_noop(client: Client, cb: CallbackQuery):
    await cb.answer()


# ── הודעות טקסט – ניתוב לפי מצב (FSM) ────────────────────────
@Client.on_message(_authorized_msg & filters.text & ~filters.regex(r"^/"))
async def on_text(client: Client, message: Message):
    uid = message.from_user.id
    state = _state(uid)
    text = message.text.strip()

    if text == "🏠 תפריט ראשי":
        _clr(uid)
        await message.reply(
            "בחר פעולה:",
            reply_markup=_main_kb(await _is_king_or_admin(uid), uid == config.OWNER_ID),
        )
        return

    if state == WAITING_CAR:
        allowed, used, limit = await _check_limit(uid)
        if not allowed:
            _clr(uid)
            await message.reply(
                f"🚫 הגעת למגבלת הכניסות להיום ({used}/{limit}).",
                reply_markup=_back_kb(),
            )
            return
        _clr(uid)
        status = await message.reply(f"⏳ מאמת כניסה עבור רכב {text}...")
        try:
            response = await run_bot_for(text, await _session_path_for(uid))
            success = "הזמנתך נקלטה" in response
            await log_run(text, None, response, triggered_by=uid if success else None)
            if success:
                await _notify_owner(client, uid, text, None)
            await status.edit_text(f"✅ רכב {text}\n\n{response}", reply_markup=_back_kb())
        except Exception as e:
            await status.edit_text(f"❌ שגיאה: {e}", reply_markup=_back_kb())

    elif state == WAITING_SCHEDULE_CAR:
        if not text.isdigit() or not (6 <= len(text) <= 8):
            await message.reply(
                "❌ מספר רכב לא תקין. יש להקליד 6–8 ספרות בלבד.",
                reply_markup=_cancel_kb(),
            )
            return
        _set(uid, WAITING_SCHEDULE_TIME, car_number=text)
        await message.reply(
            f"🕒 מתי להכניס את רכב **{text}**?\n\n"
            f"בחר אפשרות מהירה, או הקלד שעה (לפי שעון ישראל) בפורמט `HH:MM` "
            f"(להיום/מחר) או `DD/MM HH:MM`:",
            reply_markup=_schedule_time_kb(),
        )

    elif state == WAITING_SCHEDULE_TIME:
        car_number = _dat(uid).get("car_number")
        if not car_number:
            _clr(uid)
            await message.reply("שגיאה – התחל מחדש")
            return
        scheduled_at = _parse_schedule_time(text)
        if not scheduled_at:
            await message.reply(
                "❌ פורמט שעה לא תקין. השתמש ב-`HH:MM` או `DD/MM HH:MM`.",
                reply_markup=_schedule_time_kb(),
            )
            return
        if scheduled_at <= datetime.now():
            await message.reply(
                "❌ הזמן שהוקלד כבר עבר. בחר זמן עתידי.",
                reply_markup=_schedule_time_kb(),
            )
            return
        _clr(uid)
        await add_scheduled_entry(car_number, scheduled_at, uid)
        await message.reply(
            f"✅ רכב **{car_number}** תוזמן להכנסה ב-{_to_il_local(scheduled_at).strftime('%d/%m %H:%M')}.",
            reply_markup=_back_kb(),
        )

    elif state == WAITING_NAME:
        _set(uid, WAITING_NUMBER, name=text)
        await message.reply(f"🚗 מה מספר הרכב של **{text}**?", reply_markup=_cancel_kb())

    elif state == WAITING_NUMBER:
        if not text.isdigit() or not (6 <= len(text) <= 8):
            await message.reply(
                "❌ מספר רכב לא תקין. יש להקליד 6–8 ספרות בלבד.",
                reply_markup=_cancel_kb(),
            )
            return
        name = _dat(uid).get("name", "")
        _clr(uid)
        await add_saved_number(name, text)
        await message.reply(f"✅ **{name}** (רכב {text}) נשמר בהצלחה!", reply_markup=_back_kb())

    elif state == WAITING_ADDUSER_ID:
        if not text.lstrip("-").isdigit():
            await message.reply("❌ ID לא תקין. יש להקליד מספר בלבד.", reply_markup=_cancel_users_kb())
            return
        new_uid = int(text)
        if new_uid == config.OWNER_ID:
            await message.reply("❌ הבעלים כבר מורשה.", reply_markup=_cancel_users_kb())
            return
        if await is_admin(new_uid):
            await message.reply("❌ המשתמש כבר מנהל — הרשאותיו כבר מלאות.", reply_markup=_cancel_users_kb())
            return
        _set(uid, WAITING_ADDUSER_NOTE, new_uid=new_uid)
        await message.reply(
            f"👤 ID `{new_uid}` התקבל.\n\nמה **השם** של המשתמש? (או לחץ דלג)",
            reply_markup=_skip_note_kb(),
        )

    elif state == WAITING_ADDUSER_NOTE:
        data = _dat(uid)
        _set(uid, WAITING_ADDUSER_EXP, new_uid=data.get("new_uid"), note=text)
        await message.reply("⏱ **תקופת גישה** — בחר:", reply_markup=_expiry_kb())

    elif state == WAITING_ADDUSER_CAR_NUMBER:
        data = _dat(uid)
        _set(uid, WAITING_ADDUSER_DAYS,
             new_uid=data.get("new_uid"), note=data.get("note", ""),
             expires_at=data.get("expires_at"), allowed_days=data.get("allowed_days"),
             fixed_car_number=text)
        await message.reply(
            "📋 **הרשאות אנשי קשר:**\nמה המשתמש יכול לעשות?",
            reply_markup=_contacts_perm_kb(),
        )

    elif state == EDITING_CAR_NUMBER:
        data     = _dat(uid)
        edit_uid = data.get("edit_uid")
        if not edit_uid:
            _clr(uid)
            await message.reply("שגיאה – התחל מחדש")
            return
        if not text.isdigit() or not (6 <= len(text) <= 8):
            await message.reply(
                "❌ מספר רכב לא תקין. יש להקליד 6–8 ספרות בלבד.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("❌  ביטול", callback_data=f"userinfo_{edit_uid}"),
                ]]),
            )
            return
        u = await get_user(edit_uid)
        if not u:
            _clr(uid)
            await message.reply("משתמש לא נמצא")
            return
        await add_allowed_user(
            edit_uid, u.get("note", ""),
            expires_at=datetime.fromisoformat(u["expires_at"]) if u.get("expires_at") else None,
            allowed_days=u.get("allowed_days"),
            fixed_car_number=text,
            can_view_contacts=bool(u.get("can_view_contacts", 1)),
            can_add_contact=bool(u.get("can_add_contact", 1)),
            daily_limit=u.get("daily_limit"),
        )
        _clr(uid)
        u = await get_user(edit_uid)
        await message.reply(_user_info_text(u), reply_markup=_user_edit_kb(edit_uid))

    elif state == EDITING_USER_NOTE:
        data     = _dat(uid)
        edit_uid = data.get("edit_uid")
        if not edit_uid:
            _clr(uid)
            await message.reply("שגיאה – התחל מחדש")
            return
        _clr(uid)
        await update_user_note(edit_uid, text)
        u = await get_user(edit_uid)
        if u:
            await message.reply(_user_info_text(u), reply_markup=_user_edit_kb(edit_uid))

    elif state == EDITING_CONTACT_NAME:
        data = _dat(uid)
        cid  = data.get("cid")
        if not cid:
            _clr(uid)
            await message.reply("שגיאה – התחל מחדש")
            return
        c = await get_saved_number(cid)
        if not c:
            _clr(uid)
            await message.reply("איש הקשר לא נמצא")
            return
        _clr(uid)
        await update_saved_number(cid, text, c["car_number"])
        kb, contacts = await _contacts_kb()
        await message.reply(
            f"✅ השם עודכן ל-**{text}**.\n\n📋 **אנשי קשר שמורים:**",
            reply_markup=kb,
        )

    elif state == EDITING_CONTACT_CAR:
        data = _dat(uid)
        cid  = data.get("cid")
        if not cid:
            _clr(uid)
            await message.reply("שגיאה – התחל מחדש")
            return
        if not text.isdigit() or not (6 <= len(text) <= 8):
            await message.reply(
                "❌ מספר רכב לא תקין. יש להקליד 6–8 ספרות בלבד.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("❌  ביטול", callback_data="contacts"),
                ]]),
            )
            return
        c = await get_saved_number(cid)
        if not c:
            _clr(uid)
            await message.reply("איש הקשר לא נמצא")
            return
        _clr(uid)
        await update_saved_number(cid, c["name"], text)
        kb, contacts = await _contacts_kb()
        await message.reply(
            f"✅ מספר הרכב עודכן ל-**{text}**.\n\n📋 **אנשי קשר שמורים:**",
            reply_markup=kb,
        )

    elif state in (WAITING_ADDUSER_EXP, WAITING_ADDUSER_DAYS):
        await message.reply("בבקשה לחץ על אחד הכפתורים.")

    elif state == WAITING_ADDADMIN_ID:
        if not text.lstrip("-").isdigit():
            await message.reply("❌ ID לא תקין. יש להקליד מספר בלבד.", reply_markup=_cancel_admins_kb())
            return
        new_admin_uid = int(text)
        if new_admin_uid == config.OWNER_ID:
            await message.reply("❌ המלך כבר בעל כל ההרשאות.", reply_markup=_cancel_admins_kb())
            return
        if await is_admin(new_admin_uid):
            await message.reply("❌ המשתמש כבר מנהל.", reply_markup=_cancel_admins_kb())
            return
        _set(uid, WAITING_ADDADMIN_NOTE, new_admin_uid=new_admin_uid)
        await message.reply(
            f"👑 ID `{new_admin_uid}` התקבל.\n\nמה **השם** של המנהל? (או לחץ דלג)",
            reply_markup=_admin_skip_note_kb(),
        )

    elif state == WAITING_ADDADMIN_NOTE:
        new_admin_uid = _dat(uid).get("new_admin_uid")
        if not new_admin_uid:
            await message.reply("שגיאה – התחל מחדש.", reply_markup=_cancel_admins_kb())
            return
        _clr(uid)
        await add_admin(new_admin_uid, text)
        downgraded = await remove_allowed_user(new_admin_uid)
        kb, admins = await _admins_mgmt_kb()
        msg = f"✅ מנהל `{new_admin_uid}` ({text}) נוסף בהצלחה."
        if downgraded:
            msg += "\n(הוסר כמשתמש מאושר רגיל — עכשיו הרשאותיו מלאות כמנהל)"
        await message.reply(
            f"{msg}\n\n👑 **מנהלים:**" if admins else msg,
            reply_markup=kb,
        )

    else:
        await message.reply(
            "🏠 **פלמה – ניהול אורחים בשער**\n\nבחר פעולה:",
            reply_markup=_main_kb(await _is_king_or_admin(uid), uid == config.OWNER_ID),
        )


# ── ניהול משתמשים – כפתורים (מלך + מנהלים) ─────────────────────

@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^users_mgmt$"))
async def cb_users_mgmt(client: Client, cb: CallbackQuery):
    _clr(cb.from_user.id)
    await cb.answer()
    kb, users = await _users_mgmt_kb()
    text = "👥 **ניהול משתמשים מאושרים:**\nלחץ על שם לפרטים  |  🗑 להסרה" if users else "👥 אין משתמשים מאושרים עדיין."
    await cb.message.edit_text(text, reply_markup=kb)


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^users_add$"))
async def cb_users_add(client: Client, cb: CallbackQuery):
    _set(cb.from_user.id, WAITING_ADDUSER_ID)
    await cb.answer()
    await cb.message.edit_text(
        "➕ **הוספת משתמש מאושר**\n\nשלח את ה-**Telegram ID** של המשתמש:",
        reply_markup=_cancel_users_kb(),
    )


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^users_add_skip$"))
async def cb_users_add_skip(client: Client, cb: CallbackQuery):
    data = _dat(cb.from_user.id)
    new_uid = data.get("new_uid")
    if not new_uid:
        await cb.answer("שגיאה – התחל מחדש", show_alert=True)
        return
    _set(cb.from_user.id, WAITING_ADDUSER_EXP, new_uid=new_uid, note="")
    await cb.answer()
    await cb.message.edit_text("⏱ **תקופת גישה** — בחר:", reply_markup=_expiry_kb())


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^adduser_exp_(none|day|week|month|3mo)$"))
async def cb_adduser_exp(client: Client, cb: CallbackQuery):
    choice = cb.matches[0].group(1)
    expires_at = {
        "none":  None,
        "day":   datetime.now() + timedelta(days=1),
        "week":  datetime.now() + timedelta(weeks=1),
        "month": datetime.now() + timedelta(days=30),
        "3mo":   datetime.now() + timedelta(days=90),
    }[choice]
    data = _dat(cb.from_user.id)
    _set(cb.from_user.id, WAITING_ADDUSER_DAYS,
         new_uid=data.get("new_uid"), note=data.get("note", ""), expires_at=expires_at)
    await cb.answer()
    await cb.message.edit_text("📅 **ימי גישה** — בחר:", reply_markup=_days_kb())


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^adduser_days_(all|sun_thu)$"))
async def cb_adduser_days(client: Client, cb: CallbackQuery):
    choice = cb.matches[0].group(1)
    allowed_days = None if choice == "all" else DAYS_SUN_THU
    data = _dat(cb.from_user.id)
    _set(cb.from_user.id, WAITING_ADDUSER_DAYS,
         new_uid=data.get("new_uid"), note=data.get("note", ""),
         expires_at=data.get("expires_at"), allowed_days=allowed_days)
    await cb.answer()
    await cb.message.edit_text(
        "🚗 **הרשאת מספר רכב:**\nהאם המשתמש יכול להכניס כל מספר, או מספר קבוע בלבד?",
        reply_markup=_car_restriction_kb(),
    )


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^adduser_car_any$"))
async def cb_adduser_car_any(client: Client, cb: CallbackQuery):
    data = _dat(cb.from_user.id)
    _set(cb.from_user.id, WAITING_ADDUSER_DAYS,
         new_uid=data.get("new_uid"), note=data.get("note", ""),
         expires_at=data.get("expires_at"), allowed_days=data.get("allowed_days"),
         fixed_car_number=None)
    await cb.answer()
    await cb.message.edit_text(
        "📋 **הרשאות אנשי קשר:**\nמה המשתמש יכול לעשות?",
        reply_markup=_contacts_perm_kb(),
    )


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^adduser_car_fixed$"))
async def cb_adduser_car_fixed(client: Client, cb: CallbackQuery):
    data = _dat(cb.from_user.id)
    _set(cb.from_user.id, WAITING_ADDUSER_CAR_NUMBER,
         new_uid=data.get("new_uid"), note=data.get("note", ""),
         expires_at=data.get("expires_at"), allowed_days=data.get("allowed_days"))
    await cb.answer()
    await cb.message.edit_text(
        "🚗 הקלד את מספר הרכב הקבוע של המשתמש:",
        reply_markup=_cancel_users_kb(),
    )


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^adduser_contacts_(full|view|none)$"))
async def cb_adduser_contacts(client: Client, cb: CallbackQuery):
    choice = cb.matches[0].group(1)
    can_view = choice in ("full", "view")
    can_add  = choice == "full"
    data = _dat(cb.from_user.id)
    _set(cb.from_user.id, WAITING_ADDUSER_DAILY_LIMIT,
         new_uid=data.get("new_uid"), note=data.get("note", ""),
         expires_at=data.get("expires_at"), allowed_days=data.get("allowed_days"),
         fixed_car_number=data.get("fixed_car_number"),
         can_view_contacts=can_view, can_add_contact=can_add)
    await cb.answer()
    await cb.message.edit_text(
        "🔢 **מגבלת כניסות יומית:**\nכמה פעמים המשתמש יכול להכניס רכב ביום?",
        reply_markup=_daily_limit_kb(),
    )


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^adduser_limit_(none|\d+)$"))
async def cb_adduser_limit(client: Client, cb: CallbackQuery):
    raw = cb.matches[0].group(1)
    daily_limit = None if raw == "none" else int(raw)
    data = _dat(cb.from_user.id)
    _clr(cb.from_user.id)
    await add_allowed_user(
        data["new_uid"], data.get("note", ""),
        expires_at=data.get("expires_at"),
        allowed_days=data.get("allowed_days"),
        fixed_car_number=data.get("fixed_car_number"),
        can_view_contacts=data.get("can_view_contacts", True),
        can_add_contact=data.get("can_add_contact", True),
        daily_limit=daily_limit,
    )
    await cb.answer()
    kb, users = await _users_mgmt_kb()
    note      = data.get("note", "")
    new_uid   = data["new_uid"]
    label     = note if note else f"ID {new_uid}"
    text_head = f"✅ **{label}** (`{new_uid}`) נוסף.\n\n"
    text_body = "👥 **ניהול משתמשים מאושרים:**\nלחץ על שם לפרטים  |  🗑 להסרה" if users else "👥 אין משתמשים מאושרים עדיין."
    await cb.message.edit_text(text_head + text_body, reply_markup=kb)


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^userinfo_(-?\d+)$"))
async def cb_userinfo(client: Client, cb: CallbackQuery):
    _clr(cb.from_user.id)
    edit_uid = int(cb.matches[0].group(1))
    u = await get_user(edit_uid)
    if not u:
        await cb.answer("משתמש לא נמצא", show_alert=True)
        return
    await cb.answer()
    await cb.message.edit_text(_user_info_text(u), reply_markup=_user_edit_kb(edit_uid))


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^edit_exp_(-?\d+)$"))
async def cb_edit_exp(client: Client, cb: CallbackQuery):
    edit_uid = int(cb.matches[0].group(1))
    await cb.answer()
    await cb.message.edit_text("⏱ **תקופת גישה** — בחר:", reply_markup=_edit_exp_kb(edit_uid))


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^edit_days_(-?\d+)$"))
async def cb_edit_days_menu(client: Client, cb: CallbackQuery):
    edit_uid = int(cb.matches[0].group(1))
    await cb.answer()
    await cb.message.edit_text("📅 **ימי גישה** — בחר:", reply_markup=_edit_days_kb(edit_uid))


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^edit_car_(-?\d+)$"))
async def cb_edit_car_menu(client: Client, cb: CallbackQuery):
    edit_uid = int(cb.matches[0].group(1))
    await cb.answer()
    await cb.message.edit_text("🚗 **הרשאת מספר רכב** — בחר:", reply_markup=_edit_car_kb(edit_uid))


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^edit_contacts_(-?\d+)$"))
async def cb_edit_contacts_menu(client: Client, cb: CallbackQuery):
    edit_uid = int(cb.matches[0].group(1))
    await cb.answer()
    await cb.message.edit_text("📋 **הרשאות אנשי קשר** — בחר:", reply_markup=_edit_contacts_kb(edit_uid))


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^edit_limit_(-?\d+)$"))
async def cb_edit_limit_menu(client: Client, cb: CallbackQuery):
    edit_uid = int(cb.matches[0].group(1))
    await cb.answer()
    await cb.message.edit_text("🔢 **מגבלת כניסות יומית** — בחר:", reply_markup=_edit_limit_kb(edit_uid))


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^do_edit_exp_(-?\d+)_(none|day|week|month|3mo)$"))
async def cb_do_edit_exp(client: Client, cb: CallbackQuery):
    edit_uid = int(cb.matches[0].group(1))
    choice = cb.matches[0].group(2)
    expires_at = {
        "none":  None,
        "day":   datetime.now() + timedelta(days=1),
        "week":  datetime.now() + timedelta(weeks=1),
        "month": datetime.now() + timedelta(days=30),
        "3mo":   datetime.now() + timedelta(days=90),
    }[choice]
    u = await get_user(edit_uid)
    if not u:
        await cb.answer("משתמש לא נמצא", show_alert=True)
        return
    await add_allowed_user(
        edit_uid, u.get("note", ""),
        expires_at=expires_at,
        allowed_days=u.get("allowed_days"),
        fixed_car_number=u.get("fixed_car_number"),
        can_view_contacts=bool(u.get("can_view_contacts", 1)),
        can_add_contact=bool(u.get("can_add_contact", 1)),
        daily_limit=u.get("daily_limit"),
    )
    await cb.answer("✅ עודכן")
    await _refresh_userinfo(cb, edit_uid)


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^do_edit_days_(-?\d+)_(all|sun_thu)$"))
async def cb_do_edit_days(client: Client, cb: CallbackQuery):
    edit_uid = int(cb.matches[0].group(1))
    allowed_days = None if cb.matches[0].group(2) == "all" else DAYS_SUN_THU
    u = await get_user(edit_uid)
    if not u:
        await cb.answer("משתמש לא נמצא", show_alert=True)
        return
    await add_allowed_user(
        edit_uid, u.get("note", ""),
        expires_at=datetime.fromisoformat(u["expires_at"]) if u.get("expires_at") else None,
        allowed_days=allowed_days,
        fixed_car_number=u.get("fixed_car_number"),
        can_view_contacts=bool(u.get("can_view_contacts", 1)),
        can_add_contact=bool(u.get("can_add_contact", 1)),
        daily_limit=u.get("daily_limit"),
    )
    await cb.answer("✅ עודכן")
    await _refresh_userinfo(cb, edit_uid)


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^do_edit_car_(-?\d+)_any$"))
async def cb_do_edit_car_any(client: Client, cb: CallbackQuery):
    edit_uid = int(cb.matches[0].group(1))
    u = await get_user(edit_uid)
    if not u:
        await cb.answer("משתמש לא נמצא", show_alert=True)
        return
    await add_allowed_user(
        edit_uid, u.get("note", ""),
        expires_at=datetime.fromisoformat(u["expires_at"]) if u.get("expires_at") else None,
        allowed_days=u.get("allowed_days"),
        fixed_car_number=None,
        can_view_contacts=bool(u.get("can_view_contacts", 1)),
        can_add_contact=bool(u.get("can_add_contact", 1)),
        daily_limit=u.get("daily_limit"),
    )
    await cb.answer("✅ עודכן")
    await _refresh_userinfo(cb, edit_uid)


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^do_edit_car_(-?\d+)_fixed$"))
async def cb_do_edit_car_fixed(client: Client, cb: CallbackQuery):
    edit_uid = int(cb.matches[0].group(1))
    _set(cb.from_user.id, EDITING_CAR_NUMBER, edit_uid=edit_uid)
    await cb.answer()
    await cb.message.edit_text(
        "🚗 הקלד את מספר הרכב הקבוע החדש:",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌  ביטול", callback_data=f"userinfo_{edit_uid}"),
        ]]),
    )


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^do_edit_contacts_(-?\d+)_(full|view|none)$"))
async def cb_do_edit_contacts(client: Client, cb: CallbackQuery):
    edit_uid = int(cb.matches[0].group(1))
    choice   = cb.matches[0].group(2)
    can_view = choice in ("full", "view")
    can_add  = choice == "full"
    u = await get_user(edit_uid)
    if not u:
        await cb.answer("משתמש לא נמצא", show_alert=True)
        return
    await add_allowed_user(
        edit_uid, u.get("note", ""),
        expires_at=datetime.fromisoformat(u["expires_at"]) if u.get("expires_at") else None,
        allowed_days=u.get("allowed_days"),
        fixed_car_number=u.get("fixed_car_number"),
        can_view_contacts=can_view,
        can_add_contact=can_add,
        daily_limit=u.get("daily_limit"),
    )
    await cb.answer("✅ עודכן")
    await _refresh_userinfo(cb, edit_uid)


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^do_edit_limit_(-?\d+)_(none|\d+)$"))
async def cb_do_edit_limit(client: Client, cb: CallbackQuery):
    edit_uid    = int(cb.matches[0].group(1))
    raw         = cb.matches[0].group(2)
    daily_limit = None if raw == "none" else int(raw)
    u = await get_user(edit_uid)
    if not u:
        await cb.answer("משתמש לא נמצא", show_alert=True)
        return
    await add_allowed_user(
        edit_uid, u.get("note", ""),
        expires_at=datetime.fromisoformat(u["expires_at"]) if u.get("expires_at") else None,
        allowed_days=u.get("allowed_days"),
        fixed_car_number=u.get("fixed_car_number"),
        can_view_contacts=bool(u.get("can_view_contacts", 1)),
        can_add_contact=bool(u.get("can_add_contact", 1)),
        daily_limit=daily_limit,
    )
    await cb.answer("✅ עודכן")
    await _refresh_userinfo(cb, edit_uid)


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^resetlimit_(-?\d+)$"))
async def cb_resetlimit(client: Client, cb: CallbackQuery):
    uid_to_reset = int(cb.matches[0].group(1))
    await reset_user_daily_count(uid_to_reset)
    await cb.answer("🔄 הספירה אופסה להיום", show_alert=False)
    kb, users = await _users_mgmt_kb()
    text = "👥 **ניהול משתמשים מאושרים:**\nלחץ על שם לפרטים  |  🔄 אפס ספירה  |  🗑 להסרה" if users else "👥 אין משתמשים מאושרים עדיין."
    await cb.message.edit_text(text, reply_markup=kb)


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^delusr_(-?\d+)$"))
async def cb_delusr(client: Client, cb: CallbackQuery):
    uid_to_remove = int(cb.matches[0].group(1))
    await remove_allowed_user(uid_to_remove)
    await cb.answer("✅ הוסר")
    kb, users = await _users_mgmt_kb()
    text = "👥 **ניהול משתמשים מאושרים:**\nלחץ על שם לפרטים  |  🗑 להסרה" if users else "👥 אין משתמשים מאושרים עדיין."
    await cb.message.edit_text(text, reply_markup=kb)


# ── ניהול משתמשים – פקודות טקסט (מלך + מנהלים) ────────────────

@Client.on_message(filters.command("adduser") & _king_or_admin_msg)
async def cmd_adduser(client: Client, message: Message):
    parts = message.text.split(maxsplit=2)
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await message.reply("שימוש: `/adduser <user_id> [שם]`\n\nדוגמה: `/adduser 123456789 דני`")
        return
    user_id = int(parts[1])
    note = parts[2] if len(parts) > 2 else ""
    if user_id == config.OWNER_ID:
        await message.reply("❌ הבעלים כבר מורשה.")
        return
    if await is_admin(user_id):
        await message.reply("❌ המשתמש כבר מנהל — הרשאותיו כבר מלאות.")
        return
    await add_allowed_user(user_id, note)
    label = f" ({note})" if note else ""
    await message.reply(f"✅ משתמש `{user_id}`{label} נוסף בהצלחה.")


@Client.on_message(filters.command("removeuser") & _king_or_admin_msg)
async def cmd_removeuser(client: Client, message: Message):
    parts = message.text.split()
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await message.reply("שימוש: `/removeuser <user_id>`")
        return
    user_id = int(parts[1])
    removed = await remove_allowed_user(user_id)
    if removed:
        await message.reply(f"✅ משתמש `{user_id}` הוסר.")
    else:
        await message.reply(f"❌ משתמש `{user_id}` לא נמצא ברשימה.")


@Client.on_message(filters.command("users") & _king_or_admin_msg)
async def cmd_users(client: Client, message: Message):
    users = await list_allowed_users()
    if not users:
        await message.reply("📋 אין משתמשים מאושרים כרגע.")
        return
    lines = ["📋 **משתמשים מאושרים:**\n"]
    for u in users:
        label    = f" — {u['note']}" if u.get("note") else ""
        expiry   = _fmt_expiry(u.get("expires_at"))
        days     = _fmt_days(u.get("allowed_days"))
        fixed    = f"  |  🚗 {u['fixed_car_number']}" if u.get("fixed_car_number") else ""
        lines.append(f"• `{u['user_id']}`{label}  |  {expiry}  |  {days}{fixed}")
    await message.reply("\n".join(lines))


# ── ניהול מנהלים – כפתורים (מלך בלבד) ────────────────────────

@Client.on_callback_query(_king_only_cb & filters.regex(r"^admins_mgmt$"))
async def cb_admins_mgmt(client: Client, cb: CallbackQuery):
    _clr(cb.from_user.id)
    await cb.answer()
    kb, admins = await _admins_mgmt_kb()
    text = "👑 **מנהלים:**\nלחץ 🗑 להסרת הרשאת מנהל" if admins else "👑 אין מנהלים נוספים עדיין."
    await cb.message.edit_text(text, reply_markup=kb)


@Client.on_callback_query(_king_only_cb & filters.regex(r"^admins_add$"))
async def cb_admins_add(client: Client, cb: CallbackQuery):
    _set(cb.from_user.id, WAITING_ADDADMIN_ID)
    await cb.answer()
    await cb.message.edit_text(
        "➕ **הוספת מנהל**\n\nשלח את ה-**Telegram ID** של המנהל:",
        reply_markup=_cancel_admins_kb(),
    )


@Client.on_callback_query(_king_only_cb & filters.regex(r"^admins_add_skip$"))
async def cb_admins_add_skip(client: Client, cb: CallbackQuery):
    data = _dat(cb.from_user.id)
    new_admin_uid = data.get("new_admin_uid")
    if not new_admin_uid:
        await cb.answer("שגיאה – התחל מחדש", show_alert=True)
        return
    _clr(cb.from_user.id)
    await add_admin(new_admin_uid, "")
    downgraded = await remove_allowed_user(new_admin_uid)
    await cb.answer()
    kb, admins = await _admins_mgmt_kb()
    msg = f"✅ מנהל `{new_admin_uid}` נוסף בהצלחה."
    if downgraded:
        msg += "\n(הוסר כמשתמש מאושר רגיל — עכשיו הרשאותיו מלאות כמנהל)"
    await cb.message.edit_text(msg, reply_markup=kb)


@Client.on_callback_query(_king_only_cb & filters.regex(r"^admininfo_(-?\d+)$"))
async def cb_admininfo(client: Client, cb: CallbackQuery):
    admin_uid = int(cb.matches[0].group(1))
    a = await get_admin(admin_uid)
    label = a.get("note") if a and a.get("note") else f"ID {admin_uid}"
    await cb.answer(f"👑 {label}\nID: {admin_uid}", show_alert=True)


def _delete_admin_session(admin_uid: int) -> None:
    (SESSIONS_DIR / f"{admin_uid}.session").unlink(missing_ok=True)


@Client.on_callback_query(_king_only_cb & filters.regex(r"^deladmin_(-?\d+)$"))
async def cb_deladmin(client: Client, cb: CallbackQuery):
    admin_uid = int(cb.matches[0].group(1))
    await remove_admin(admin_uid)
    _delete_admin_session(admin_uid)
    await cb.answer("✅ הוסר")
    kb, admins = await _admins_mgmt_kb()
    text = "👑 **מנהלים:**\nלחץ 🗑 להסרת הרשאת מנהל" if admins else "👑 אין מנהלים נוספים עדיין."
    await cb.message.edit_text(text, reply_markup=kb)


# ── ניהול מנהלים – פקודות טקסט (מלך בלבד) ────────────────────

@Client.on_message(filters.command("addadmin") & _king_only_msg)
async def cmd_addadmin(client: Client, message: Message):
    parts = message.text.split(maxsplit=2)
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await message.reply("שימוש: `/addadmin <user_id> [שם]`\n\nדוגמה: `/addadmin 123456789 דני`")
        return
    user_id = int(parts[1])
    note = parts[2] if len(parts) > 2 else ""
    if user_id == config.OWNER_ID:
        await message.reply("❌ המלך כבר בעל כל ההרשאות.")
        return
    if await is_admin(user_id):
        await message.reply("❌ המשתמש כבר מנהל.")
        return
    await add_admin(user_id, note)
    downgraded = await remove_allowed_user(user_id)
    label = f" ({note})" if note else ""
    msg = f"✅ מנהל `{user_id}`{label} נוסף בהצלחה."
    if downgraded:
        msg += "\n(הוסר כמשתמש מאושר רגיל — עכשיו הרשאותיו מלאות כמנהל)"
    await message.reply(msg)


@Client.on_message(filters.command("removeadmin") & _king_only_msg)
async def cmd_removeadmin(client: Client, message: Message):
    parts = message.text.split()
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await message.reply("שימוש: `/removeadmin <user_id>`")
        return
    admin_uid = int(parts[1])
    removed = await remove_admin(admin_uid)
    _delete_admin_session(admin_uid)
    if removed:
        await message.reply(f"✅ מנהל `{admin_uid}` הוסר.")
    else:
        await message.reply(f"❌ מנהל `{admin_uid}` לא נמצא ברשימה.")


@Client.on_message(filters.command("admins") & _king_only_msg)
async def cmd_admins(client: Client, message: Message):
    admins = await list_admins()
    if not admins:
        await message.reply("👑 אין מנהלים נוספים כרגע.")
        return
    lines = ["👑 **מנהלים:**\n"]
    for a in admins:
        label = f" — {a['note']}" if a.get("note") else ""
        lines.append(f"• `{a['user_id']}`{label}")
    await message.reply("\n".join(lines))


# ── היסטוריית כניסות ──────────────────────────────────────────
@Client.on_callback_query(_authorized & filters.regex(r"^history$"))
async def cb_history(client: Client, cb: CallbackQuery):
    await cb.answer()
    entries = await get_run_log(limit=10)
    if not entries:
        await cb.message.edit_text("📜 אין כניסות עדיין.", reply_markup=_back_kb())
        return
    lines = ["📜 **10 הכניסות האחרונות:**\n"]
    for e in entries:
        lines.append(_fmt_log_entry(e))
    await cb.message.edit_text("\n".join(lines), reply_markup=_back_kb())


# ── עריכת שם משתמש ────────────────────────────────────────────
@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^edit_note_(-?\d+)$"))
async def cb_edit_note(client: Client, cb: CallbackQuery):
    edit_uid = int(cb.matches[0].group(1))
    _set(cb.from_user.id, EDITING_USER_NOTE, edit_uid=edit_uid)
    await cb.answer()
    await cb.message.edit_text(
        "✏️ הקלד את השם החדש של המשתמש:",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌  ביטול", callback_data=f"userinfo_{edit_uid}"),
        ]]),
    )


# ── עריכת איש קשר ─────────────────────────────────────────────
@Client.on_callback_query(_authorized & filters.regex(r"^editc_(\d+)$"))
async def cb_editc(client: Client, cb: CallbackQuery):
    cid = int(cb.matches[0].group(1))
    uid = cb.from_user.id
    if not await _is_king_or_admin(uid):
        user = await get_user(uid)
        if user and not user.get("can_add_contact", 1):
            await cb.answer("🚫 אין לך הרשאה לערוך אנשי קשר", show_alert=True)
            return
    await cb.answer()
    c = await get_saved_number(cid)
    if not c:
        await cb.answer("איש הקשר לא נמצא", show_alert=True)
        return
    await cb.message.edit_text(
        f"✏️ **עריכת {c['name']}** (רכב {c['car_number']})\n\nמה תרצה לשנות?",
        reply_markup=_contact_edit_kb(cid),
    )


@Client.on_callback_query(_authorized & filters.regex(r"^editc_name_(\d+)$"))
async def cb_editc_name(client: Client, cb: CallbackQuery):
    cid = int(cb.matches[0].group(1))
    uid = cb.from_user.id
    if not await _is_king_or_admin(uid):
        user = await get_user(uid)
        if user and not user.get("can_add_contact", 1):
            await cb.answer("🚫 אין לך הרשאה לערוך אנשי קשר", show_alert=True)
            return
    _set(uid, EDITING_CONTACT_NAME, cid=cid)
    await cb.answer()
    await cb.message.edit_text(
        "✏️ הקלד את השם החדש:",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌  ביטול", callback_data="contacts"),
        ]]),
    )


@Client.on_callback_query(_authorized & filters.regex(r"^editc_car_(\d+)$"))
async def cb_editc_car(client: Client, cb: CallbackQuery):
    cid = int(cb.matches[0].group(1))
    uid = cb.from_user.id
    if not await _is_king_or_admin(uid):
        user = await get_user(uid)
        if user and not user.get("can_add_contact", 1):
            await cb.answer("🚫 אין לך הרשאה לערוך אנשי קשר", show_alert=True)
            return
    _set(uid, EDITING_CONTACT_CAR, cid=cid)
    await cb.answer()
    await cb.message.edit_text(
        "✏️ הקלד את מספר הרכב החדש (6–8 ספרות):",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌  ביטול", callback_data="contacts"),
        ]]),
    )


# ── סטטיסטיקות ────────────────────────────────────────────────
def _stats_text(s: dict) -> str:
    lines = [
        "📊 **סטטיסטיקות פלמה:**\n",
        f"🕐 היום: {s['today']} כניסות",
        f"📅 השבוע: {s['week']} כניסות",
        f"📈 סה\"כ: {s['total']} כניסות",
    ]
    if s["top"]:
        lines.append("\n🏆 **הכי פעילים:**")
        for i, t in enumerate(s["top"], 1):
            label = t["note"] if t.get("note") else f"ID {t['user_id']}"
            lines.append(f"{i}. {label} — {t['cnt']} כניסות")
    return "\n".join(lines)


@Client.on_callback_query(_king_or_admin_cb & filters.regex(r"^stats$"))
async def cb_stats(client: Client, cb: CallbackQuery):
    await cb.answer()
    s = await get_stats()
    await cb.message.edit_text(_stats_text(s), reply_markup=_back_kb())


@Client.on_message(filters.command("stats") & _king_or_admin_msg)
async def cmd_stats(client: Client, message: Message):
    s = await get_stats()
    await message.reply(_stats_text(s))
