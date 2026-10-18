import sys
from telethon import TelegramClient
import config

if len(sys.argv) != 2:
    print("שימוש: python create_admin_session.py <telegram_user_id>")
    sys.exit(1)

user_id = sys.argv[1]
session_path = f"sessions/{user_id}"

client = TelegramClient(session_path, config.API_ID, config.API_HASH)


async def main():
    await client.start()  # יבקש טלפון, קוד, וסיסמת 2FA אם יש — אינטראקטיבי בטרמינל
    me = await client.get_me()
    print(f"Logged in as: {me.first_name} (id={me.id})")
    if str(me.id) != str(user_id):
        print(f"⚠️  אזהרה: המשתמש שהתחבר (id={me.id}) שונה מה-user_id שציינת ({user_id})!")
    else:
        print(f"✅ session נוצר: sessions/{user_id}.session")


with client:
    client.loop.run_until_complete(main())
