"""Запуск: python -m bot; проверка без сети: python -m bot --check."""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramUnauthorizedError

from bot.config import ConfigError, Settings, configuration_warnings, load_settings
from bot.handlers import create_router
from bot.logging_config import setup_logging
from bot.verification import Verification, create_verification_router
from bot.spam_filter import SpamFilter
from bot.spam_handlers import create_spam_router


logger = logging.getLogger("antispam")


def create_dispatcher(settings: Settings | None = None, *, persistent: bool = False) -> Dispatcher:
    dispatcher = Dispatcher()
    if settings and settings.test_chat_id:
        dispatcher.message.filter(F.chat.id == settings.test_chat_id)
        dispatcher.chat_member.filter(F.chat.id == settings.test_chat_id)
        dispatcher.callback_query.filter(F.message.chat.id == settings.test_chat_id)
    verification = Verification(
        Path(__file__).resolve().parent.parent / "data" / "verification.sqlite3" if settings and persistent else None,
        settings.test_chat_id if settings else None,
        forum_thread_id=settings.verify_thread_id if settings else None,
    )
    dispatcher["verification"] = verification
    dispatcher.include_router(create_verification_router(verification))
    dispatcher.include_router(create_router())
    dispatcher.include_router(create_spam_router(verification, SpamFilter(settings or Settings(bot_token="")), settings))
    return dispatcher


async def run_bot(settings: Settings, dispatcher: Dispatcher) -> int:
    session = AiohttpSession(proxy=settings.bot_proxy_url) if settings.bot_proxy_url else None
    bot = Bot(token=settings.bot_token, session=session)
    try:
        await bot.get_me(request_timeout=15)
        webhook = await bot.get_webhook_info(request_timeout=15)
        if webhook.url:
            logger.error(
                "У бота установлен webhook. Останови прежнее подключение и отключи webhook "
                "перед запуском через polling. Текущий webhook не изменён."
            )
            return 1
        logger.info("Подключение к Telegram установлено. Начинается получение обновлений.")
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
            close_bot_session=False,
        )
        return 0
    finally:
        await bot.session.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Бот-защитник Telegram-групп: основа проекта.")
    parser.add_argument("--check", action="store_true", help="Проверить настройки без запросов к Telegram.")
    parser.add_argument("--env-file", type=Path, help="Прочитать указанный файл настроек вместо .env.")
    args = parser.parse_args()

    try:
        settings = load_settings(args.env_file, require_token=not args.check)
    except ConfigError as error:
        print(f"Ошибка настроек: {error}", file=sys.stderr)
        return 2

    try:
        setup_logging(
            settings.log_file,
            settings.log_level,
            secrets=(settings.bot_token, settings.llm_api_key, settings.bot_proxy_url),
        )
    except OSError:
        print("Не удалось открыть журнал. Проверь LOG_FILE и права на папку.", file=sys.stderr)
        return 2

    dispatcher = create_dispatcher(settings, persistent=not args.check)
    logger.info("Бот подготовлен. ACTION_MODE=%s. Решения фильтра применяются в выбранном режиме.", settings.action_mode)
    for warning in configuration_warnings(settings):
        logger.warning(warning)

    if args.check:
        logger.info("Локальная проверка пройдена: настройки, обработчики и журнал работают. Запросов к Telegram не было.")
        return 0

    try:
        return asyncio.run(run_bot(settings, dispatcher))
    except TelegramUnauthorizedError:
        logger.error("Telegram отклонил BOT_TOKEN. Проверь или перевыпусти токен через BotFather.")
        return 1
    except TelegramNetworkError:
        logger.error("Не удалось подключиться к Telegram. Проверь доступ к сети.")
        return 1
    except TelegramAPIError as error:
        logger.error("Ошибка Telegram API: %s. Проверь настройки бота.", type(error).__name__)
        return 1
    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
