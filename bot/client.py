from pyrogram import Client
import config


def create_client() -> Client:
    return Client(
        name=config.SESSION_NAME,
        api_id=config.API_ID,
        api_hash=config.API_HASH,
        bot_token=config.BOT_TOKEN,
        plugins={"root": "bot/plugins"},
    )
