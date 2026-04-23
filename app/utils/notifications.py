from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Match, MatchMessage
from app.utils.email_delivery import send_email

logger = logging.getLogger(__name__)

_worker_started = False
_worker_lock = threading.Lock()


def _normalize_dt(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _build_message_email(match: Match, message: MatchMessage) -> tuple[str, str] | None:
    if match.user1_id == message.author_id:
        recipient = match.user2
        sender = match.user1
    else:
        recipient = match.user1
        sender = match.user2

    if not recipient or not recipient.email:
        return None

    sender_name = (sender.name if sender else "") or "Someone"
    preview = (message.text or "").strip()
    if message.attachment_name:
        attachment_line = f"[Attachment: {message.attachment_name}]"
        preview = f"{preview}\n{attachment_line}".strip() if preview else attachment_line
    if len(preview) > 220:
        preview = preview[:217].rstrip() + "..."

    subject = f"New message from {sender_name} on BlendIn"
    link = f"{settings.PUBLIC_BASE_URL}/cabinet"
    body = (
        f"{sender_name} sent you a new message on BlendIn.\n\n"
        f"Message:\n{preview}\n\n"
        f"Open your chat here:\n{link}\n"
    )
    return recipient.email, subject, body


def deliver_unread_message_emails() -> None:
    if not settings.smtp_enabled:
        return

    db = SessionLocal()
    try:
        threshold = datetime.now(timezone.utc) - timedelta(seconds=settings.MESSAGE_EMAIL_DELAY_SECONDS)
        candidate_messages = (
            db.query(MatchMessage)
            .join(Match, Match.id == MatchMessage.match_id)
            .filter(
                Match.status == "accepted",
                MatchMessage.read_at.is_(None),
                MatchMessage.email_notified_at.is_(None),
                or_(MatchMessage.created_at <= threshold, MatchMessage.created_at.is_(None)),
            )
            .order_by(MatchMessage.created_at.asc(), MatchMessage.id.asc())
            .all()
        )

        for message in candidate_messages:
            match = message.match
            if not match:
                continue

            created_at = _normalize_dt(message.created_at)
            if created_at and created_at > threshold:
                continue

            payload = _build_message_email(match, message)
            if not payload:
                continue

            to_email, subject, body = payload
            try:
                if send_email(to_email=to_email, subject=subject, text_body=body):
                    message.email_notified_at = datetime.now(timezone.utc)
                    db.commit()
            except Exception:
                db.rollback()
                logger.exception("Failed to send unread message notification", extra={"message_id": message.id})
    finally:
        db.close()


def start_notification_worker() -> None:
    global _worker_started

    if not settings.smtp_enabled:
        return

    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True

    def _runner() -> None:
        while True:
            try:
                deliver_unread_message_emails()
            except Exception:
                logger.exception("Unread message notifier loop failed")
            threading.Event().wait(settings.MESSAGE_EMAIL_POLL_SECONDS)

    thread = threading.Thread(target=_runner, name="rc-unread-email-worker", daemon=True)
    thread.start()
