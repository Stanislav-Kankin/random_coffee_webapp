import secrets
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Form, status
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy.orm import Session

from app.core.config import ADMIN_CREDENTIALS, settings
from app.core.db import get_db
from app.core.i18n import get_language_from_request, translate
from app.core.templating import templates
from app.models import Match, User
from app.services.matching import (
    MATCHING_FREQUENCIES,
    count_user_activity,
    get_matching_settings,
    next_scheduled_time,
    run_matching_round,
)
from app.services.notifications import create_notification
from app.utils.email_delivery import send_email

router = APIRouter()
security = HTTPBasic()


def _tr(request: Request, key: str, **kwargs) -> str:
    return translate(get_language_from_request(request), key, **kwargs)


def _send_moderation_email(user: User, *, approved: bool) -> None:
    if not user.email:
        return

    if approved:
        subject = "Your MixIn profile was approved"
        text_body = (
            f"Hello {user.name or 'there'},\n\n"
            "Your MixIn profile was approved by the admin team.\n"
            "You can now sign in, switch your availability to Active, and start joining matching rounds.\n\n"
            "Open MixIn: "
            f"{settings.PUBLIC_BASE_URL}/cabinet\n"
        )
    else:
        subject = "Your MixIn profile needs updates"
        text_body = (
            f"Hello {user.name or 'there'},\n\n"
            "Your MixIn profile needs a few updates before it can be approved.\n"
            "Please sign in, update your profile details, and submit it again for review.\n\n"
            "Open MixIn: "
            f"{settings.PUBLIC_BASE_URL}/cabinet/profile/edit\n"
        )

    try:
        send_email(to_email=user.email, subject=subject, text_body=text_body)
    except Exception:
        # Email delivery is best-effort here: moderation itself must still succeed.
        pass


def get_current_admin(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    if credentials.username not in ADMIN_CREDENTIALS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )

    correct_password = ADMIN_CREDENTIALS[credentials.username]
    if not secrets.compare_digest(credentials.password, correct_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )

    return credentials.username


def _get_dashboard_data(db: Session):
    users_count = db.query(User).count()
    matches_count = db.query(Match).count()

    recent_users = (
        db.query(User)
        .order_by(User.created_at.desc())
        .limit(10)
        .all()
    )

    recent_matches = (
        db.query(Match)
        .order_by(Match.created_at.desc())
        .limit(10)
        .all()
    )
    pending_review_users = (
        db.query(User)
        .filter(User.moderation_status == "pending")
        .order_by(User.moderation_submitted_at.desc(), User.created_at.desc())
        .limit(20)
        .all()
    )

    activity = count_user_activity(db)
    settings = get_matching_settings(db)

    return users_count, matches_count, recent_users, recent_matches, pending_review_users, activity, settings


def _get_email_status() -> dict[str, object]:
    return {
        "enabled": settings.smtp_enabled,
        "host": settings.SMTP_HOST,
        "from_email": settings.SMTP_FROM_EMAIL,
        "delay_seconds": settings.MESSAGE_EMAIL_DELAY_SECONDS,
        "poll_seconds": settings.MESSAGE_EMAIL_POLL_SECONDS,
        "uses_tls": settings.SMTP_USE_TLS,
        "uses_ssl": settings.SMTP_USE_SSL,
    }


@router.get("/")
def admin_index(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    users_count, matches_count, recent_users, recent_matches, pending_review_users, activity, matching_settings = _get_dashboard_data(db)

    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "page_title": "MixIn Admin",
            "users_count": users_count,
            "matches_count": matches_count,
            "message": None,
            "recent_users": recent_users,
            "recent_matches": recent_matches,
            "pending_review_users": pending_review_users,
            "activity": activity,
            "matching_settings": matching_settings,
            "matching_frequency_options": MATCHING_FREQUENCIES,
            "email_status": _get_email_status(),
        },
    )


