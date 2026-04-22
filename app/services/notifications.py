from __future__ import annotations

from typing import Iterable

from sqlalchemy.orm import Session

from app.models import UserNotification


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
