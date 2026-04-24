from __future__ import annotations

import re

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.core.db import SessionLocal
from app.core.i18n import build_language_options, get_language_from_request, translate
from app.models import MatchingSettings, User, UserNotification


def _build_template_context(request: Request) -> dict:
    current_lang = get_language_from_request(request)

    def _t(key: str, **kwargs) -> str:
        return translate(current_lang, key, **kwargs)

    layout_user = None
    layout_notifications = []
    layout_unread_notifications = 0
    layout_notification_preferences = {
        "unread_messages_email": True,
        "match_events_email": True,
        "system_email": True,
    }
    layout_can_open_admin = False

    raw_user_id = request.session.get("user_id")
    try:
        user_id = int(raw_user_id) if raw_user_id is not None else None
    except (TypeError, ValueError):
        user_id = None

    if user_id:
        with SessionLocal() as db:
            layout_user = db.get(User, user_id)
            if layout_user:
                layout_notifications = [
                    {
                        "id": item.id,
                        "type": item.type,
                        "title": item.title,
                        "body": item.body or "",
                        "link": item.link or "/profile",
                        "is_read": bool(item.is_read),
                        "created_at": item.created_at,
                    }
                    for item in (
                        db.query(UserNotification)
                        .filter(UserNotification.user_id == user_id)
                        .order_by(UserNotification.created_at.desc(), UserNotification.id.desc())
                        .limit(8)
                        .all()
                    )
                ]
                layout_unread_notifications = (
                    db.query(UserNotification)
                    .filter(UserNotification.user_id == user_id, UserNotification.is_read.is_(False))
                    .count()
                )
                layout_notification_preferences = {
                    "unread_messages_email": bool(layout_user.notify_unread_messages_email),
                    "match_events_email": bool(layout_user.notify_match_events_email),
                    "system_email": bool(layout_user.notify_system_email),
                }

                matching_settings = db.query(MatchingSettings).first()
                raw_admin_emails = getattr(matching_settings, "admin_notification_emails", "") if matching_settings else ""
                admin_emails = {
                    email.strip().casefold()
                    for email in re.split(r"[\s,;]+", raw_admin_emails or "")
                    if email.strip() and "@" in email
                }
                if not admin_emails:
                    admin_emails = {"stanislav.kankin@gmail.com"}
                layout_can_open_admin = bool((layout_user.email or "").strip().casefold() in admin_emails)

    return {
        "current_lang": current_lang,
        "language_options": build_language_options(request),
        "t": _t,
        "layout_user": layout_user,
        "layout_notifications": layout_notifications,
        "layout_unread_notifications": layout_unread_notifications,
        "layout_notification_preferences": layout_notification_preferences,
        "layout_can_open_admin": layout_can_open_admin,
    }


templates = Jinja2Templates(
    directory="app/templates",
    context_processors=[_build_template_context],
)


def render_fragment(request: Request, template_name: str, **context) -> str:
    final_context = {
        "request": request,
        **_build_template_context(request),
        **context,
    }
    return templates.env.get_template(template_name).render(final_context)
