"""Отправка в форумные темы с учётом общей темы Telegram."""
from aiogram.types import Chat, Message


def sendable_topic(chat: Chat, thread_id: int | None) -> int | None:
    # В ссылках общая тема форума имеет ID=1, но sendMessage принимает её без ID.
    if chat.type == 'supergroup' and chat.is_forum and thread_id == 1:
        return None
    return thread_id


async def answer_in_topic(message: Message, text: str):
    request = message.answer(text)
    request.message_thread_id = sendable_topic(message.chat, request.message_thread_id)
    return await request
