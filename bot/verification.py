"""Подтверждение участников, таймер удаления и восстановление проверок."""

import asyncio
import logging
import secrets
from dataclasses import dataclass, asdict
from time import time as now
from pathlib import Path
from contextlib import suppress

from bot.verification_store import VerificationStore

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.chat_member_updated import ChatMemberUpdatedFilter, IS_MEMBER, IS_NOT_MEMBER
from aiogram.types import CallbackQuery, Chat, ChatMemberUpdated, InlineKeyboardButton, InlineKeyboardMarkup, Message, User

from bot.config import VERIFY_TIMEOUT_SECONDS
from bot.topics import sendable_topic, answer_in_topic

logger = logging.getLogger(__name__)


@dataclass
class Pending:
    message_id: int
    thread_id: int | None
    nonce: str
    deadline: float
    phase: str = "pending"
    chat_type: str | None = None


class Verification:
    def __init__(self, store_path: Path | None = None, allowed_chat_id: int | None = None, *, forum_thread_id: int | None = None):
        self.pending: dict[tuple[int, int], Pending] = {}
        self.verified: set[tuple[int, int]] = set()
        self.locks: dict[int, asyncio.Lock] = {}
        self.store = VerificationStore(store_path) if store_path else None
        self.allowed_chat_id = allowed_chat_id
        self.forum_thread_id = forum_thread_id
        self.worker = None
        self.retry_after = {}
        if self.store:
            for chat, user, payload in self.store.load():
                key = (chat, user)
                if payload.get("verified"):
                    self.verified.add(key)
                else:
                    self.pending[key] = Pending(**payload)

    def persist(self, key):
        if self.store:
            if key in self.pending:
                self.store.save(key, asdict(self.pending[key]))
            elif key in self.verified:
                self.store.save(key, {"verified": True})
            else:
                self.store.remove(key)

    async def start(self, bot: Bot):
        async def loop():
            while True:
                await self.expire_due(bot)
                await asyncio.sleep(1)
        self.worker = asyncio.create_task(loop())

    async def stop(self):
        if self.worker:
            self.worker.cancel()
            with suppress(asyncio.CancelledError):
                await self.worker
        if self.store:
            self.store.close()

    async def expire_due(self, bot: Bot):
        for key in list(self.pending):
            chat_id, user_id = key
            if self.allowed_chat_id is not None and chat_id != self.allowed_chat_id:
                continue
            async with self.lock(chat_id):
                item = self.pending.get(key)
                if not item or (item.phase == "pending" and now() < item.deadline) or now() < self.retry_after.get(key, 0):
                    continue
                try:
                    if item.chat_type is None:
                        item.chat_type = (await bot.get_chat(chat_id)).type
                        self.persist(key)
                    if item.phase == "pending":
                        member = await bot.get_chat_member(chat_id, user_id)
                        if member.status in {"administrator", "creator", "left", "kicked"}:
                            self.pending.pop(key)
                            self.persist(key)
                            continue
                        await bot.ban_chat_member(chat_id, user_id)
                        item.phase = "unban"
                        self.persist(key)
                    # Обычная группа удаляет участника со статусом left;
                    # unbanChatMember Telegram поддерживает только для супергрупп.
                    if item.chat_type != "group":
                        await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
                        member = await bot.get_chat_member(chat_id, user_id)
                        if member.status == "kicked":
                            self.retry_after[key] = now() + 30
                            logger.warning("После разблокировки участник всё ещё заблокирован: chat_id=%s user_id=%s; повтор через 30 секунд", *key)
                            continue
                except TelegramAPIError as error:
                    self.retry_after[key] = now() + 30
                    logger.warning("Ошибка удаления участника: chat_id=%s user_id=%s phase=%s error=%s; повтор через 30 секунд", *key, item.phase, type(error).__name__)
                    continue
                self.pending.pop(key)
                self.retry_after.pop(key, None)
                self.persist(key)
                try:
                    await bot.delete_message(chat_id, item.message_id)
                except TelegramAPIError as error:
                    logger.warning("Не удалено сообщение истёкшей проверки: error=%s", type(error).__name__)
                logger.info("Участник удалён без постоянной блокировки: chat_id=%s user_id=%s", *key)

    def lock(self, chat_id: int) -> asyncio.Lock:
        return self.locks.setdefault(chat_id, asyncio.Lock())

    async def begin(self, bot: Bot, chat: Chat, user: User, thread_id: int | None = None):
        if user.is_bot or chat.type not in {"group", "supergroup"}:
            return
        key = (chat.id, user.id)
        async with self.lock(chat.id):
            previous = self.pending.get(key)
            # Новое вступление подтверждает возврат даже между попытками unban.
            if previous and previous.phase == "unban":
                try:
                    await bot.delete_message(chat.id, previous.message_id)
                except TelegramAPIError as error:
                    logger.warning("Не удалено сообщение предыдущей проверки: error=%s", type(error).__name__)
                self.pending.pop(key)
                self.retry_after.pop(key, None)
                self.persist(key)
            if key in self.pending or key in self.verified:
                return
            if chat.is_forum and thread_id is None and chat.id == self.allowed_chat_id:
                thread_id = self.forum_thread_id
            if chat.is_forum and thread_id is None:
                logger.warning("Не определён топик при вступлении: chat_id=%s user_id=%s. Проверка не отправлена.", *key)
                return
            nonce = secrets.token_hex(8)
            sent = await bot.send_message(
                chat.id,
                f"{user.full_name}, подтвердите, что вы не бот: нажмите «Я человек» "
                "или напишите /verify. У вас 3 минуты на подтверждение. "
                "Иначе вы будете удалены из группы.",
                message_thread_id=sendable_topic(chat, thread_id) if chat.is_forum else None,
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="Я человек", callback_data=f"verify:{user.id}:{nonce}")
                ]]),
            )
            self.pending[key] = Pending(sent.message_id, thread_id, nonce, now() + VERIFY_TIMEOUT_SECONDS, chat_type=chat.type)
            self.persist(key)
            logger.info("Проверка отправлена: chat_id=%s user_id=%s thread_id=%s", *key, thread_id)

    async def confirm(self, bot: Bot, chat_id: int, user_id: int, *, nonce: str | None = None, message_id: int | None = None) -> str:
        key = (chat_id, user_id)
        async with self.lock(chat_id):
            item = self.pending.get(key)
            if item is None:
                return "Вы уже подтверждены." if key in self.verified else "Для вас нет активной проверки."
            if nonce is not None and (nonce != item.nonce or message_id != item.message_id):
                return "Эта кнопка устарела. Используйте новое сообщение проверки."
            if item.phase != "pending" or now() >= item.deadline:
                return "Время подтверждения истекло."
            self.pending.pop(key)
            self.verified.add(key)
            self.persist(key)
            try:
                await bot.delete_message(chat_id, item.message_id)
            except TelegramAPIError as error:
                logger.warning("Участник подтверждён, но сообщение не удалено: chat_id=%s user_id=%s error=%s", *key, type(error).__name__)
            logger.info("Участник подтверждён: chat_id=%s user_id=%s", *key)
            return "Спасибо, вы верифицированы."

    async def leave(self, chat_id: int, user_id: int):
        async with self.lock(chat_id):
            key = (chat_id, user_id)
            item = self.pending.get(key)
            if item and item.phase == "unban":
                return
            self.pending.pop(key, None)
            self.verified.discard(key)
            self.persist(key)


