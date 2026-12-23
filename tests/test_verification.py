import asyncio
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import DeleteMessage, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from bot.verification import Verification, create_verification_router

TOKEN = "123456789:TEST_TOKEN_FOR_OFFLINE_CHECKS_ONLY"


class VerificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = Verification()
        self.bot = AsyncMock()
        self.bot.send_message.return_value.message_id = 10
        self.chat = Chat(id=-1001234567890, type="supergroup")
        self.user = User(id=42, is_bot=False, first_name="Тест")

    async def test_confirmation_removes_prompt_and_pending(self):
        await self.service.begin(self.bot, self.chat, self.user)
        self.assertIn("У вас 3 минуты на подтверждение. Иначе вы будете удалены из группы.", self.bot.send_message.await_args.args[1])
        result = await self.service.confirm(self.bot, self.chat.id, self.user.id)
        self.assertIn("Спасибо", result)
        self.assertNotIn((self.chat.id, 42), self.service.pending)
        self.bot.delete_message.assert_awaited_once_with(self.chat.id, 10)
        self.assertIn("уже", await self.service.confirm(self.bot, self.chat.id, 42))

    async def test_duplicate_events_do_not_send_two_prompts(self):
        await asyncio.gather(*(self.service.begin(self.bot, self.chat, self.user) for _ in range(2)))
        self.bot.send_message.assert_awaited_once()

    async def test_failed_send_does_not_start_pending(self):
        self.bot.send_message.side_effect = TelegramBadRequest(method=SendMessage(chat_id=self.chat.id, text="test"), message="no rights")
        with self.assertRaises(TelegramBadRequest):
            await self.service.begin(self.bot, self.chat, self.user)
        self.assertFalse(self.service.pending)

    async def test_deadline_is_created_after_send_and_late_confirmation_rejected(self):
        with patch("bot.verification.now", return_value=200):
            await self.service.begin(self.bot, self.chat, self.user)
        self.assertEqual(self.service.pending[(self.chat.id, 42)].deadline, 380)
        with patch("bot.verification.now", return_value=380):
            self.assertIn("истекло", await self.service.confirm(self.bot, self.chat.id, 42))
        self.bot.delete_message.assert_not_awaited()

    async def test_forum_requires_known_topic(self):
        forum = self.chat.model_copy(update={"is_forum": True})
        await self.service.begin(self.bot, forum, self.user)
        self.bot.send_message.assert_not_awaited()
        await self.service.begin(self.bot, forum, self.user, 77)
        self.assertEqual(self.bot.send_message.await_args.kwargs['message_thread_id'], 77)

    async def test_configured_topic_does_not_override_known_topic(self):
        service=Verification(allowed_chat_id=self.chat.id,forum_thread_id=88)
        await service.begin(self.bot,self.chat.model_copy(update={'is_forum':True}),self.user,77)
        self.assertEqual(self.bot.send_message.await_args.kwargs['message_thread_id'],77)

    async def test_general_topic_is_sent_without_thread_number(self):
        service=Verification(allowed_chat_id=self.chat.id,forum_thread_id=1)
        await service.begin(self.bot,self.chat.model_copy(update={'is_forum':True}),self.user)
        self.assertIsNone(self.bot.send_message.await_args.kwargs['message_thread_id'])
        self.assertEqual(service.pending[(self.chat.id,self.user.id)].thread_id,1)

    async def test_configured_topic_is_not_used_for_another_group(self):
        service=Verification(allowed_chat_id=self.chat.id,forum_thread_id=88)
        other=self.chat.model_copy(update={'id':-1009999999999,'is_forum':True})
        await service.begin(self.bot,other,self.user)
        self.bot.send_message.assert_not_awaited()

    async def test_old_button_after_rejoin_cannot_confirm(self):
        await self.service.begin(self.bot, self.chat, self.user)
        old = self.service.pending[(self.chat.id, 42)]
        await self.service.leave(self.chat.id, 42)
        await self.service.begin(self.bot, self.chat, self.user)
        result = await self.service.confirm(self.bot, self.chat.id, 42, nonce=old.nonce, message_id=10)
        self.assertIn("устарела", result)
        self.assertIn((self.chat.id, 42), self.service.pending)

    async def test_groups_and_users_are_independent(self):
        await self.service.begin(self.bot, self.chat, self.user)
        self.assertIn("нет активной", await self.service.confirm(self.bot, self.chat.id, 99))
        self.assertIn("нет активной", await self.service.confirm(self.bot, -1009999999999, 42))
        self.assertIn((self.chat.id, 42), self.service.pending)

    async def test_delete_error_keeps_successful_confirmation(self):
        await self.service.begin(self.bot, self.chat, self.user)
        self.bot.delete_message.side_effect = TelegramBadRequest(method=DeleteMessage(chat_id=self.chat.id, message_id=10), message="no rights")
        self.assertIn("Спасибо", await self.service.confirm(self.bot, self.chat.id, 42))
        self.assertIn((self.chat.id, 42), self.service.verified)


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_join_foreign_button_owner_button_and_command(self):
        service = Verification()
        dispatcher = Dispatcher()
        dispatcher.include_router(create_verification_router(service))
        bot = Bot(token=TOKEN)
        chat = Chat(id=-1001234567890, type="supergroup", is_forum=True)
        user = User(id=42, is_bot=False, first_name="Тест")
        date = datetime.now(timezone.utc)
        prompt = Message(message_id=100, date=date, chat=chat, message_thread_id=77, is_topic_message=True)
        bot.session = AsyncMock(return_value=prompt)
        join = Message(message_id=1, date=date, chat=chat, from_user=user, new_chat_members=[user], message_thread_id=77, is_topic_message=True)
        await dispatcher.feed_update(bot, Update(update_id=1, message=join))
        sent = bot.session.await_args.args[1]
        self.assertEqual(sent.message_thread_id, 77)
        data = sent.reply_markup.inline_keyboard[0][0].callback_data
        stranger = User(id=99, is_bot=False, first_name="Другой")
        callback = CallbackQuery(id="a", from_user=stranger, chat_instance="test", data=data, message=prompt)
        await dispatcher.feed_update(bot, Update(update_id=2, callback_query=callback))
        self.assertIn("другому", bot.session.await_args.args[1].text)
        self.assertIn((chat.id, 42), service.pending)
        await dispatcher.feed_update(bot, Update(update_id=3, callback_query=callback.model_copy(update={"id":"b", "from_user":user})))
        self.assertIn((chat.id, 42), service.verified)
        self.assertIn("Спасибо", bot.session.await_args.args[1].text)
        await service.leave(chat.id, 42)
        await service.begin(bot, chat, user, 77)
        command = Message(message_id=5, date=date, chat=chat, from_user=user, text="/verify", message_thread_id=77, is_topic_message=True)
        await dispatcher.feed_update(bot, Update(update_id=4, message=command))
        self.assertIn("Спасибо", bot.session.await_args.args[1].text)
        self.assertEqual(bot.session.await_args.args[1].message_thread_id, 77)

    def test_chat_member_is_requested(self):
        from bot.__main__ import create_dispatcher
        self.assertIn("chat_member", create_dispatcher().resolve_used_update_types())
