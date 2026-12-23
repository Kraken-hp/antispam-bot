"""Действия по результату фильтра и журнал с фактическим результатом."""

import asyncio
import json
import logging
from collections import OrderedDict
from dataclasses import dataclass
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message, ReplyParameters

from bot.config import Settings
from bot.topics import sendable_topic
from bot.spam_filter import SpamDecision

logger = logging.getLogger(__name__)


def message_link(message: Message) -> str | None:
    if message.chat.username:
        return f"https://t.me/{message.chat.username}/{message.message_id}"
    chat_id = str(message.chat.id)
    if message.chat.type == "supergroup" and chat_id.startswith("-100"):
        return f"https://t.me/c/{chat_id[4:]}/{message.message_id}"
    return None


@dataclass
class ActionState:
    deleted: bool = False
    banned: bool = False
    notified: bool = False


class SpamActions:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.states: OrderedDict[tuple[int, int], ActionState] = OrderedDict()
        self.locks: dict[int, asyncio.Lock] = {}

    def audit(self, message: Message, decision: SpamDecision, status: str, state: ActionState):
        logger.info("spam_action %s", json.dumps({
            "chat_id": message.chat.id,
            "user_id": message.from_user.id if message.from_user else None,
            "message_id": message.message_id,
            "thread_id": message.message_thread_id,
            "text": message.text,
            "mode": self.settings.action_mode,
            "source": decision.source,
            "keywords": decision.keywords,
            "status": status,
            "deleted": state.deleted, "banned": state.banned, "notified": state.notified,
        }, ensure_ascii=False))

    async def apply(self, bot: Bot, message: Message, decision: SpamDecision) -> str:
        if not decision.is_spam:
            return "clean"
        if not message.from_user or message.from_user.is_bot or message.sender_chat:
            return "unsupported_sender"
        if message.chat.type not in {"group", "supergroup"}:
            return "unsupported_chat"
        if self.settings.test_chat_id is not None and message.chat.id != self.settings.test_chat_id:
            return "outside_allowed_chat"

        async with self.locks.setdefault(message.chat.id, asyncio.Lock()):
            key = (message.chat.id, message.message_id)
            state = self.states.setdefault(key, ActionState())
            self.states.move_to_end(key)
            while len(self.states) > 2048:
                self.states.popitem(last=False)
            mode = self.settings.action_mode
            if (mode == "notify_admin" and state.notified) or (mode == "delete" and state.deleted and state.banned):
                self.audit(message, decision, "duplicate", state)
                return "duplicate"
            if mode == "notify_admin":
                status = await self.notify(bot, message, state)
            elif mode == "delete":
                status = await self.delete_and_ban(bot, message, state)
            else:
                status = "invalid_mode"
            self.audit(message, decision, status, state)
            return status

    async def notify(self, bot: Bot, message: Message, state: ActionState) -> str:
        admin_id = self.settings.admin_user_id
        if admin_id is None:
            return "missing_admin"
        try:
            admin = await bot.get_chat_member(message.chat.id, admin_id)
            if admin.status not in {"administrator", "creator"}:
                return "configured_user_is_not_admin"
            sender = escape(message.from_user.full_name)
            link = message_link(message)
            location = f'<a href="{escape(link, quote=True)}">Сообщение</a>' if link else "Ссылка недоступна для обычной группы; сообщение указано в ответе."
            await bot.send_message(
                message.chat.id,
                f'<a href="tg://user?id={admin_id}">Администратор</a>, обнаружен спам от '
                f'<a href="tg://user?id={message.from_user.id}">{sender}</a>.\n{location}',
                parse_mode="HTML",
                message_thread_id=sendable_topic(message.chat, message.message_thread_id) if message.is_topic_message else None,
                reply_parameters=ReplyParameters(message_id=message.message_id, allow_sending_without_reply=True),
            )
            state.notified = True
            return "notified"
        except TelegramAPIError as error:
            logger.warning("Не удалось уведомить администратора: %s", type(error).__name__)
            return "notify_error"

    async def delete_and_ban(self, bot: Bot, message: Message, state: ActionState) -> str:
        try:
            member = await bot.get_chat_member(message.chat.id, message.from_user.id)
        except TelegramAPIError as error:
            logger.warning("Не удалось проверить статус участника: %s", type(error).__name__)
            return "member_check_error"
        if member.status in {"administrator", "creator"}:
            return "protected_admin"
        if member.status == "kicked":
            state.banned = True
        if not state.deleted:
            try:
                await bot.delete_message(message.chat.id, message.message_id)
                state.deleted = True
            except TelegramAPIError as error:
                logger.warning("Спам-сообщение не удалено: %s", type(error).__name__)
        if not state.banned:
            try:
                await bot.ban_chat_member(message.chat.id, message.from_user.id)
                state.banned = True
            except TelegramAPIError as error:
                logger.warning("Участник не заблокирован: %s", type(error).__name__)
        # Автоматического unban за спам нет, в отличие от неподтверждения.
        return "deleted_and_banned" if state.deleted and state.banned else "partial_failure"
