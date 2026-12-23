import asyncio
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import DeleteMessage, BanChatMember, SendMessage
from aiogram.types import Chat, Message, User

from bot.config import Settings
from bot.spam_actions import SpamActions, message_link
from bot.spam_filter import SpamDecision


SPAM = SpamDecision(True, ("казино",), "llm")
CLEAN = SpamDecision(False, ("казино",), "llm")


class ActionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.message = Message(message_id=7,date=datetime.now(timezone.utc),chat=Chat(id=-1001234567890,type="supergroup",is_forum=True),from_user=User(id=42,is_bot=False,first_name='<Bob & test>'),text="Казино\n\rподдельная строка",message_thread_id=77,is_topic_message=True)
        self.bot = AsyncMock()
        self.bot.get_chat_member.return_value.status = "member"

    def actions(self, mode="delete", admin=None):
        return SpamActions(Settings(bot_token="",action_mode=mode,admin_user_id=admin))

    async def test_delete_and_permanent_ban_without_unban(self):
        actions = self.actions()
        result = await actions.apply(self.bot,self.message,SPAM)
        self.assertEqual(result,"deleted_and_banned")
        self.bot.delete_message.assert_awaited_once_with(self.message.chat.id,7)
        self.bot.ban_chat_member.assert_awaited_once_with(self.message.chat.id,42)
        self.bot.unban_chat_member.assert_not_awaited()

    async def test_clean_message_does_nothing(self):
        await self.actions().apply(self.bot,self.message,CLEAN)
        self.bot.get_chat_member.assert_not_awaited()
        self.bot.delete_message.assert_not_awaited()
        self.bot.send_message.assert_not_awaited()

    async def test_duplicate_events_are_serialized(self):
        actions = self.actions()
        results = await asyncio.gather(actions.apply(self.bot,self.message,SPAM),actions.apply(self.bot,self.message,SPAM))
        self.assertIn("duplicate",results)
        self.bot.delete_message.assert_awaited_once()
        self.bot.ban_chat_member.assert_awaited_once()

    async def test_admin_is_protected(self):
        for role in ("administrator","creator"):
            self.bot.get_chat_member.return_value.status=role
            self.assertEqual(await self.actions().apply(self.bot,self.message,SPAM),"protected_admin")
        self.bot.delete_message.assert_not_awaited()
        self.bot.ban_chat_member.assert_not_awaited()

    async def test_role_lookup_failure_prevents_sanctions(self):
        self.bot.get_chat_member.side_effect=TelegramBadRequest(method=BanChatMember(chat_id=self.message.chat.id,user_id=42),message="no rights")
        self.assertEqual(await self.actions().apply(self.bot,self.message,SPAM),"member_check_error")
        self.bot.delete_message.assert_not_awaited()

    async def test_partial_ban_failure_can_resume_without_second_delete(self):
        actions = self.actions()
        self.bot.ban_chat_member.side_effect=TelegramBadRequest(method=BanChatMember(chat_id=self.message.chat.id,user_id=42),message="no rights")
        self.assertEqual(await actions.apply(self.bot,self.message,SPAM),"partial_failure")
        self.bot.ban_chat_member.side_effect=None
        self.assertEqual(await actions.apply(self.bot,self.message,SPAM),"deleted_and_banned")
        self.bot.delete_message.assert_awaited_once()

    async def test_delete_failure_does_not_hide_ban_result(self):
        actions = self.actions()
        self.bot.delete_message.side_effect=TelegramBadRequest(method=DeleteMessage(chat_id=self.message.chat.id,message_id=7),message="not found")
        with self.assertLogs("bot.spam_actions",level="INFO") as logs:
            result=await actions.apply(self.bot,self.message,SPAM)
        self.assertEqual(result,"partial_failure")
        self.bot.ban_chat_member.assert_awaited_once()
        event=json.loads(next(x for x in logs.output if 'spam_action ' in x).split('spam_action ',1)[1])
        self.assertFalse(event['deleted'])
        self.assertTrue(event['banned'])

    async def test_missing_admin_never_switches_to_delete(self):
        self.assertEqual(await self.actions("notify_admin").apply(self.bot,self.message,SPAM),"missing_admin")
        self.bot.get_chat_member.assert_not_awaited()
        self.bot.send_message.assert_not_awaited()
        self.bot.delete_message.assert_not_awaited()

    async def test_notify_mentions_admin_escapes_sender_and_uses_same_topic(self):
        actions=self.actions("notify_admin",99)
        self.bot.get_chat_member.return_value.status="administrator"
        self.assertEqual(await actions.apply(self.bot,self.message,SPAM),"notified")
        args,kw=self.bot.send_message.await_args
        self.assertEqual(args[0],self.message.chat.id)
        self.assertIn('tg://user?id=99',args[1])
        self.assertIn('&lt;Bob &amp; test&gt;',args[1])
        self.assertIn('https://t.me/c/1234567890/7',args[1])
        self.assertEqual(kw['message_thread_id'],77)
        self.assertEqual(kw['reply_parameters'].message_id,7)
        self.bot.delete_message.assert_not_awaited()
        self.bot.ban_chat_member.assert_not_awaited()
        self.assertEqual(await actions.apply(self.bot,self.message,SPAM),"duplicate")
        self.bot.send_message.assert_awaited_once()

    async def test_non_admin_recipient_is_not_notified(self):
        self.assertEqual(await self.actions("notify_admin",99).apply(self.bot,self.message,SPAM),"configured_user_is_not_admin")
        self.bot.send_message.assert_not_awaited()

    async def test_notify_in_general_does_not_send_thread_one(self):
        self.bot.get_chat_member.return_value.status='administrator'
        message=self.message.model_copy(update={'message_thread_id':1})
        result=await self.actions('notify_admin',99).apply(self.bot,message,SPAM)
        self.assertEqual(result,'notified')
        self.assertIsNone(self.bot.send_message.await_args.kwargs['message_thread_id'])
        self.assertEqual(self.bot.send_message.await_args.kwargs['reply_parameters'].message_id,7)

    async def test_notification_failure_is_logged_and_retryable(self):
        actions=self.actions("notify_admin",99)
        self.bot.get_chat_member.return_value.status="administrator"
        self.bot.send_message.side_effect=TelegramBadRequest(method=SendMessage(chat_id=self.message.chat.id,text="test"),message="no rights")
        self.assertEqual(await actions.apply(self.bot,self.message,SPAM),"notify_error")
        self.bot.send_message.side_effect=None
        self.assertEqual(await actions.apply(self.bot,self.message,SPAM),"notified")

    async def test_basic_group_without_link_uses_reply(self):
        msg=self.message.model_copy(update={"chat":Chat(id=-123,type="group"),"message_thread_id":None,"is_topic_message":None})
        self.bot.get_chat_member.return_value.status="creator"
        self.assertIsNone(message_link(msg))
        await self.actions("notify_admin",99).apply(self.bot,msg,SPAM)
        self.assertIsNone(self.bot.send_message.await_args.kwargs['message_thread_id'])
        self.assertEqual(self.bot.send_message.await_args.kwargs['reply_parameters'].message_id,7)

    async def test_allowed_group_is_enforced(self):
        actions=SpamActions(Settings(bot_token="",action_mode="delete",test_chat_id=-999))
        self.assertEqual(await actions.apply(self.bot,self.message,SPAM),"outside_allowed_chat")
        self.bot.get_chat_member.assert_not_awaited()

    async def test_audit_has_text_and_does_not_inject_lines(self):
        with self.assertLogs("bot.spam_actions",level="INFO") as logs:
            await self.actions().apply(self.bot,self.message,SPAM)
        line=next(x for x in logs.output if 'spam_action ' in x)
        self.assertNotIn('\n',line)
        event=json.loads(line.split('spam_action ',1)[1])
        self.assertEqual(event['text'],self.message.text)
        self.assertEqual(event['status'],'deleted_and_banned')
        self.assertEqual(event['user_id'],42)

    def test_public_message_link(self):
        msg=self.message.model_copy(update={"chat":Chat(id=-1001234567890,type="supergroup",username="demo_chat")})
        self.assertEqual(message_link(msg),'https://t.me/demo_chat/7')
