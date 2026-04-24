from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from app.core.config import settings

logger = logging.getLogger(__name__)


def send_email(*, to_email: str, subject: str, text_body: str) -> bool:
    if not settings.smtp_enabled or not to_email:
        logger.warning(
            "Email send skipped because SMTP is not configured or recipient is missing",
            extra={"smtp_enabled": settings.smtp_enabled, "to_email": to_email, "subject": subject},
        )
        return False

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = (
        f"{settings.SMTP_FROM_NAME} <{settings.SMTP_FROM_EMAIL}>"
        if settings.SMTP_FROM_NAME
        else settings.SMTP_FROM_EMAIL
    )
    message["To"] = to_email
    message.set_content(text_body)

    smtp_cls = smtplib.SMTP_SSL if settings.SMTP_USE_SSL else smtplib.SMTP
    logger.info(
        "Sending email",
        extra={
            "to_email": to_email,
            "subject": subject,
            "smtp_host": settings.SMTP_HOST,
            "smtp_port": settings.SMTP_PORT,
            "smtp_tls": settings.SMTP_USE_TLS,
            "smtp_ssl": settings.SMTP_USE_SSL,
            "smtp_username": settings.SMTP_USERNAME,
        },
    )
    try:
        with smtp_cls(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20) as server:
            if settings.SMTP_USE_TLS and not settings.SMTP_USE_SSL:
                server.ehlo()
                server.starttls()
                server.ehlo()
            if settings.SMTP_USERNAME:
                server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
            server.send_message(message)
    except Exception:
        logger.exception(
            "Email sending failed",
            extra={
                "to_email": to_email,
                "subject": subject,
                "smtp_host": settings.SMTP_HOST,
                "smtp_port": settings.SMTP_PORT,
                "smtp_tls": settings.SMTP_USE_TLS,
                "smtp_ssl": settings.SMTP_USE_SSL,
                "smtp_username": settings.SMTP_USERNAME,
            },
        )
        return False

    logger.info("Email sent successfully", extra={"to_email": to_email, "subject": subject})
    return True