@router.post("/")
def admin_run_round(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    result = run_matching_round(db, source="manual")
    matching_settings = get_matching_settings(db)
    now = datetime.now(timezone.utc)
    matching_settings.last_run_at = now
    matching_settings.last_result = (
        f"created={result['created_pairs']};ready={result['ready_users']};available={result['available_users']}"
    )
    if matching_settings.auto_enabled:
        matching_settings.next_run_at = next_scheduled_time(now, matching_settings.frequency)
    db.commit()

    if result["created_pairs"]:
        message = _tr(
            request,
            "admin.round.success",
            created_pairs=result["created_pairs"],
            ready_users=result["ready_users"],
            available_users=result["available_users"],
        )
    else:
        message = _tr(
            request,
            "admin.round.none",
            ready_users=result["ready_users"],
            busy_users=result["busy_users"],
            cooldown_skips=result["cooldown_skips"],
        )

    users_count, matches_count, recent_users, recent_matches, pending_review_users, activity, matching_settings = _get_dashboard_data(db)

    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "page_title": "MixIn Admin",
            "users_count": users_count,
            "matches_count": matches_count,
            "message": message,
            "recent_users": recent_users,
            "recent_matches": recent_matches,
            "pending_review_users": pending_review_users,
            "activity": activity,
            "matching_settings": matching_settings,
            "matching_frequency_options": MATCHING_FREQUENCIES,
            "email_status": _get_email_status(),
        },
    )


@router.post("/settings/schedule")
def admin_update_schedule(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
    schedule_enabled: Optional[str] = Form(default=None),
    frequency: str = Form("weekly"),
    start_at: str = Form(""),
):
    matching_settings = get_matching_settings(db)
    matching_settings.auto_enabled = bool(schedule_enabled)
    matching_settings.frequency = frequency if frequency in MATCHING_FREQUENCIES else "weekly"

    if start_at.strip():
        try:
            matching_settings.next_run_at = datetime.fromisoformat(start_at.strip())
        except ValueError:
            matching_settings.next_run_at = next_scheduled_time(datetime.now(timezone.utc), matching_settings.frequency)
    elif matching_settings.auto_enabled:
        anchor = matching_settings.last_run_at or datetime.now(timezone.utc)
        matching_settings.next_run_at = next_scheduled_time(anchor, matching_settings.frequency)
    else:
        matching_settings.next_run_at = None

    db.commit()

    users_count, matches_count, recent_users, recent_matches, pending_review_users, activity, matching_settings = _get_dashboard_data(db)
    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "page_title": "MixIn Admin",
            "users_count": users_count,
            "matches_count": matches_count,
            "message": _tr(request, "admin.settings.saved"),
            "recent_users": recent_users,
            "recent_matches": recent_matches,
            "pending_review_users": pending_review_users,
            "activity": activity,
            "matching_settings": matching_settings,
            "matching_frequency_options": MATCHING_FREQUENCIES,
            "email_status": _get_email_status(),
        },
    )


@router.post("/settings/threshold")
def admin_update_threshold(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
    threshold_enabled: Optional[str] = Form(default=None),
    min_active_users: int = Form(10),
):
    matching_settings = get_matching_settings(db)
    matching_settings.threshold_enabled = bool(threshold_enabled)
    matching_settings.min_active_users = max(2, min_active_users)
    db.commit()

    users_count, matches_count, recent_users, recent_matches, pending_review_users, activity, matching_settings = _get_dashboard_data(db)
    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "page_title": "MixIn Admin",
            "users_count": users_count,
            "matches_count": matches_count,
            "message": _tr(request, "admin.threshold.saved"),
            "recent_users": recent_users,
            "recent_matches": recent_matches,
            "pending_review_users": pending_review_users,
            "activity": activity,
            "matching_settings": matching_settings,
            "matching_frequency_options": MATCHING_FREQUENCIES,
            "email_status": _get_email_status(),
        },
    )


@router.post("/users/{user_id}/approve")
def admin_approve_user(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    user = db.get(User, user_id)
    if user:
        user.moderation_status = "approved"
        user.moderation_reviewed_at = datetime.now(timezone.utc)
        user.moderation_note = None
        create_notification(
            db,
            user_id=user.id,
            type="moderation",
            title="Profile approved",
            body="Your MixIn profile was approved by an admin. You can now switch your availability to active.",
            link="/cabinet",
        )
        db.commit()
        _send_moderation_email(user, approved=True)
    return RedirectResponse(url="/admin", status_code=303)


@router.post("/users/{user_id}/reject")
def admin_reject_user(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    user = db.get(User, user_id)
    if user:
        user.moderation_status = "rejected"
        user.moderation_reviewed_at = datetime.now(timezone.utc)
        user.is_active = False
        create_notification(
            db,
            user_id=user.id,
            type="moderation",
            title="Profile needs updates",
            body="An admin asked you to review your profile before it can become active.",
            link="/cabinet/profile/edit",
        )
        db.commit()
        _send_moderation_email(user, approved=False)
    return RedirectResponse(url="/admin", status_code=303)
