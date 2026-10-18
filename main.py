import asyncio
from pyrogram import idle
from web.database import init_db
from bot.client import create_client
from bot.scheduler import start_scheduler


async def _main() -> None:
    await init_db()
    client = create_client()
    await client.start()
    start_scheduler(client)
    await idle()
    await client.stop()


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
