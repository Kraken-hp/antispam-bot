"""Загрузка настроек без вывода секретов в сообщения об ошибках."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

from aiogram.utils.token import TokenValidationError, validate_token
from dotenv import dotenv_values


PROJECT_ROOT = Path(__file__).resolve().parent.parent
VERIFY_TIMEOUT_SECONDS = 180
LLM_TIMEOUT_SECONDS = 8


class ConfigError(ValueError):
    """Настройки проекта заполнены неправильно."""


@dataclass(frozen=True)
class Settings:
    bot_token: str = field(repr=False)
    action_mode: str = "notify_admin"
    admin_user_id: int | None = None
    llm_api_key: str = field(default="", repr=False)
    llm_base_url: str = ""
    llm_model: str = ""
    log_level: str = "INFO"
    log_file: Path = PROJECT_ROOT / "logs" / "spam.log"
    bot_proxy_url: str = field(default="", repr=False)
    test_chat_id: int | None = None
    verify_thread_id: int | None = None


def load_settings(
    env_file: Path | None = None,
    *,
    require_token: bool = True,
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Переменные окружения имеют приоритет над выбранным файлом .env."""
    file_path = env_file if env_file is not None else PROJECT_ROOT / ".env"
    if env_file is not None and not file_path.is_file():
        raise ConfigError("Указанный файл настроек не найден.")
    values = {
        **dotenv_values(file_path, encoding="utf-8-sig", interpolate=False),
        **(os.environ if environ is None else environ),
    }

    def value(name: str, default: str = "") -> str:
        return (values.get(name) or default).strip()

    token = value("BOT_TOKEN")
    if not token and require_token:
        raise ConfigError("Заполни BOT_TOKEN в файле .env перед запуском бота.")
    if token:
        try:
            validate_token(token)
        except TokenValidationError:
            raise ConfigError("BOT_TOKEN имеет неправильный формат.") from None

    mode = value("ACTION_MODE", "notify_admin")
    if mode not in {"delete", "notify_admin"}:
        raise ConfigError("ACTION_MODE должен быть delete или notify_admin.")

    admin_text = value("ADMIN_USER_ID")
    admin_id = None
    if admin_text:
        if not admin_text.isascii() or not admin_text.isdecimal() or int(admin_text) <= 0:
            raise ConfigError("ADMIN_USER_ID должен быть положительным целым ID пользователя.")
        admin_id = int(admin_text)

    log_level = value("LOG_LEVEL", "INFO").upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ConfigError("LOG_LEVEL должен быть DEBUG, INFO, WARNING, ERROR или CRITICAL.")

    log_file = Path(value("LOG_FILE", "logs/spam.log"))
    if not log_file.is_absolute():
        log_file = PROJECT_ROOT / log_file

    base_url = value("LLM_BASE_URL")
    if base_url:
        try:
            url = urlsplit(base_url)
            valid = url.scheme in {"http", "https"} and bool(url.hostname)
            valid = valid and not url.username and not url.password and not url.query and not url.fragment
            _ = url.port
        except ValueError:
            valid = False
        if not valid:
            raise ConfigError("LLM_BASE_URL должен быть адресом http или https без ключей и параметров.")

    proxy = value("BOT_PROXY_URL")
    if proxy:
        try:
            parsed = urlsplit(proxy)
            valid = parsed.scheme in {"http", "socks4", "socks5"} and bool(parsed.hostname) and bool(parsed.port)
            valid = valid and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment and parsed.path in {"", "/"}
        except ValueError:
            valid = False
        if not valid:
            raise ConfigError("BOT_PROXY_URL: укажи http, socks4 или socks5, адрес и порт без пароля и параметров.")
    chat_id = None
    if value("TEST_CHAT_ID"):
        try:
            chat_id = int(value("TEST_CHAT_ID"))
            if chat_id >= 0:
                raise ValueError
        except ValueError:
            raise ConfigError("TEST_CHAT_ID должен быть отрицательным ID тестовой группы.") from None

    verify_thread_id = None
    if value("VERIFY_THREAD_ID"):
        thread_text = value("VERIFY_THREAD_ID")
        if not thread_text.isascii() or not thread_text.isdecimal() or int(thread_text) <= 0:
            raise ConfigError("VERIFY_THREAD_ID должен быть положительным номером темы.")
        if chat_id is None:
            raise ConfigError("Для VERIFY_THREAD_ID заполни TEST_CHAT_ID: тема относится к конкретной группе.")
        verify_thread_id = int(thread_text)

    return Settings(
        bot_token=token,
        action_mode=mode,
        admin_user_id=admin_id,
        llm_api_key=value("LLM_API_KEY"),
        llm_base_url=base_url,
        llm_model=value("LLM_MODEL"),
        log_level=log_level,
        log_file=log_file,
        bot_proxy_url=proxy,
        test_chat_id=chat_id,
        verify_thread_id=verify_thread_id,
    )


def configuration_warnings(settings: Settings) -> list[str]:
    warnings = []
    if not settings.bot_token:
        warnings.append("BOT_TOKEN не задан: подключение к Telegram пока невозможно.")
    if settings.action_mode == "notify_admin" and settings.admin_user_id is None:
        warnings.append("ADMIN_USER_ID не задан: получатель будущих уведомлений ещё не настроен.")
    if not all((settings.llm_api_key, settings.llm_base_url, settings.llm_model)):
        warnings.append("Подключение LLM пока не настроено.")
    return warnings
