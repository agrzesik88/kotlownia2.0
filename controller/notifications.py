from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile
import os
import smtplib
from email.message import EmailMessage


@dataclass(frozen=True, slots=True)
class EmailConfig:
    enabled: bool
    smtp_host: str
    smtp_port: int
    use_starttls: bool
    username_env: str
    password_env: str
    sender: str
    recipients: tuple[str, ...]


def read_email_enabled(path: Path, default: bool) -> bool:
    """Return the persisted preference, or the configured default."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        logging.getLogger(__name__).exception("Nie można odczytać ustawień e-mail")
        return default
    if isinstance(data, dict) and type(data.get("email_enabled")) is bool:
        return data["email_enabled"]
    logging.getLogger(__name__).warning("Nieprawidłowe ustawienia e-mail")
    return default


def save_email_enabled(path: Path, enabled: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump({"email_enabled": enabled}, stream)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class NotificationService:
    """Logowanie i opcjonalne powiadomienia e-mail bez wpływu na automatykę."""

    def __init__(
        self,
        email_config: EmailConfig | None = None,
        logger: logging.Logger | None = None,
        settings_path: Path | None = None,
    ) -> None:
        self.logger = logger or logging.getLogger(__name__)
        self.email_config = email_config
        self.settings_path = settings_path

    def info(self, message: str) -> None:
        self.logger.info(message)

    def warning(self, message: str) -> None:
        self.logger.warning(message)

    def error(self, message: str) -> None:
        self.logger.error(message)

    def send_email(self, subject: str, body: str) -> bool:
        config = self.email_config
        enabled = config is not None and (
            read_email_enabled(self.settings_path, config.enabled)
            if self.settings_path is not None else config.enabled
        )
        if config is None or not enabled:
            self.logger.info("E-mail wyłączony: %s", subject)
            return False

        username = os.getenv(config.username_env, "")
        password = os.getenv(config.password_env, "")
        if not username or not password:
            self.logger.error(
                "Brak danych SMTP w zmiennych %s/%s",
                config.username_env,
                config.password_env,
            )
            return False
        if not config.sender or not config.recipients:
            self.logger.error("Brak nadawcy lub odbiorców wiadomości e-mail")
            return False

        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = config.sender
        message["To"] = ", ".join(config.recipients)
        message.set_content(body)

        try:
            with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=15) as smtp:
                if config.use_starttls:
                    smtp.starttls()
                smtp.login(username, password)
                smtp.send_message(message)
        except (OSError, smtplib.SMTPException) as exc:
            self.logger.exception("Nie udało się wysłać e-maila: %s", exc)
            return False

        self.logger.info("Wysłano e-mail: %s", subject)
        return True
