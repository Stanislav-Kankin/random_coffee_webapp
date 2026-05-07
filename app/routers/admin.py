import re
import secrets
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Form, status
from fastapi.responses import JSONResponse, RedirectResponse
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
from app.utils.email_delivery import check_smtp_connection, get_smtp_status, send_email_with_retry
from app.utils.rate_limit import rate_limiter

router = APIRouter()
security = HTTPBasic()
DEFAULT_ADMIN_NOTIFICATION_EMAILS = ("stanislav.kankin@gmail.com",)
ADMIN_CSRF_SESSION_KEY = "admin_csrf_token"


def _tr(request: Request, key: str, **kwargs) -> str:
    return translate(get_language_from_request(request), key, **kwargs)


def _parse_email_list(raw: str | None) -> list[str]:
    emails: list[str] = []
    seen: set[str] = set()
    for chunk in re.split(r"[\s,;]+", raw or ""):
        email = chunk.strip()
        if not email or "@" not in email:
            continue
        lowered = email.casefold()
        if lowered in seen:
            continue
        seen.add(lowered)
        emails.append(email)
    return emails


def _emails_to_text(emails: list[str]) -> str:
    return "\n".join(emails)


def _get_admin_notification_emails_text(matching_settings) -> str:
    emails = _parse_email_list(getattr(matching_settings, "admin_notification_emails", ""))
    if not emails:
        emails = list(DEFAULT_ADMIN_NOTIFICATION_EMAILS)
    return _emails_to_text(emails)


def _send_moderation_email(user: User, *, approved: bool) -> None:
    if approved:
        subject = "Your profile was approved"
        text_body = (
            f"Hello {user.name or 'there'},\n\n"
            "Your profile was approved by the admin team.\n"
            "You can now sign in, switch your availability to Active, and start joining matching rounds.\n\n"
            "Open MeetIn: "
            f"{settings.PUBLIC_BASE_URL}/profile\n"
        )
    else:
        subject = "Your profile needs updates"
        text_body = (
            f"Hello {user.name or 'there'},\n\n"
            "Your MeetIn profile needs a few updates before it can be approved.\n"
            "Please sign in, update your profile details, and submit it again for review.\n\n"
            "Open MeetIn: "
            f"{settings.PUBLIC_BASE_URL}/profile/edit\n"
        )

    send_user_email_notification(user, subject=subject, body=text_body, preference_key="notify_system_email")


def get_current_admin(request: Request, credentials: HTTPBasicCredentials = Depends(security)) -> str:
    client_ip = (request.client.host if request.client else "unknown").strip() or "unknown"
    rate_key = f"admin-login:{client_ip}"
    limited, retry_after = rate_limiter.is_limited(
        rate_key,
        limit=settings.ADMIN_RATE_LIMIT_MAX_ATTEMPTS,
        window_seconds=settings.ADMIN_RATE_LIMIT_WINDOW_SECONDS,
    )
    if limited:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many admin sign-in attempts. Retry in about {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )

    if credentials.username not in ADMIN_CREDENTIALS:
        rate_limiter.record_failure(rate_key, window_seconds=settings.ADMIN_RATE_LIMIT_WINDOW_SECONDS)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )

    correct_password = ADMIN_CREDENTIALS[credentials.username]
    if not secrets.compare_digest(credentials.password, correct_password):
        rate_limiter.record_failure(rate_key, window_seconds=settings.ADMIN_RATE_LIMIT_WINDOW_SECONDS)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )

    rate_limiter.clear(rate_key)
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


