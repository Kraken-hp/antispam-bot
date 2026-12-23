"""Проверки настроек и маршрутизации без настоящих токенов и сети."""

import logging
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.types import Chat, Message, Update, User, ChatMemberUpdated, ChatMemberLeft, ChatMemberMember

from bot.__main__ import create_dispatcher, run_bot
from bot.config import ConfigError, PROJECT_ROOT, Settings, load_settings
from bot.logging_config import SecretFormatter


EXAMPLE = PROJECT_ROOT / ".env.example"
TEST_TOKEN = "123456789:TEST_TOKEN_FOR_OFFLINE_CHECKS_ONLY"


class ConfigurationTests(unittest.TestCase):
    def test_verification_topic_requires_a_group_and_positive_number(self):
        for values in ({'VERIFY_THREAD_ID':'3'}, {'TEST_CHAT_ID':'-1001','VERIFY_THREAD_ID':'0'}, {'TEST_CHAT_ID':'-1001','VERIFY_THREAD_ID':'-3'}):
            with self.subTest(values=values), self.assertRaises(ConfigError):
                load_settings(EXAMPLE, require_token=False, environ=values)
        settings=load_settings(EXAMPLE, require_token=False, environ={'TEST_CHAT_ID':'-1001','VERIFY_THREAD_ID':'3'})
        self.assertEqual(settings.verify_thread_id,3)

    def test_proxy_and_test_group_configuration(self):
        settings = load_settings(EXAMPLE, require_token=False, environ={"BOT_PROXY_URL":"http://127.0.0.1:12334", "TEST_CHAT_ID":"-1001234567890"})
        self.assertEqual(settings.bot_proxy_url, "http://127.0.0.1:12334")
        self.assertEqual(settings.test_chat_id, -1001234567890)

    def test_invalid_proxy_or_group_is_rejected(self):
        for values in ({"BOT_PROXY_URL":"http://user:secret@example.com:1234"}, {"BOT_PROXY_URL":"ftp://example.com:12"}, {"TEST_CHAT_ID":"123"}):
            with self.subTest(values=values), self.assertRaises(ConfigError):
                load_settings(EXAMPLE, require_token=False, environ=values)

    def test_example_is_valid_without_live_credentials(self):
        settings = load_settings(EXAMPLE, require_token=False, environ={})
        self.assertEqual(settings.bot_token, "")
        self.assertEqual(settings.action_mode, "notify_admin")
        self.assertEqual(settings.log_file, PROJECT_ROOT / "logs" / "spam.log")

    def test_launch_requires_token(self):
        with self.assertRaisesRegex(ConfigError, "BOT_TOKEN"):
            load_settings(EXAMPLE, environ={})

    def test_environment_overrides_file(self):
        settings = load_settings(EXAMPLE, environ={"BOT_TOKEN": TEST_TOKEN, "ACTION_MODE": "delete"})
        self.assertEqual(settings.bot_token, TEST_TOKEN)
        self.assertEqual(settings.action_mode, "delete")

    def test_invalid_mode_is_rejected(self):
        with self.assertRaisesRegex(ConfigError, "ACTION_MODE"):
            load_settings(EXAMPLE, require_token=False, environ={"ACTION_MODE": "remove"})

    def test_invalid_admin_id_is_rejected(self):
        for value in ("@admin", "-12", "0", "1.5"):
            with self.subTest(value=value), self.assertRaisesRegex(ConfigError, "ADMIN_USER_ID"):
                load_settings(EXAMPLE, require_token=False, environ={"ADMIN_USER_ID": value})

    def test_invalid_token_is_not_exposed_in_error(self):
        secret = "invalid-secret"
        with self.assertRaises(ConfigError) as error:
            load_settings(EXAMPLE, environ={"BOT_TOKEN": secret})
        self.assertNotIn(secret, str(error.exception))

    def test_credentials_in_api_url_are_rejected(self):
        with self.assertRaisesRegex(ConfigError, "LLM_BASE_URL"):
            load_settings(EXAMPLE, require_token=False, environ={"LLM_BASE_URL": "https://example.com/v1?key=secret"})

    def test_secret_values_are_hidden_in_repr_and_logs(self):
        settings = Settings(bot_token=TEST_TOKEN, llm_api_key="fake-llm-key")
        self.assertNotIn(TEST_TOKEN, repr(settings))
        self.assertNotIn("fake-llm-key", repr(settings))
        formatter = SecretFormatter((TEST_TOKEN, "fake-llm-key"))
        record = logging.LogRecord("test", logging.ERROR, __file__, 1, "key=%s token=%s", ("fake-llm-key", TEST_TOKEN), None)
        output = formatter.format(record)
        self.assertNotIn(TEST_TOKEN, output)
        self.assertNotIn("fake-llm-key", output)
        self.assertIn("[СКРЫТО]", output)


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_join_without_topic_uses_the_configured_topic(self):
        user=User(id=42,is_bot=False,first_name='Тест')
        chat=Chat(id=-1001234567890,type='supergroup',is_forum=True)
        date=datetime.now(timezone.utc)
        bot=Bot(token=TEST_TOKEN)
        bot.session=AsyncMock(return_value=Message(message_id=100,date=date,chat=chat,message_thread_id=88,is_topic_message=True))
        dispatcher=create_dispatcher(Settings(bot_token=TEST_TOKEN,test_chat_id=chat.id,verify_thread_id=88))
        event=ChatMemberUpdated(chat=chat,from_user=user,date=date,old_chat_member=ChatMemberLeft(user=user),new_chat_member=ChatMemberMember(user=user))
        await dispatcher.feed_update(bot,Update(update_id=99,chat_member=event))
        method=bot.session.await_args.args[1]
        self.assertEqual(method.message_thread_id,88)
        self.assertEqual(method.chat_id,chat.id)
        self.assertIn((chat.id,user.id),dispatcher['verification'].pending)

    async def test_other_group_is_ignored(self):
        bot = Bot(token=TEST_TOKEN)
        bot.session = AsyncMock()
        dispatcher = create_dispatcher(Settings(bot_token=TEST_TOKEN, test_chat_id=-1001234567890))
        message = Message(message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=-1009999999999, type="supergroup"), from_user=User(id=42, is_bot=False, first_name="Тест"), text="/start")
        await dispatcher.feed_update(bot, Update(update_id=1, message=message))
        bot.session.assert_not_awaited()

    async def dispatch(self, text: str, thread_id: int | None = None):
        bot = Bot(token=TEST_TOKEN)
        bot.session = AsyncMock()
        user = User(id=42, is_bot=False, first_name="Тест")
        chat = Chat(id=-1001234567890, type="supergroup", is_forum=thread_id is not None)
        message = Message(
            message_id=10,
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=user,
            text=text,
            message_thread_id=thread_id,
            is_topic_message=True if thread_id is not None else None,
        )
        dispatcher = create_dispatcher()
        await dispatcher.feed_update(bot, Update(update_id=1, message=message))
        bot.session.assert_awaited_once()
        method = bot.session.await_args.args[1]
        self.assertEqual(method.chat_id, chat.id)
        return method

    async def test_start_answers_in_the_same_topic(self):
        method = await self.dispatch("/start", thread_id=77)
        self.assertEqual(method.message_thread_id, 77)
        self.assertIn("анализ сообщений", method.text)

    async def test_start_answers_in_general_without_thread_number(self):
        method = await self.dispatch('/start',thread_id=1)
        self.assertIsNone(method.message_thread_id)

    async def test_verify_answers_in_general_without_thread_number(self):
        method = await self.dispatch('/verify',thread_id=1)
        self.assertIsNone(method.message_thread_id)

    async def test_help_works_without_a_topic(self):
        method = await self.dispatch("/help")
        self.assertIsNone(method.message_thread_id)
        self.assertIn("/start", method.text)

    async def test_id_shows_requesting_user(self):
        method = await self.dispatch("/id")
        self.assertEqual(method.text, "Ваш Telegram ID: 42")

    async def test_verify_does_not_claim_success(self):
        method = await self.dispatch("/verify")
        self.assertIn("нет активной проверки", method.text)

    async def test_existing_webhook_is_not_changed(self):
        bot = AsyncMock()
        bot.get_webhook_info.return_value.url = "https://example.com/webhook"
        dispatcher = AsyncMock()
        with patch("bot.__main__.Bot", return_value=bot):
            result = await run_bot(Settings(bot_token=TEST_TOKEN), dispatcher)
        self.assertEqual(result, 1)
        dispatcher.start_polling.assert_not_awaited()
        bot.delete_webhook.assert_not_awaited()
        bot.session.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
