from __future__ import annotations

import logging
from typing import Iterable

from sqlalchemy.orm import Session

from app.models import User, UserNotification
from app.utils.email_delivery import send_email_with_retry

logger = logging.getLogger(__name__)


def create_notification(
    db: Session,
    *,
    user_id: int,
    type: str,
    title: str,
    body: str = "",
    link: str | None = None,
) -> UserNotification:
    notification = UserNotification(
        user_id=user_id,
        type=type,
        title=title[:255],
        body=body,
        link=link,
    )
    db.add(notification)
    return notification


def create_bulk_notifications(
    db: Session,
    *,
    user_ids: Iterable[int],
    type: str,
    title: str,
    body: str = "",
    link: str | None = None,
) -> None:
    seen_user_ids = set()
    for user_id in user_ids:
        if not user_id or user_id in seen_user_ids:
            continue
        seen_user_ids.add(user_id)
        create_notification(
            db,
            user_id=user_id,
            type=type,
            title=title,
            body=body,
            link=link,
        )


def send_user_email_notification(
    user: User | None,
    *,
    subject: str,
    body: str,
    preference_key: str | None = None,
) -> bool:
    if not user or not user.email:
        logger.info("Skip email notification: user has no email", extra={"user_id": getattr(user, "id", None)})
        return False
    if preference_key and hasattr(user, preference_key) and not bool(getattr(user, preference_key)):
        logger.info(
            "Skip email notification: user preference disabled",
            extra={"user_id": user.id, "email": user.email, "subject": subject, "preference_key": preference_key},
        )
        return False

    try:
        sent = send_email_with_retry(to_email=user.email, subject=subject, text_body=body)
        if sent:
            logger.info("Email notification sent", extra={"user_id": user.id, "email": user.email, "subject": subject})
        else:
            logger.warning("Email notification was not delivered", extra={"user_id": user.id, "email": user.email, "subject": subject})
        return sent
    except Exception:
        logger.exception("Email notification failed", extra={"user_id": user.id, "email": user.email, "subject": subject})
        return False