def _get_admin_csrf_token(request: Request) -> str:
    token = request.session.get(ADMIN_CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        request.session[ADMIN_CSRF_SESSION_KEY] = token
    return token


def _ensure_admin_csrf(request: Request, csrf_token: str) -> None:
    expected = _get_admin_csrf_token(request)
    provided = (csrf_token or "").strip()
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid CSRF token")


def _get_email_status() -> dict[str, object]:
    smtp_status = get_smtp_status()
    return {
        "enabled": settings.smtp_enabled,
        "host": settings.SMTP_HOST,
        "from_email": settings.SMTP_FROM_EMAIL,
        "delay_seconds": settings.MESSAGE_EMAIL_DELAY_SECONDS,
        "poll_seconds": settings.MESSAGE_EMAIL_POLL_SECONDS,
        "uses_tls": settings.SMTP_USE_TLS,
        "uses_ssl": settings.SMTP_USE_SSL,
        "ok": smtp_status.get("ok"),
        "checked_at": smtp_status.get("checked_at"),
        "error": smtp_status.get("error"),
        "auth_error": smtp_status.get("auth_error"),
    }


def _list_broadcast_users(db: Session) -> list[User]:
    users = (
        db.query(User)
        .filter(User.email.is_not(None))
        .order_by(User.created_at.desc(), User.id.desc())
        .all()
    )
    return [user for user in users if (user.email or "").strip()]


def _dashboard_context(
    request: Request,
    db: Session,
    *,
    message: str | None = None,
    test_email_target: str = "",
    test_email_subject: str = "MeetIn SMTP test",
    broadcast_form: Optional[dict[str, object]] = None,
    admin_notification_emails_text: str | None = None,
) -> dict[str, object]:
    users_count, matches_count, recent_users, recent_matches, pending_review_users, activity, matching_settings = _get_dashboard_data(db)
    free_ready_users = int(activity.get("available_ready_users", 0))
    can_run_matching = free_ready_users >= 2
    broadcast_users = _list_broadcast_users(db)
    return {
        "request": request,
        "admin_csrf_token": _get_admin_csrf_token(request),
        "page_title": "MeetIn Admin",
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
        "broadcast_users": broadcast_users,
        "admin_notification_emails_text": admin_notification_emails_text or _get_admin_notification_emails_text(matching_settings),
        "broadcast_form": broadcast_form or {
            "audience": "all",
            "selected_user_ids": [],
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
    test_email_subject: str = "MeetIn SMTP test",
    broadcast_form: Optional[dict[str, object]] = None,
    admin_notification_emails_text: str | None = None,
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
            admin_notification_emails_text=admin_notification_emails_text,
        ),
    )


def _normalize_selected_user_ids(raw_values: list[str]) -> list[int]:
    selected_user_ids: list[int] = []
    seen: set[int] = set()
    for raw in raw_values:
        value = (raw or "").strip()
        if not value or not value.isdigit():
            continue
        user_id = int(value)
        if user_id in seen:
            continue
        seen.add(user_id)
        selected_user_ids.append(user_id)
    return selected_user_ids


def _select_broadcast_users(db: Session, audience: str, selected_user_ids: list[int]) -> list[User]:
    users = _list_broadcast_users(db)

    if selected_user_ids:
        lookup = {user.id: user for user in users}
        return [lookup[user_id] for user_id in selected_user_ids if user_id in lookup]

    if audience == "all":
        return users
    if audience == "active":
        return [user for user in users if user.is_active]
    if audience == "inactive":
        return [user for user in users if not user.is_active]
    return []


def _snapshot_broadcast_recipients(users: list[User]) -> list[dict[str, object]]:
    snapshot: list[dict[str, object]] = []
    seen_emails: set[str] = set()
    for user in users:
        email = (user.email or "").strip()
        if not email:
            continue
        lowered = email.casefold()
        if lowered in seen_emails:
            continue
        seen_emails.add(lowered)
        snapshot.append(
            {
                "user_id": user.id,
                "email": email,
                "name": (user.name or "").strip(),
            }
        )
    return snapshot


@router.get("/")
def admin_index(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    return _render_admin(request, db)


@router.get("/smtp-status")
def admin_smtp_status(admin: str = Depends(get_current_admin)):
    ok = check_smtp_connection()
    smtp_status = get_smtp_status()
    return JSONResponse(
        {
            "smtp_ok": ok,
            "checked_at": smtp_status.get("checked_at"),
            "error": smtp_status.get("error"),
            "auth_error": smtp_status.get("auth_error"),
        }
    )


@router.post("/")
def admin_run_round(
    request: Request,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    _ensure_admin_csrf(request, csrf_token)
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
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
    schedule_enabled: Optional[str] = Form(default=None),
    frequency: str = Form("weekly"),
    start_at: str = Form(""),
):
    _ensure_admin_csrf(request, csrf_token)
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
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
    threshold_enabled: Optional[str] = Form(default=None),
    min_active_users: int = Form(10),
):
    _ensure_admin_csrf(request, csrf_token)
    matching_settings = get_matching_settings(db)
    matching_settings.threshold_enabled = bool(threshold_enabled)
    matching_settings.min_active_users = max(2, min_active_users)
    db.commit()

    return _render_admin(request, db, message=_tr(request, "admin.threshold.saved"))


@router.post("/email/test")
def admin_send_test_email(
    request: Request,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
    target_email: str = Form(""),
    subject: str = Form("MeetIn SMTP test"),
):
    _ensure_admin_csrf(request, csrf_token)
    target_email = target_email.strip()
    subject = subject.strip() or "MeetIn SMTP test"

    if not target_email:
        return _render_admin(
            request,
            db,
            message="Enter a recipient email for the test.",
            test_email_target=target_email,
            test_email_subject=subject,
        )

    try:
        sent = send_email_with_retry(
            to_email=target_email,
            subject=subject,
            text_body=(
                "This is a direct test email from MeetIn.\n\n"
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
        else "Test email was not delivered. Check SMTP status and server logs."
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
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
    audience: str = Form("all"),
    selected_user_ids: list[str] = Form([]),
    subject: str = Form(""),
    body: str = Form(""),
):
    _ensure_admin_csrf(request, csrf_token)
    subject = subject.strip()
    body = body.strip()
    normalized_selected_ids = _normalize_selected_user_ids(selected_user_ids)
    broadcast_form = {
        "audience": audience,
        "selected_user_ids": normalized_selected_ids,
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

    recipients = _select_broadcast_users(db, audience, normalized_selected_ids)
    if not recipients:
        return _render_admin(
            request,
            db,
            message="No recipients matched this broadcast filter.",
            broadcast_form=broadcast_form,
        )

    recipient_snapshot = _snapshot_broadcast_recipients(recipients)
    if not recipient_snapshot:
        return _render_admin(
            request,
            db,
            message="No recipients with valid email addresses matched this broadcast filter.",
            broadcast_form=broadcast_form,
        )

    create_bulk_notifications(
        db,
        user_ids=[int(item["user_id"]) for item in recipient_snapshot],
        type="broadcast",
        title=subject,
        body=body,
        link="/profile",
    )
    db.commit()

    sent_count = 0
    sent_recipients: list[str] = []
    for recipient in recipient_snapshot:
        try:
            sent = send_email_with_retry(
                to_email=str(recipient["email"]),
                subject=subject,
                text_body=body,
            )
        except Exception:
            sent = False
        if sent:
            sent_count += 1
            sent_recipients.append(str(recipient["email"]))

    skipped_count = len(recipient_snapshot) - sent_count
    recipient_preview = ", ".join(sent_recipients[:5])
    if len(sent_recipients) > 5:
        recipient_preview += f" and {len(sent_recipients) - 5} more"

    if sent_count:
        target_label = (
            f"{len(normalized_selected_ids)} manually selected users"
            if normalized_selected_ids
            else {
                "all": "all users with email",
                "active": "active users",
                "inactive": "inactive users",
            }.get(audience, "selected users")
        )
        message = f"Broadcast sent to {sent_count} of {len(recipient_snapshot)} recipients in {target_label}."
        if recipient_preview:
            message += f" Recipients: {recipient_preview}."
        if skipped_count:
            message += f" Skipped: {skipped_count}."
    else:
        message = "Broadcast did not send any emails. Check SMTP settings, recipient addresses, or server logs."

    return _render_admin(
        request,
        db,
        message=message,
        broadcast_form={"audience": audience, "selected_user_ids": [], "subject": "", "body": ""},
    )


@router.post("/settings/admin-emails")
def admin_save_admin_emails(
    request: Request,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
    admin_notification_emails: str = Form(""),
):
    _ensure_admin_csrf(request, csrf_token)
    matching_settings = get_matching_settings(db)
    emails = _parse_email_list(admin_notification_emails)
    if not emails:
        emails = list(DEFAULT_ADMIN_NOTIFICATION_EMAILS)
    matching_settings.admin_notification_emails = _emails_to_text(emails)
    db.commit()
    return _render_admin(
        request,
        db,
        message=f"Saved {len(emails)} admin notification email(s).",
        admin_notification_emails_text=matching_settings.admin_notification_emails,
    )


@router.post("/users/{user_id}/approve")
def admin_approve_user(
    user_id: int,
    request: Request,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    _ensure_admin_csrf(request, csrf_token)
    user = db.get(User, user_id)
    if user:
        user.moderation_status = "approved"
        user.moderation_reviewed_at = datetime.now(timezone.utc)
        user.moderation_note = None
        user.is_active = bool(user.email_verified_at)
        create_notification(
            db,
            user_id=user.id,
            type="moderation",
            title="Profile approved",
            body="Your profile was approved by an admin. Your availability is now active.",
            link="/profile",
        )
        db.commit()
        _send_moderation_email(user, approved=True)
    return RedirectResponse(url="/admin", status_code=303)


@router.post("/users/{user_id}/reject")
def admin_reject_user(
    user_id: int,
    request: Request,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    _ensure_admin_csrf(request, csrf_token)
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
            link="/profile/edit",
        )
        db.commit()
        _send_moderation_email(user, approved=False)
    return RedirectResponse(url="/admin", status_code=303)
