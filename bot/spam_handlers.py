"""Анализ и модерация текстов подтверждённых участников."""

import logging

from aiogram import F, Router
from aiogram.types import Message

from bot.spam_filter import SpamFilter
from bot.verification import Verification
from bot.config import Settings
from bot.spam_actions import SpamActions

logger = logging.getLogger(__name__)


def create_spam_router(verification: Verification, detector: SpamFilter, settings: Settings | None = None) -> Router:
    router = Router(name="spam_analysis")
    actions = SpamActions(settings or Settings(bot_token=""))

    @router.message(F.text, F.chat.type.in_({"group", "supergroup"}))
    async def analyze(message: Message):
        if not message.from_user or message.sender_chat or message.from_user.is_bot:
            return
        # Служебные команды уже обработаны предыдущими роутерами.
        # Остальной текст, включая неизвестные команды, проверяется как обычно.
        if (message.chat.id, message.from_user.id) not in verification.verified:
            return
        decision = await detector.classify(message.text)
        if decision.keywords:
            logger.info(
                "Оценка сообщения: chat_id=%s user_id=%s message_id=%s thread_id=%s spam=%s source=%s",
                message.chat.id, message.from_user.id, message.message_id,
                message.message_thread_id, decision.is_spam, decision.source,
            )
        # Пока ожидали модель, участник мог выйти; старое решение тогда не применяется.
        if (message.chat.id, message.from_user.id) in verification.verified:
            await actions.apply(message.bot, message, decision)

    return router
