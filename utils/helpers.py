from pyrogram.types import Message


async def reply_or_edit(message: Message, text: str) -> None:
    """Edit the triggering message if sent by self, otherwise reply."""
    if message.from_user and message.from_user.is_self:
        await message.edit(text)
    else:
        await message.reply(text)
