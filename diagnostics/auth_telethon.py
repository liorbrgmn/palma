"""
One-time auth helper using Telethon.
After successful auth, exports a string session for conversion to Pyrogram.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config

from telethon.sync import TelegramClient
from telethon.sessions import StringSession

with TelegramClient(StringSession(), config.API_ID, config.API_HASH) as client:
    me = client.get_me()
    print(f"\n[+] Logged in as: {me.first_name} (id={me.id})")
    session_string = client.session.save()
    print(f"\n[+] Telethon string session:\n{session_string}\n")
    print("Copy the string above — we'll use it to create the Pyrogram session.")
