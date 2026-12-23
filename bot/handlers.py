"""Справочные команды первого дня, без модерации участников."""

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message
from bot.topics import answer_in_topic


def create_router() -> Router:
    router = Router(name="basic_commands")

    @router.message(Command("id"))
    async def show_id(message: Message) -> None:
        if message.from_user and not message.sender_chat:
            await answer_in_topic(message, f"Ваш Telegram ID: {message.from_user.id}")
        else:
            await answer_in_topic(message, "Отправьте команду от своего аккаунта, а не от имени чата.")

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        await answer_in_topic(message,
            "Бот-защитник запущен. Сейчас готова основа проекта.\n"
            "Доступны подтверждение участников и анализ сообщений на спам.\n"
            "Команда /help покажет справку.",
        )

    @router.message(Command("help"))
    async def help_command(message: Message) -> None:
        await answer_in_topic(message,
            "Доступные команды:\n"
            "/start: проверить, что бот отвечает.\n"
            "/help: открыть справку.\n"
            "/id: узнать свой ID для настройки администратора.\n\n"
            "Подтверждение: кнопка «Я человек» или команда /verify в группе.\n"
            "Режим обработки спама задаётся в настройках: удаление с блокировкой или уведомление администратора.",
        )

    return router
