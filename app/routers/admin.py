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
from app.services.notifications import create_bulk_notifications, create_notification, send_user_email_notification
from app.utils.email_delivery import send_email

router = APIRouter()
security = HTTPBasic()


def _tr(request: Request, key: str, **kwargs) -> str:
    return translate(get_language_from_request(request), key, **kwargs)


def _send_moderation_email(user: User, *, approved: bool) -> None:
    if approved:
        subject = "Your profile was approved"
        text_body = (
            f"Hello {user.name or 'there'},\n\n"
            "Your profile was approved by the admin team.\n"
            "You can now sign in, switch your availability to Active, and start joining matching rounds.\n\n"
            "Open BlendIn: "
            f"{settings.PUBLIC_BASE_URL}/cabinet\n"
        )
    else:
        subject = "Your profile needs updates"
        text_body = (
            f"Hello {user.name or 'there'},\n\n"
            "Your BlendIn profile needs a few updates before it can be approved.\n"
            "Please sign in, update your profile details, and submit it again for review.\n\n"
            "Open BlendIn: "
            f"{settings.PUBLIC_BASE_URL}/cabinet/profile/edit\n"
        )

    send_user_email_notification(user, subject=subject, body=text_body)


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


def _dashboard_context(
    request: Request,
    db: Session,
    *,
    message: str | None = None,
    test_email_target: str = "",
    test_email_subject: str = "BlendIn SMTP test",
    broadcast_form: Optional[dict[str, str]] = None,
) -> dict[str, object]:
    users_count, matches_count, recent_users, recent_matches, pending_review_users, activity, matching_settings = _get_dashboard_data(db)
    free_ready_users = int(activity.get("available_ready_users", 0))
    can_run_matching = free_ready_users >= 2
    return {
        "request": request,
        "page_title": "BlendIn Admin",
        "users_count": users_count,
        "matches_count": matches_count,
        "message": message,
        "recent_users": recent_users,
        "recent_matches": recent_matches,
        "pending_review_users": pending_review_users,
        "activity": activity,
        "can_run_matching": can_run_matching,
        "matching_run_hint": (
            None
            if can_run_matching
            else f"You need at least 2 free ready active users to start a round. Right now: {free_ready_users}."
        ),
        "matching_settings": matching_settings,
        "matching_frequency_options": MATCHING_FREQUENCIES,
        "email_status": _get_email_status(),
        "test_email_target": test_email_target,
        "test_email_subject": test_email_subject,
        "broadcast_form": broadcast_form or {
            "audience": "active",
            "recipient_query": "",
            "subject": "",
            "body": "",
        },
    }


def _render_admin(
    request: Request,
    db: Session,
    *,
    message: str | None = None,
    test_email_target: str = "",
    test_email_subject: str = "BlendIn SMTP test",
    broadcast_form: Optional[dict[str, str]] = None,
):
    return templates.TemplateResponse(
        "admin.html",
        _dashboard_context(
            request,
            db,
            message=message,
            test_email_target=test_email_target,
            test_email_subject=test_email_subject,
            broadcast_form=broadcast_form,
        ),
    )


def _resolve_single_user(db: Session, raw_identifier: str) -> User | None:
    identifier = (raw_identifier or "").strip()
    if not identifier:
        return None

    if identifier.isdigit():
        user = db.get(User, int(identifier))
        if user and user.email:
            return user

    normalized = identifier.casefold()
    for user in db.query(User).all():
        if not user.email:
            continue
        if (user.email or "").strip().casefold() == normalized:
            return user
        if (user.username or "").strip().casefold() == normalized:
            return user
    return None


def _select_broadcast_users(db: Session, audience: str, recipient_query: str) -> list[User]:
    users = [user for user in db.query(User).order_by(User.created_at.desc()).all() if user.email]

    if audience == "all":
        return users
    if audience == "active":
        return [user for user in users if user.is_active]
    if audience == "inactive":
        return [user for user in users if not user.is_active]
    if audience == "approved":
        return [user for user in users if user.moderation_status == "approved"]
    if audience == "pending":
        return [user for user in users if user.moderation_status == "pending"]
    if audience == "single":
        user = _resolve_single_user(db, recipient_query)
        return [user] if user else []
    return []


