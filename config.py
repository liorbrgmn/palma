import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
KIBBUTZ_BOT_USERNAME = os.environ["KIBBUTZ_BOT_USERNAME"]
BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
SESSION_NAME = "palma_bot"