def create_verification_router(service: Verification | None = None) -> Router:
    service = service if service is not None else Verification()
    router = Router(name="verification")
    router.startup.register(service.start)
    router.shutdown.register(service.stop)

    @router.message(F.new_chat_members)
    async def joined_message(message: Message, bot: Bot):
        for user in message.new_chat_members:
            try:
                await service.begin(bot, message.chat, user, message.message_thread_id)
            except TelegramAPIError as error:
                logger.warning("Не удалось отправить проверку: chat_id=%s user_id=%s error=%s", message.chat.id, user.id, type(error).__name__)

    @router.chat_member(ChatMemberUpdatedFilter(IS_NOT_MEMBER >> IS_MEMBER))
    async def joined_event(event: ChatMemberUpdated, bot: Bot):
        await service.begin(bot, event.chat, event.new_chat_member.user)

    @router.chat_member(ChatMemberUpdatedFilter(IS_MEMBER >> IS_NOT_MEMBER))
    async def left_event(event: ChatMemberUpdated):
        await service.leave(event.chat.id, event.new_chat_member.user.id)

    @router.message(F.left_chat_member)
    async def left_message(message: Message):
        await service.leave(message.chat.id, message.left_chat_member.id)

    @router.message(Command("verify"))
    async def verify_command(message: Message, bot: Bot):
        if message.chat.type not in {"group", "supergroup"} or message.from_user is None or message.sender_chat:
            await answer_in_topic(message, "Подтверждение доступно участнику в группе, где он получил проверку.")
            return
        result = await service.confirm(bot, message.chat.id, message.from_user.id)
        await answer_in_topic(message, result)

    @router.callback_query(F.data.startswith("verify:"))
    async def verify_button(callback: CallbackQuery, bot: Bot):
        try:
            _, target, nonce = callback.data.split(":")
            target_id = int(target)
        except (ValueError, TypeError):
            await callback.answer("Некорректная кнопка.", show_alert=True)
            return
        if callback.from_user.id != target_id:
            await callback.answer("Эта кнопка предназначена другому участнику.", show_alert=True)
            return
        if not isinstance(callback.message, Message):
            await callback.answer("Сообщение проверки недоступно.", show_alert=True)
            return
        result = await service.confirm(bot, callback.message.chat.id, target_id, nonce=nonce, message_id=callback.message.message_id)
        await callback.answer(result, show_alert=True)

    return router
