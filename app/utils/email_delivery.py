from __future__ import annotations

import logging
import smtplib
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)
_SMTP_STATUS: dict[str, Any] = {
    "ok": None,
    "checked_at": None,
    "error": "",
    "auth_error": False,
}


def _open_smtp_server(timeout: int = 20):
    smtp_cls = smtplib.SMTP_SSL if settings.SMTP_USE_SSL else smtplib.SMTP
    server = smtp_cls(settings.SMTP_HOST, settings.SMTP_PORT, timeout=timeout)
    if settings.SMTP_USE_TLS and not settings.SMTP_USE_SSL:
        server.ehlo()
        server.starttls()
        server.ehlo()
    return server


def get_smtp_status() -> dict[str, Any]:
    return dict(_SMTP_STATUS)


def check_smtp_connection() -> bool:
    if not settings.smtp_enabled:
        _SMTP_STATUS.update(
            {
                "ok": False,
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "error": "SMTP is not configured",
                "auth_error": False,
            }
        )
        logger.warning("SMTP is not configured; emails will not be sent")
        return False

    try:
        with _open_smtp_server(timeout=10) as server:
            if settings.SMTP_USERNAME:
                server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
        _SMTP_STATUS.update(
            {
                "ok": True,
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "error": "",
                "auth_error": False,
            }
        )
        logger.info("SMTP connection OK: %s:%s", settings.SMTP_HOST, settings.SMTP_PORT)
        return True
    except smtplib.SMTPAuthenticationError as exc:
        smtp_code = getattr(exc, "smtp_code", None)
        smtp_error = str(getattr(exc, "smtp_error", exc))
        error = f"SMTP auth rejected: code={smtp_code} error={smtp_error}"
        _SMTP_STATUS.update(
            {
                "ok": False,
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "error": error,
                "auth_error": True,
            }
        )
        logger.error(
            "SMTP AUTH FAILED - emails will not be sent. host=%s port=%s tls=%s ssl=%s username=%s error=%s",
            settings.SMTP_HOST,
            settings.SMTP_PORT,
            settings.SMTP_USE_TLS,
            settings.SMTP_USE_SSL,
            settings.SMTP_USERNAME,
            error,
        )
        return False
    except Exception as exc:
        error = str(exc)
        _SMTP_STATUS.update(
            {
                "ok": False,
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "error": error,
                "auth_error": False,
            }
        )
        logger.error(
            "SMTP UNAVAILABLE - emails will not be sent. host=%s port=%s tls=%s ssl=%s error=%s",
            settings.SMTP_HOST,
            settings.SMTP_PORT,
            settings.SMTP_USE_TLS,
            settings.SMTP_USE_SSL,
            error,
        )
        return False


def _build_message(*, to_email: str, subject: str, text_body: str) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = (
        f"{settings.SMTP_FROM_NAME} <{settings.SMTP_FROM_EMAIL}>"
        if settings.SMTP_FROM_NAME
        else settings.SMTP_FROM_EMAIL
    )
    message["To"] = to_email
    message.set_content(text_body)
    return message


def _send_email_once(*, to_email: str, subject: str, text_body: str) -> None:
    message = _build_message(to_email=to_email, subject=subject, text_body=text_body)
    with _open_smtp_server(timeout=20) as server:
        if settings.SMTP_USERNAME:
            server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
        server.send_message(message)


def send_email(*, to_email: str, subject: str, text_body: str) -> bool:
    if not settings.smtp_enabled or not to_email:
        logger.warning(
            "Email send skipped because SMTP is not configured or recipient is missing",
            extra={"smtp_enabled": settings.smtp_enabled, "to_email": to_email, "subject": subject},
        )
        return False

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
        _send_email_once(to_email=to_email, subject=subject, text_body=text_body)
    except smtplib.SMTPAuthenticationError as exc:
        smtp_code = getattr(exc, "smtp_code", None)
        smtp_error = str(getattr(exc, "smtp_error", exc))
        logger.error(
            "SMTP authentication rejected: code=%s error=%s host=%s port=%s tls=%s ssl=%s username=%s",
            smtp_code,
            smtp_error,
            settings.SMTP_HOST,
            settings.SMTP_PORT,
            settings.SMTP_USE_TLS,
            settings.SMTP_USE_SSL,
            settings.SMTP_USERNAME,
            extra={
                "to_email": to_email,
                "subject": subject,
                "smtp_host": settings.SMTP_HOST,
                "smtp_port": settings.SMTP_PORT,
                "smtp_tls": settings.SMTP_USE_TLS,
                "smtp_ssl": settings.SMTP_USE_SSL,
                "smtp_username": settings.SMTP_USERNAME,
                "smtp_code": smtp_code,
                "smtp_error": smtp_error,
            },
        )
        return False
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


def send_email_with_retry(
    *,
    to_email: str,
    subject: str,
    text_body: str,
    max_attempts: int = 3,
    delay_seconds: float = 5.0,
) -> bool:
    if not settings.smtp_enabled or not to_email:
        logger.warning(
            "Email send skipped because SMTP is not configured or recipient is missing",
            extra={"smtp_enabled": settings.smtp_enabled, "to_email": to_email, "subject": subject},
        )
        return False

    for attempt in range(1, max_attempts + 1):
        try:
            logger.info(
                "Sending email",
                extra={
                    "to_email": to_email,
                    "subject": subject,
                    "attempt": attempt,
                    "max_attempts": max_attempts,
                    "smtp_host": settings.SMTP_HOST,
                    "smtp_port": settings.SMTP_PORT,
                    "smtp_tls": settings.SMTP_USE_TLS,
                    "smtp_ssl": settings.SMTP_USE_SSL,
                    "smtp_username": settings.SMTP_USERNAME,
                },
            )
            _send_email_once(to_email=to_email, subject=subject, text_body=text_body)
            logger.info("Email sent successfully", extra={"to_email": to_email, "subject": subject, "attempt": attempt})
            return True
        except smtplib.SMTPAuthenticationError as exc:
            smtp_code = getattr(exc, "smtp_code", None)
            smtp_error = str(getattr(exc, "smtp_error", exc))
            logger.error(
                "Email to %s failed: SMTP auth rejected. Retry is useless until SMTP_PASSWORD is fixed. code=%s error=%s",
                to_email,
                smtp_code,
                smtp_error,
                extra={
                    "to_email": to_email,
                    "subject": subject,
                    "smtp_host": settings.SMTP_HOST,
                    "smtp_port": settings.SMTP_PORT,
                    "smtp_tls": settings.SMTP_USE_TLS,
                    "smtp_ssl": settings.SMTP_USE_SSL,
                    "smtp_username": settings.SMTP_USERNAME,
                    "smtp_code": smtp_code,
                    "smtp_error": str(smtp_error),
                },
            )
            _SMTP_STATUS.update(
                {
                    "ok": False,
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                    "error": f"SMTP auth rejected: code={smtp_code} error={smtp_error}",
                    "auth_error": True,
                }
            )
            return False
        except Exception as exc:
            logger.warning(
                "Email to %s failed (attempt %d/%d): %s",
                to_email,
                attempt,
                max_attempts,
                exc,
                extra={"to_email": to_email, "subject": subject, "attempt": attempt, "max_attempts": max_attempts},
            )
            if attempt < max_attempts:
                time.sleep(delay_seconds)

    logger.error("Email to %s: all %d attempts exhausted", to_email, max_attempts, extra={"to_email": to_email, "subject": subject})
    return False