@router.get("/")
def admin_index(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    return _render_admin(request, db)


@router.post("/")
def admin_run_round(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    activity = count_user_activity(db)
    free_ready_users = int(activity.get("available_ready_users", 0))
    if free_ready_users < 2:
        return _render_admin(
            request,
            db,
            message=f"Matching round was not started. You need at least 2 free ready active users, but right now there {'is' if free_ready_users == 1 else 'are'} {free_ready_users}.",
        )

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

    return _render_admin(request, db, message=message)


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

    return _render_admin(request, db, message=_tr(request, "admin.settings.saved"))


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

    return _render_admin(request, db, message=_tr(request, "admin.threshold.saved"))


@router.post("/email/test")
def admin_send_test_email(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
    target_email: str = Form(""),
    subject: str = Form("BlendIn SMTP test"),
):
    target_email = target_email.strip()
    subject = subject.strip() or "BlendIn SMTP test"

    if not target_email:
        return _render_admin(
            request,
            db,
            message="Enter a recipient email for the test.",
            test_email_target=target_email,
            test_email_subject=subject,
        )

    try:
        sent = send_email(
            to_email=target_email,
            subject=subject,
            text_body=(
                "This is a direct test email from BlendIn.\n\n"
                "If you received it, SMTP delivery is working.\n"
            ),
        )
    except Exception:
        return _render_admin(
            request,
            db,
            message=f"Test email to {target_email} failed. Check server logs for the SMTP error.",
            test_email_target=target_email,
            test_email_subject=subject,
        )

    message = (
        f"Test email sent to {target_email}."
        if sent
        else "SMTP is not configured yet. Fill in SMTP settings and try again."
    )
    return _render_admin(
        request,
        db,
        message=message,
        test_email_target=target_email,
        test_email_subject=subject,
    )


@router.post("/email/broadcast")
def admin_send_broadcast(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
    audience: str = Form("active"),
    recipient_query: str = Form(""),
    subject: str = Form(""),
    body: str = Form(""),
):
    subject = subject.strip()
    body = body.strip()
    recipient_query = recipient_query.strip()
    broadcast_form = {
        "audience": audience,
        "recipient_query": recipient_query,
        "subject": subject,
        "body": body,
    }

    if not subject or not body:
        return _render_admin(
            request,
            db,
            message="Broadcast subject and message text are required.",
            broadcast_form=broadcast_form,
        )

    recipients = _select_broadcast_users(db, audience, recipient_query)
    if not recipients:
        return _render_admin(
            request,
            db,
            message="No recipients matched this broadcast filter.",
            broadcast_form=broadcast_form,
        )

    create_bulk_notifications(
        db,
        user_ids=[user.id for user in recipients],
        type="broadcast",
        title=subject,
        body=body,
        link="/cabinet",
    )
    db.commit()

    sent_count = 0
    sent_recipients: list[str] = []
    for user in recipients:
        if send_user_email_notification(user, subject=subject, body=body):
            sent_count += 1
            sent_recipients.append(user.email)

    skipped_count = len(recipients) - sent_count
    recipient_preview = ", ".join(sent_recipients[:5])
    if len(sent_recipients) > 5:
        recipient_preview += f" and {len(sent_recipients) - 5} more"

    if sent_count:
        message = f"Broadcast sent to {sent_count} of {len(recipients)} selected users."
        if recipient_preview:
            message += f" Recipients: {recipient_preview}."
        if skipped_count:
            message += f" Skipped: {skipped_count}."
    else:
        message = "Broadcast did not send any emails. Check SMTP settings, recipient addresses, or server logs."

    return _render_admin(request, db, message=message, broadcast_form={"audience": audience, "recipient_query": "", "subject": "", "body": ""})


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
        user.is_active = True
        create_notification(
            db,
            user_id=user.id,
            type="moderation",
            title="Profile approved",
            body="Your profile was approved by an admin. Your availability is now active.",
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
