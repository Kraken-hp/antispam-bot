"""Журнал в консоли и файле с ограничением размера."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


class SecretFormatter(logging.Formatter):
    """Скрывает известные ключи, в том числе в тексте исключений."""

    def __init__(self, secrets: tuple[str, ...]) -> None:
        super().__init__(
            "%(asctime)s %(levelname)s %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S%z",
        )
        self.secrets = tuple(secret for secret in secrets if secret)

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for secret in self.secrets:
            text = text.replace(secret, "[СКРЫТО]")
        return text


def setup_logging(log_file: Path, level: str, secrets: tuple[str, ...] = ()) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = SecretFormatter(secrets)
    handlers = [
        logging.StreamHandler(),
        RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8"),
    ]
    for handler in handlers:
        handler.setFormatter(formatter)
    logging.basicConfig(level=level, handlers=handlers, force=True)
