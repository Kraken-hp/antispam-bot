import asyncio
import unittest
from types import SimpleNamespace
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import UnbanChatMember, BanChatMember
from bot.verification import Verification
import test_verification as fixtures


class TimeoutTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.VerificationTests.setUp
    async def expired(self):
        self.bot.get_chat_member.return_value.status = "member"
        with patch("bot.verification.now", return_value=100):
            await self.service.begin(self.bot, self.chat, self.user)

    async def test_timeout_removes_without_permanent_ban(self):
        await self.expired()
        with patch("bot.verification.now", return_value=280):
            await self.service.expire_due(self.bot)
        self.bot.ban_chat_member.assert_awaited_once_with(self.chat.id, 42)
        self.bot.unban_chat_member.assert_awaited_once_with(self.chat.id, 42, only_if_banned=True)
        self.assertFalse(self.service.pending)

    async def test_confirmation_cancels_removal(self):
        await self.expired()
        with patch("bot.verification.now", return_value=200):
            await self.service.confirm(self.bot, self.chat.id, 42)
        await self.service.expire_due(self.bot)
        self.bot.ban_chat_member.assert_not_awaited()

    async def test_rejoin_during_unban_retry_starts_fresh_confirmation(self):
        await self.expired()
        self.bot.get_chat_member.side_effect = [
            SimpleNamespace(status="member"), SimpleNamespace(status="kicked"),
        ]
        with patch("bot.verification.now", return_value=280):
            await self.service.expire_due(self.bot)
        self.bot.send_message.return_value.message_id = 11
        with patch("bot.verification.now", return_value=290):
            await self.service.begin(self.bot, self.chat, self.user)
        pending = self.service.pending[(self.chat.id, 42)]
        self.assertEqual(pending.message_id, 11)
        self.assertEqual(pending.deadline, 470)
        self.assertEqual(pending.phase, "pending")
        self.assertNotIn((self.chat.id, 42), self.service.retry_after)
        self.bot.delete_message.assert_awaited_once_with(self.chat.id, 10)
        with patch("bot.verification.now", return_value=311):
            await self.service.expire_due(self.bot)
        self.bot.ban_chat_member.assert_awaited_once()
        with patch("bot.verification.now", return_value=312):
            self.assertIn("Спасибо", await self.service.confirm(self.bot, self.chat.id, 42))

    async def test_basic_group_does_not_call_unsupported_unban(self):
        self.chat = self.chat.model_copy(update={"type": "group"})
        await self.expired()
        with patch("bot.verification.now", return_value=280):
            await self.service.expire_due(self.bot)
        self.bot.ban_chat_member.assert_awaited_once()
        self.bot.unban_chat_member.assert_not_awaited()
        self.bot.delete_message.assert_awaited_once()
        self.assertFalse(self.service.pending)

    async def test_existing_basic_group_unban_state_is_completed(self):
        await self.expired()
        item = self.service.pending[(self.chat.id, 42)]
        item.phase = "unban"
        item.chat_type = None
        self.bot.get_chat.return_value.type = "group"
        await self.service.expire_due(self.bot)
        self.bot.ban_chat_member.assert_not_awaited()
        self.bot.unban_chat_member.assert_not_awaited()
        self.bot.delete_message.assert_awaited_once()
        self.assertFalse(self.service.pending)

    async def test_no_early_removal(self):
        await self.expired()
        with patch("bot.verification.now", return_value=279):
            await self.service.expire_due(self.bot)
        self.bot.ban_chat_member.assert_not_awaited()

    async def test_worker_respects_group_limit(self):
        self.service.allowed_chat_id = -999
        await self.expired()
        await self.service.expire_due(self.bot)
        self.bot.ban_chat_member.assert_not_awaited()

    async def test_restart_resumes_unban_after_failure(self):
        path = Path(__file__).parent / ".artifacts" / f"{uuid4().hex}.sqlite3"
        self.service = Verification(path)
        await self.expired()
        self.bot.unban_chat_member.side_effect = TelegramBadRequest(method=UnbanChatMember(chat_id=self.chat.id,user_id=42), message="failed")
        with patch("bot.verification.now", return_value=280):
            await self.service.expire_due(self.bot)
        await self.service.leave(self.chat.id, 42)
        await self.service.stop()
        self.service = Verification(path)
        self.assertEqual(self.service.pending[(self.chat.id,42)].phase, "unban")
        self.bot.unban_chat_member.side_effect = None
        await self.service.expire_due(self.bot)
        self.bot.ban_chat_member.assert_awaited_once()
        self.assertFalse(self.service.pending)
        await self.service.stop()

    async def test_restart_keeps_deadline_and_button(self):
        path = Path(__file__).parent / ".artifacts" / f"{uuid4().hex}.sqlite3"
        self.service = Verification(path)
        await self.expired()
        item = self.service.pending[(self.chat.id,42)]
        await self.service.stop()
        self.service = Verification(path)
        self.assertEqual(self.service.pending[(self.chat.id,42)], item)
        with patch("bot.verification.now", return_value=200):
            result = await self.service.confirm(self.bot,self.chat.id,42,nonce=item.nonce,message_id=item.message_id)
        self.assertIn("Спасибо",result)
        await self.service.stop()
        restored = Verification(path)
        self.assertIn((self.chat.id,42),restored.verified)
        await restored.stop()

    async def test_successful_unban_with_kicked_status_is_retried_after_restart(self):
        path = Path(__file__).parent / ".artifacts" / f"{uuid4().hex}.sqlite3"
        self.service = Verification(path)
        await self.expired()
        self.bot.get_chat_member.side_effect = [
            SimpleNamespace(status="member"), SimpleNamespace(status="kicked"),
        ]
        self.bot.unban_chat_member.return_value = True
        with patch("bot.verification.now", return_value=280):
            await self.service.expire_due(self.bot)
        self.assertEqual(self.service.pending[(self.chat.id, 42)].phase, "unban")
        self.bot.delete_message.assert_not_awaited()
        await self.service.leave(self.chat.id, 42)
        with patch("bot.verification.now", return_value=309):
            await self.service.expire_due(self.bot)
        self.assertEqual(self.bot.unban_chat_member.await_count, 1)
        await self.service.stop()
        self.service = Verification(path)
        self.bot.get_chat_member.side_effect = [SimpleNamespace(status="left")]
        with patch("bot.verification.now", return_value=311):
            await self.service.expire_due(self.bot)
        self.bot.ban_chat_member.assert_awaited_once()
        self.assertEqual(self.bot.unban_chat_member.await_count, 2)
        self.bot.delete_message.assert_awaited_once()
        self.assertFalse(self.service.pending)
        await self.service.stop()

    async def test_admin_is_not_removed(self):
        await self.expired()
        self.bot.get_chat_member.return_value.status = "administrator"
        await self.service.expire_due(self.bot)
        self.bot.ban_chat_member.assert_not_awaited()

    async def test_failed_ban_is_retried_not_forgotten(self):
        await self.expired()
        self.bot.ban_chat_member.side_effect = TelegramBadRequest(method=BanChatMember(chat_id=self.chat.id,user_id=42),message="no rights")
        with patch("bot.verification.now",return_value=280):
            await self.service.expire_due(self.bot)
        self.assertIn((self.chat.id,42),self.service.pending)
        self.bot.ban_chat_member.side_effect=None
        with patch("bot.verification.now",return_value=311):
            await self.service.expire_due(self.bot)
        self.assertFalse(self.service.pending)

    async def test_worker_stops_cleanly(self):
        await self.service.start(self.bot)
        await asyncio.sleep(0)
        await self.service.stop()
        self.assertTrue(self.service.worker.done())
