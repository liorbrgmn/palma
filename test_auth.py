from telethon import TelegramClient
import config

client = TelegramClient('session_name', config.API_ID, config.API_HASH)

async def main():
    await client.start()
    print("Successfully connected!")
    me = await client.get_me()
    print(f"Logged in as: {me.first_name}")

with client:
    client.loop.run_until_complete(main())
