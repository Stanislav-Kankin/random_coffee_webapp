import json
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.i18n import get_language_from_request, translate
from app.core.db import get_db
from app.core.templating import render_fragment, templates
from app.models import Match, MatchMessage, MatchParticipantState, MatchRequest, User, UserNotification
from app.services.matching import (
    cancel_match_request_queue,
    get_matching_settings,
    get_user_pending_request,
    is_profile_ready,
    join_match_request_queue,
)
from app.services.notifications import create_notification, send_user_email_notification
from app.utils.account_tokens import (
    TOKEN_PURPOSE_EMAIL_VERIFY,
    TOKEN_PURPOSE_PASSWORD_RESET,
    TOKEN_TTL_MINUTES,
    create_account_token,
    find_active_token,
    invalidate_active_tokens,
)
from app.utils.email_delivery import send_email_with_retry
from app.utils.rate_limit import rate_limiter
from app.utils.linkedin_oauth import (
    build_authorization_url,
    build_state_token,
    exchange_code_for_token,
    fetch_profile_details,
    fetch_userinfo,
)
from app.utils.auth import hash_password, verify_password

router = APIRouter()

LEGACY_USER_COOKIE = "rc_user_id"
LINKEDIN_STATE_SESSION_KEY = "linkedin_oauth_state"
LINKEDIN_PREFILL_SESSION_KEY = "linkedin_prefill"
PROFILE_NUDGE_SESSION_KEY = "profile_nudge_once"
MODERATION_SUBMITTED_SESSION_KEY = "moderation_submitted_once"
PROFILE_ACTIVATED_SESSION_KEY = "profile_activated_once"
EMAIL_VERIFICATION_SENT_SESSION_KEY = "email_verification_sent_once"
EMAIL_VERIFICATION_FAILED_SESSION_KEY = "email_verification_failed_once"
EMAIL_VERIFICATION_RATE_LIMITED_SESSION_KEY = "email_verification_rate_limited_once"
EMAIL_VERIFIED_SESSION_KEY = "email_verified_once"
PASSWORD_RESET_SENT_SESSION_KEY = "password_reset_sent_once"
PASSWORD_RESET_DONE_SESSION_KEY = "password_reset_done_once"
USERNAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
PASSWORD_SPECIAL_CHARS = "!@#$%^&*_.-?"
ALLOWED_COMMUNICATIONS = {"video"}
STATUS_OPTIONS = {"active", "inactive"}
ALLOWED_AVATAR_CONTENT_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
ALLOWED_AVATAR_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_MESSAGE_ATTACHMENT_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".pdf",
    ".txt",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".zip",
    ".rar",
    ".csv",
}
DEFAULT_VIDEO_PLATFORM = "Zoom / Google Meet"
VIDEO_ROOM_READY_SYSTEM_MARKER = "[[blendin:video-room-ready]]"
EMAIL_RESEND_RATE_LIMIT_SECONDS = 300
ONBOARDING_GOAL_OPTIONS = (
    "meaningful_conversations",
    "professional_network",
    "business_partners",
    "clients_and_sales",
    "career_growth",
    "knowledge_exchange",
)
INTEREST_OPTIONS = (
    "AI",
    "Startups",
    "Sales",
    "Marketing",
    "Product",
    "Design",
    "Engineering",
    "HR",
    "Recruiting",
    "Finance",
    "Investing",
    "SaaS",
    "E-commerce",
    "Leadership",
    "Public speaking",
    "Books",
    "Travel",
    "Sport",
)


def _tr(request: Request, key: str, **kwargs) -> str:
    return translate(get_language_from_request(request), key, **kwargs)


def _get_user(db: Session, user_id: Optional[int]) -> Optional[User]:
    if not user_id:
        return None
    return db.get(User, user_id)


def _get_current_user(request: Request, db: Session) -> Optional[User]:
    raw_user_id = request.session.get("user_id")
    if raw_user_id is None:
        return None

    try:
        user_id = int(raw_user_id)
    except (TypeError, ValueError):
        request.session.clear()
        return None

    user = _get_user(db, user_id)
    if not user:
        request.session.clear()
    return user


def _redirect_to_cabinet() -> RedirectResponse:
    response = RedirectResponse(url="/profile", status_code=303)
    response.delete_cookie(LEGACY_USER_COOKIE)
    return response


def _profile_url(path: str = "") -> str:
    normalized = path if path.startswith("/") else f"/{path}" if path else ""
    return f"{settings.PUBLIC_BASE_URL}/profile{normalized}"


def _email_is_verified(user: Optional[User]) -> bool:
    return bool(user and user.email and user.email_verified_at)


def _render_auth_message(
    request: Request,
    *,
    title: str,
    body: str,
    tone: str = "info",
    status_code: int = 200,
):
    return templates.TemplateResponse(
        "auth_message.html",
        {
            "request": request,
            "page_title": title,
            "title": title,
            "body": body,
            "tone": tone,
        },
        status_code=status_code,
    )


def _admin_emails(db: Session) -> set[str]:
    matching_settings = get_matching_settings(db)
    raw_emails = getattr(matching_settings, "admin_notification_emails", "") or ""
    result: set[str] = set()
    for chunk in re.split(r"[\s,;]+", raw_emails):
        email = chunk.strip()
        if email and "@" in email:
            result.add(email.casefold())
    if not result:
        result.add("stanislav.kankin@gmail.com")
    return result


def _user_can_open_admin(db: Session, user: Optional[User]) -> bool:
    if not user or not (user.email or "").strip():
        return False
    return user.email.strip().casefold() in _admin_emails(db)


def _notification_preferences(user: Optional[User]) -> Dict[str, bool]:
    return {
        "unread_messages_email": bool(getattr(user, "notify_unread_messages_email", True)),
        "match_events_email": bool(getattr(user, "notify_match_events_email", True)),
        "system_email": bool(getattr(user, "notify_system_email", True)),
    }


def _profile_completion_state(user: User) -> List[Dict[str, Any]]:
    return [
        {
            "key": "photo",
            "done": bool((user.avatar_path or user.linkedin_avatar_url or "").strip()),
        },
        {
            "key": "name",
            "done": bool((user.name or "").strip()),
        },
        {
            "key": "goals",
            "done": len(_build_goal_tags(user)) > 0,
        },
        {
            "key": "interests",
            "done": len(_build_interest_tags(user)) > 0,
        },
        {
            "key": "linkedin",
            "done": bool((user.linkedin_url or "").strip()),
        },
        {
            "key": "city",
            "done": bool((user.city or "").strip()),
        },
        {
            "key": "profession",
            "done": bool((user.profession or "").strip()),
        },
        {
            "key": "about",
            "done": bool((user.about or "").strip()),
        },
    ]


def _profile_completion_value(user: User) -> int:
    items = _profile_completion_state(user)
    return int(round((sum(1 for item in items if item["done"]) / len(items)) * 100))


def _build_profile_completion(request: Request, user: User) -> Dict[str, Any]:
    items = [
        {
            **item,
            "label": _tr(request, f"cabinet.profile.progress.{item['key']}"),
        }
        for item in _profile_completion_state(user)
    ]
    percent = int(round((sum(1 for item in items if item["done"]) / len(items)) * 100))

    if percent < 40:
        tone = "red"
    elif percent < 75:
        tone = "amber"
    else:
        tone = "green"

    return {
        "percent": percent,
        "tone": tone,
        "items": items,
        "missing_labels": [str(item["label"]) for item in items if not item["done"]],
    }


def _build_moderation_state(request: Request, user: User, profile_completion: Dict[str, Any]) -> Dict[str, Any]:
    status = (user.moderation_status or "draft").strip().lower() or "draft"
    email_verified = _email_is_verified(user)
    status_map = {
        "draft": {
            "label": _tr(request, "cabinet.moderation.draft"),
            "chip_class": "border-amber-300/35 bg-amber-300/12 text-amber-700",
            "hint": _tr(request, "cabinet.moderation.draft_hint"),
        },
        "pending": {
            "label": _tr(request, "cabinet.moderation.pending"),
            "chip_class": "border-sky-300/35 bg-sky-300/12 text-sky-700",
            "hint": _tr(request, "cabinet.moderation.pending_hint"),
        },
        "approved": {
            "label": _tr(request, "cabinet.moderation.approved"),
            "chip_class": "border-emerald-300/35 bg-emerald-300/12 text-emerald-700",
            "hint": _tr(request, "cabinet.moderation.approved_hint"),
        },
        "rejected": {
            "label": _tr(request, "cabinet.moderation.rejected"),
            "chip_class": "border-red-300/35 bg-red-100/80 text-red-700",
            "hint": _tr(request, "cabinet.moderation.rejected_hint"),
        },
    }
    meta = status_map.get(status, status_map["draft"])
    hint = meta["hint"]
    if not email_verified:
        hint = "Confirm your email to activate your profile for matching."
    elif status != "approved" and profile_completion.get("percent") == 100:
        hint = "Your profile is complete. It will become active automatically after email confirmation."
    return {
        "value": status,
        "label": meta["label"],
        "chip_class": meta["chip_class"],
        "hint": hint,
        "can_submit": email_verified and profile_completion.get("percent") == 100 and status in {"draft", "rejected"},
        "is_approved": status == "approved",
        "needs_completion": profile_completion.get("percent") < 100,
        "email_verified": email_verified,
        "needs_email_verification": not email_verified,
        "note": (user.moderation_note or "").strip(),
    }


def _maybe_queue_profile_nudge(request: Request, user: User) -> None:
    completion = _profile_completion_value(user)
    if completion < 100:
        request.session[PROFILE_NUDGE_SESSION_KEY] = True


def _activate_user_for_matching(user: User) -> bool:
    if not _email_is_verified(user) or _profile_completion_value(user) < 100:
        return False

    was_active = user.is_active and (user.moderation_status or "draft") == "approved"
    now = datetime.now(timezone.utc)
    user.moderation_status = "approved"
    user.moderation_submitted_at = user.moderation_submitted_at or now
    user.moderation_reviewed_at = now
    user.moderation_note = None
    user.is_active = True
    return not was_active


def _send_profile_activated_email(user: User) -> None:
    if not (user.email or "").strip():
        return
    send_user_email_notification(
        user,
        subject="Your MeetIn profile is active",
        body=(
            f"Hello {user.name or 'there'},\n\n"
            "Your email is confirmed and your MeetIn profile is active.\n"
            "You can now appear in matching rounds when there is another compatible active profile.\n\n"
            f"{_profile_url()}\n"
        ),
    )


def _send_email_verification(db: Session, user: User) -> bool:
    if not (user.email or "").strip():
        return False

    token, raw_token = create_account_token(db, user, purpose=TOKEN_PURPOSE_EMAIL_VERIFY)
    db.commit()

    verify_url = f"{_profile_url('/email/verify')}?token={raw_token}"
    now = datetime.now(timezone.utc)
    sent = send_email_with_retry(
        to_email=user.email,
        subject="Confirm your MeetIn email",
        text_body=(
            f"Hello {user.name or 'there'},\n\n"
            "Please confirm this email address for your MeetIn account.\n"
            f"This link is valid for {TOKEN_TTL_MINUTES} minutes:\n\n"
            f"{verify_url}\n\n"
            "After confirmation, your completed profile will become active for matching.\n"
        ),
    )
    user.confirmation_email_sent_at = now
    if not sent:
        token.consumed_at = now
    db.commit()
    return sent


def _confirmation_email_retry_after_seconds(user: User) -> int:
    last_sent_at = _normalize_dt(getattr(user, "confirmation_email_sent_at", None))
    if not last_sent_at:
        return 0
    elapsed = (datetime.now(timezone.utc) - last_sent_at).total_seconds()
    retry_after = EMAIL_RESEND_RATE_LIMIT_SECONDS - int(elapsed)
    return max(0, retry_after)


def _send_password_reset_email(db: Session, user: User) -> bool:
    if not (user.email or "").strip():
        return False

    token, raw_token = create_account_token(db, user, purpose=TOKEN_PURPOSE_PASSWORD_RESET)
    db.commit()

    reset_url = f"{_profile_url('/password/reset')}?token={raw_token}"
    sent = send_email_with_retry(
        to_email=user.email,
        subject="Reset your MeetIn password",
        text_body=(
            f"Hello {user.name or 'there'},\n\n"
            "Use this link to set a new MeetIn password.\n"
            f"This link is valid for {TOKEN_TTL_MINUTES} minutes:\n\n"
            f"{reset_url}\n\n"
            "If you did not request this, you can ignore this email.\n"
        ),
    )
    if not sent:
        token.consumed_at = datetime.now(timezone.utc)
        db.commit()
    return sent


def _send_pre_registration_email(user: User) -> None:
    if not (user.email or "").strip():
        return
    send_user_email_notification(
        user,
        subject="Thank you for your MeetIn pre-registration",
        body=(
            f"Hello {user.name or 'there'},\n\n"
            "Thank you for starting your MeetIn profile.\n"
            "Your pre-registration is saved, and you can continue it any time from your cabinet.\n"
            "To unlock moderation and matching, please complete your profile to 100%.\n\n"
            f"{_profile_url('/profile/edit')}\n"
        ),
    )


def _notify_admins_about_candidate(db: Session, user: User) -> None:
    matching_settings = get_matching_settings(db)
    raw_emails = getattr(matching_settings, "admin_notification_emails", "") or ""
    recipients = []
    seen = set()
    for chunk in re.split(r"[\s,;]+", raw_emails):
        email = chunk.strip()
        if not email or "@" not in email:
            continue
        lowered = email.casefold()
        if lowered in seen:
            continue
        seen.add(lowered)
        recipients.append(email)

    if not recipients:
        recipients = ["stanislav.kankin@gmail.com"]

    for admin_email in recipients:
        send_email_with_retry(
            to_email=admin_email,
            subject="New candidate waiting for review",
            text_body=(
                "A new MeetIn profile reached 100% completion and is waiting for moderation.\n\n"
                f"Name: {user.name}\n"
                f"Email: {user.email or '-'}\n"
                f"Username: {user.username or '-'}\n"
                f"City: {user.city or '-'}\n"
                f"Role: {user.profession or '-'}\n"
                f"LinkedIn: {user.linkedin_url or '-'}\n\n"
                f"Review now: {settings.PUBLIC_BASE_URL}/admin\n"
            ),
        )


def _normalize_username(raw: str) -> str:
    return raw.strip().lower()


def _normalize_identifier(raw: str) -> str:
    return raw.strip().lower()


def _password_is_valid(password: str) -> bool:
    has_upper = any(char.isupper() for char in password)
    has_digit = any(char.isdigit() for char in password)
    has_special = any(char in PASSWORD_SPECIAL_CHARS for char in password)
    return len(password) >= 8 and has_upper and has_digit and has_special


def _normalize_dt(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_json_list(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [str(item) for item in data if str(item).strip()]


def _unique_selected(values: List[str], allowed: tuple[str, ...]) -> List[str]:
    allowed_set = set(allowed)
    return [value for value in dict.fromkeys(values) if value in allowed_set]


def _split_custom_tags(raw: str) -> List[str]:
    parts: List[str] = []
    for chunk in (raw or "").replace(";", ",").replace("\n", ",").split(","):
        cleaned = chunk.strip()
        if cleaned:
            parts.append(cleaned)
    return parts


def _compose_interests(selected: List[str], custom_raw: str) -> str:
    parts = list(selected)
    for item in _split_custom_tags(custom_raw):
        if item.lower() not in {part.lower() for part in parts}:
            parts.append(item)
    return ", ".join(parts)


def _build_linkedin_prefill(userinfo: Dict[str, str]) -> Dict[str, str]:
    given_name = (userinfo.get("given_name") or "").strip()
    family_name = (userinfo.get("family_name") or "").strip()
    full_name = (userinfo.get("name") or f"{given_name} {family_name}").strip()

    return {
        "sub": (userinfo.get("sub") or "").strip(),
        "name": full_name,
        "given_name": given_name,
        "family_name": family_name,
        "email": (userinfo.get("email") or "").strip().lower(),
        "picture": (userinfo.get("picture") or "").strip(),
        "profile_url": (userinfo.get("profile_url") or "").strip(),
    }


def _build_demo_linkedin_prefill(name: str = "", email: str = "") -> Dict[str, str]:
    demo_name = (name or "Alex Walker").strip()
    demo_email = (email or f"demo-{secrets.token_hex(4)}@example.com").strip().lower()

    parts = [part for part in demo_name.split() if part]
    given_name = parts[0] if parts else "Alex"
    family_name = " ".join(parts[1:]) if len(parts) > 1 else "Walker"

    return {
        "sub": f"demo-linkedin-{secrets.token_hex(8)}",
        "name": demo_name,
        "given_name": given_name,
        "family_name": family_name,
        "email": demo_email,
        "picture": "",
        "profile_url": f"https://www.linkedin.com/in/{_username_seed(demo_name) or 'demo-user'}",
    }


def _merge_linkedin_profile_details(prefill: Dict[str, str], profile_details: Dict[str, Any]) -> Dict[str, str]:
    basic_info = profile_details.get("basicInfo") if isinstance(profile_details, dict) else None
    if not isinstance(basic_info, dict):
        return prefill

    merged = dict(prefill)
    profile_url = (basic_info.get("profileUrl") or "").strip()
    primary_email = (basic_info.get("primaryEmailAddress") or "").strip().lower()

    if profile_url:
        merged["profile_url"] = profile_url
    if primary_email and not merged.get("email"):
        merged["email"] = primary_email

    return merged


def _username_seed(raw: str) -> str:
    value = raw.strip().lower().replace(" ", ".")
    value = re.sub(r"[^a-z0-9._-]+", "", value)
    value = re.sub(r"[._-]{2,}", ".", value).strip("._-")
    if value and not value[0].isalnum():
        value = f"user{value}"
    if len(value) < 3:
        value = f"user{value}" if value else "user"
    return value[:24]


def _generate_unique_username(db: Session, seed: str, current_user: Optional[User] = None) -> str:
    base = _username_seed(seed) or f"user{secrets.token_hex(2)}"
    candidate = base
    suffix = 1

    while True:
        existing = db.query(User).filter(User.username == candidate).first()
        if not existing or (current_user and existing.id == current_user.id):
            return candidate
        suffix += 1
        trimmed = base[: max(3, 32 - len(str(suffix)) - 1)].rstrip("._-")
        candidate = f"{trimmed}-{suffix}"


def _build_form_context(
    *,
    current_user: Optional[User],
    form: Dict,
    editing: bool,
    linkedin_prefill: Optional[Dict[str, str]] = None,
    linkedin_notice_key: Optional[str] = None,
    password_change_open: bool = False,
) -> Dict:
    selected_goals = set(form.get("goals") or [])
    selected_interest_tags = set(form.get("interest_tags") or [])
    show_linkedin_gate = not editing and not linkedin_prefill
    return {
        "editing": editing,
        "form": form,
        "goal_options": [
            {"value": key, "selected": key in selected_goals}
            for key in ONBOARDING_GOAL_OPTIONS
        ],
        "interest_options": [
            {"value": key, "selected": key in selected_interest_tags}
            for key in INTEREST_OPTIONS
        ],
        "linkedin_enabled": settings.linkedin_enabled,
        "linkedin_prefill": linkedin_prefill or {},
        "linkedin_notice_key": linkedin_notice_key,
        "has_password_auth": bool(current_user and current_user.password_hash),
        "show_linkedin_gate": show_linkedin_gate,
        "password_change_open": password_change_open,
        "linkedin_connected": bool(
            (current_user and current_user.auth_provider == "linkedin")
            or (linkedin_prefill and linkedin_prefill.get("sub"))
        ),
        "linkedin_profile_missing": bool(
            current_user
            and current_user.auth_provider == "linkedin"
            and not (current_user.linkedin_url or "").strip()
        ),
    }


def _avatar_storage_dir() -> Path:
    settings.AVATAR_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return settings.AVATAR_UPLOAD_DIR


def _avatar_file_path(avatar_path: Optional[str]) -> Optional[Path]:
    if not avatar_path:
        return None

    filename = Path(avatar_path).name
    if not filename:
        return None

    resolved = (_avatar_storage_dir() / filename).resolve()
    upload_root = _avatar_storage_dir().resolve()

    try:
        resolved.relative_to(upload_root)
    except ValueError:
        return None

    return resolved


def _delete_avatar_file(avatar_path: Optional[str]) -> None:
    target = _avatar_file_path(avatar_path)
    if target and target.exists():
        target.unlink(missing_ok=True)


def _message_storage_dir() -> Path:
    settings.MESSAGE_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return settings.MESSAGE_UPLOAD_DIR


def _message_file_path(attachment_path: Optional[str]) -> Optional[Path]:
    if not attachment_path:
        return None

    filename = Path(attachment_path).name
    if not filename:
        return None

    for root in (settings.MESSAGE_UPLOAD_DIR, settings.LEGACY_MESSAGE_UPLOAD_DIR):
        resolved = (root / filename).resolve()
        upload_root = root.resolve()

        try:
            resolved.relative_to(upload_root)
        except ValueError:
            continue

        if resolved.exists():
            return resolved

    return None


def _status_meta(request: Request, is_active: bool) -> Dict[str, str]:
    if is_active:
        return {
            "value": "active",
            "label": _tr(request, "cabinet.status.active"),
            "chip_class": "border-emerald-300/35 bg-emerald-300/12 text-emerald-700",
            "dot_class": "bg-emerald-400",
        }
    return {
        "value": "inactive",
        "label": _tr(request, "cabinet.status.inactive"),
        "chip_class": "border-slate-300/60 bg-slate-200/60 text-slate-600",
        "dot_class": "bg-slate-400",
    }


def _safe_attachment_display_name(filename: str) -> str:
    cleaned = Path(filename or "").name.strip()
    if not cleaned:
        return ""
    return re.sub(r"[^A-Za-z0-9А-Яа-я._()\- ]+", "_", cleaned)[:180].strip() or "file"


def _prepare_message_attachment(
    request: Request,
    attachment: Optional[UploadFile],
) -> Optional[Tuple[bytes, str, str, str, int]]:
    if not attachment or not attachment.filename:
        return None

    display_name = _safe_attachment_display_name(attachment.filename)
    if not display_name:
        raise ValueError(_tr(request, "cabinet.chat.attachment_invalid"))

    suffix = Path(display_name).suffix.lower()
    if suffix not in ALLOWED_MESSAGE_ATTACHMENT_EXTENSIONS:
        raise ValueError(_tr(request, "cabinet.chat.attachment_type"))

    payload = attachment.file.read(settings.MAX_MESSAGE_ATTACHMENT_SIZE_BYTES + 1)
    if not payload:
        raise ValueError(_tr(request, "cabinet.chat.attachment_empty"))
    if len(payload) > settings.MAX_MESSAGE_ATTACHMENT_SIZE_BYTES:
        raise ValueError(_tr(request, "cabinet.chat.attachment_size"))

    content_type = (attachment.content_type or "application/octet-stream").strip() or "application/octet-stream"
    return payload, suffix, display_name, content_type, len(payload)


def _save_message_attachment(match_id: int, payload: bytes, suffix: str) -> str:
    filename = f"match-{match_id}-{secrets.token_hex(8)}{suffix}"
    target = _message_storage_dir() / filename
    target.write_bytes(payload)
    return filename


def _prepare_avatar_upload(
    request: Request,
    profile_photo: Optional[UploadFile],
) -> Optional[Tuple[bytes, str]]:
    if not profile_photo or not profile_photo.filename:
        return None

    content_type = (profile_photo.content_type or "").lower()
    suffix = ALLOWED_AVATAR_CONTENT_TYPES.get(content_type)
    if suffix is None:
        raw_suffix = Path(profile_photo.filename).suffix.lower()
        if raw_suffix in ALLOWED_AVATAR_EXTENSIONS:
            suffix = ".jpg" if raw_suffix == ".jpeg" else raw_suffix

    if suffix is None:
        raise ValueError(_tr(request, "register.error.photo_type"))

    payload = profile_photo.file.read(settings.MAX_AVATAR_SIZE_BYTES + 1)
    if not payload:
        raise ValueError(_tr(request, "register.error.photo_empty"))
    if len(payload) > settings.MAX_AVATAR_SIZE_BYTES:
        raise ValueError(_tr(request, "register.error.photo_size"))

    return payload, suffix


def _save_avatar_upload(user_id: int, payload: bytes, suffix: str) -> str:
    filename = f"user-{user_id}-{secrets.token_hex(8)}{suffix}"
    target = _avatar_storage_dir() / filename
    target.write_bytes(payload)
    return f"{settings.AVATAR_UPLOAD_WEB_PREFIX}/{filename}"


def _build_avatar(user: User) -> Dict[str, Optional[str]]:
    name = (user.name or "").strip()
    if not name:
        initials = ":)"
    else:
        parts = name.split()
        if len(parts) == 1:
            initials = parts[0][0].upper()
        else:
            initials = (parts[0][0] + parts[1][0]).upper()

    palette = [
        "#FDE68A",
        "#A5B4FC",
        "#6EE7B7",
        "#FCA5A5",
        "#F9A8D4",
        "#7DD3FC",
    ]
    idx = (user.id or 0) % len(palette)
    return {
        "initials": initials,
        "color": palette[idx],
        "image_url": user.avatar_path or user.linkedin_avatar_url,
        "is_active": bool(user.is_active),
    }


def _build_interest_tags(user: User) -> List[Dict[str, str]]:
    raw = (user.interests or "").strip()
    if not raw:
        return []

    parts: List[str] = []
    for chunk in raw.replace(";", ",").split(","):
        tag_name = chunk.strip()
        if tag_name:
            parts.append(tag_name)

    if not parts:
        return []

    palette = [
        "#FDE68A",
        "#BFDBFE",
        "#BBF7D0",
        "#FBCFE8",
        "#E9D5FF",
        "#BAE6FD",
    ]

    return [
        {
            "name": tag_name,
            "color": palette[i % len(palette)],
        }
        for i, tag_name in enumerate(parts)
    ]


def _build_goal_tags(user: User) -> List[str]:
    return _parse_json_list(user.goals)


def _parse_channels(raw: str) -> set[str]:
    if not raw:
        return set()

    try:
        data = json.loads(raw)
    except Exception:
        return set()

    if isinstance(data, list):
        return {str(item) for item in data}
    if isinstance(data, dict):
        return {key for key, value in data.items() if value}
    return set()


def _is_ajax(request: Request) -> bool:
    return request.headers.get("x-requested-with", "").lower() == "xmlhttprequest"


def _is_video_room_ready_system_message(text: Optional[str]) -> bool:
    return (text or "").strip() == VIDEO_ROOM_READY_SYSTEM_MARKER


def _serialize_match_message(request: Request, msg: MatchMessage, user: User) -> Dict[str, Any]:
    is_system = _is_video_room_ready_system_message(msg.text)
    return {
        "id": msg.id,
        "author_id": msg.author_id,
        "is_self": False if is_system else msg.author_id == user.id,
        "is_system": is_system,
        "text": "" if is_system else msg.text,
        "system_text": _tr(request, "cabinet.chat.system.video_room_ready") if is_system else "",
        "attachment_name": msg.attachment_name,
        "attachment_url": f"/profile/message/{msg.id}/download" if msg.attachment_path else None,
        "attachment_download_url": f"/profile/message/{msg.id}/download" if msg.attachment_path else None,
        "attachment_size": msg.attachment_size,
        "attachment_content_type": msg.attachment_content_type,
        "attachment_is_image": bool((msg.attachment_content_type or "").startswith("image/")),
        "created_at": msg.created_at,
        "read_at": msg.read_at,
    }


def _build_messages_list(request: Request, match: Match, user: User) -> List[Dict]:
    return [_serialize_match_message(request, msg, user) for msg in (match.messages or [])]


def _mark_messages_as_read(db: Session, match: Match, viewer: User) -> bool:
    changed = False
    now = datetime.now(timezone.utc)

    for msg in (match.messages or []):
        if msg.author_id == viewer.id or msg.read_at is not None:
            continue
        msg.read_at = now
        changed = True

    return changed


def _get_match_participant_states(db: Session, user_id: int) -> Dict[int, MatchParticipantState]:
    return {
        state.match_id: state
        for state in db.query(MatchParticipantState).filter(MatchParticipantState.user_id == user_id).all()
    }


def _get_or_create_match_participant_state(db: Session, match_id: int, user_id: int) -> MatchParticipantState:
    state = (
        db.query(MatchParticipantState)
        .filter(MatchParticipantState.match_id == match_id, MatchParticipantState.user_id == user_id)
        .first()
    )
    if state:
        return state

    state = MatchParticipantState(
        match_id=match_id,
        user_id=user_id,
        updated_at=datetime.now(timezone.utc),
    )
    db.add(state)
    db.flush()
    return state


def _count_unread_messages(match: Match, user: User) -> int:
    return sum(
        1
        for msg in (match.messages or [])
        if msg.author_id != user.id and msg.read_at is None and not _is_video_room_ready_system_message(msg.text)
    )


def _build_jitsi_room_url(match_id: int) -> str:
    return f"https://meet.jit.si/blendin-match-{match_id}-{secrets.token_hex(4)}"


def _ensure_match_video_room(
    db: Session,
    match: Match,
    author_id: int,
) -> bool:
    if match.jitsi_room_url:
        return False

    match.jitsi_room_url = _build_jitsi_room_url(match.id)
    now = datetime.now(timezone.utc)
    db.add(
        MatchMessage(
            match_id=match.id,
            author_id=author_id,
            text=VIDEO_ROOM_READY_SYSTEM_MARKER,
            read_at=now,
            email_notified_at=now,
        )
    )
    return True


def _build_notification_items(notifications: List[UserNotification]) -> List[Dict[str, Any]]:
    return [
        {
            "id": notification.id,
            "type": notification.type,
            "title": notification.title,
            "body": notification.body or "",
            "link": notification.link or "/profile",
            "is_read": bool(notification.is_read),
            "created_at": notification.created_at,
        }
        for notification in notifications
    ]


def _build_match_item(
    request: Request,
    match: Match,
    user: User,
    participant_state: Optional[MatchParticipantState] = None,
    partner_state: Optional[MatchParticipantState] = None,
) -> Optional[Dict]:
    user_channels = _parse_channels(user.contact_channels or "[]")
    if match.user1_id == user.id:
        partner = match.user2
        user_accepted = match.user1_accepted
        other_accepted = match.user2_accepted
    else:
        partner = match.user1
        user_accepted = match.user2_accepted
        other_accepted = match.user1_accepted

    if not partner:
        return None

    partner_channels = _parse_channels(partner.contact_channels or "[]")
    common_channels = user_channels & partner_channels
    state = participant_state
    unread_count = _count_unread_messages(match, user)

    return {
        "id": match.id,
        "status": match.status,
        "source": match.source or "admin",
        "user_accepted": user_accepted,
        "other_accepted": other_accepted,
        "score": match.match_score,
        "created_at": match.created_at,
        "completed_at": match.completed_at,
        "partner": partner,
        "partner_avatar": _build_avatar(partner),
        "partner_status": _status_meta(request, bool(partner.is_active)),
        "partner_goal_tags": _build_goal_tags(partner),
        "partner_interest_tags": _build_interest_tags(partner),
        "is_pinned": bool(state and state.pinned),
        "is_hidden": bool(state and state.hidden),
        "is_deleted": bool(state and state.deleted_at),
        "unread_count": unread_count,
        "channels": {
            "whatsapp": "whatsapp" in common_channels,
            "telegram": "telegram" in common_channels,
            "email": "email" in common_channels,
            "video": "video" in common_channels,
            "in_person": "in_person" in common_channels,
        },
        "messages": _build_messages_list(request, match, user),
        "my_video_ready": bool(participant_state and participant_state.video_ready),
        "partner_video_ready": bool(partner_state and partner_state.video_ready),
        "jitsi_url": match.jitsi_room_url,
        "video_call_ready": bool(
            participant_state
            and participant_state.video_ready
            and partner_state
            and partner_state.video_ready
            and match.jitsi_room_url
        ),
    }


def _build_match_items(request: Request, db: Session, user: User) -> List[Dict]:
    query = (
        db.query(Match)
        .filter(or_(Match.user1_id == user.id, Match.user2_id == user.id))
        .order_by(Match.created_at.desc())
    )
    participant_states = _get_match_participant_states(db, user.id)

    items: List[Dict] = []
    for match in query.all():
        partner_id = match.user2_id if match.user1_id == user.id else match.user1_id
        partner_state = _get_match_participant_states(db, partner_id).get(match.id)
        item = _build_match_item(request, match, user, participant_states.get(match.id), partner_state)
        if item:
            items.append(item)
    return items


def _partition_match_items(items: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    pinned: List[Dict[str, Any]] = []
    active: List[Dict[str, Any]] = []
    accepted: List[Dict[str, Any]] = []
    hidden: List[Dict[str, Any]] = []

    for item in items:
        if item.get("is_deleted"):
            continue
        if item.get("is_hidden"):
            hidden.append(item)
            continue
        if item.get("is_pinned"):
            pinned.append(item)
            continue
        if item.get("status") == "accepted":
            accepted.append(item)
            continue
        active.append(item)

    pinned.sort(key=lambda item: (_normalize_dt(item.get("completed_at") or item.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    accepted.sort(key=lambda item: (_normalize_dt(item.get("completed_at") or item.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    hidden.sort(key=lambda item: (_normalize_dt(item.get("completed_at") or item.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    return {
        "pinned": pinned,
        "active": active,
        "accepted": accepted,
        "hidden": hidden,
    }


def _render_match_card(request: Request, match_item: Dict, user: User) -> str:
    return render_fragment(
        request,
        "partials/match_card.html",
        m=match_item,
        user=user,
    )


def _login_error(request: Request, message: str, identifier: str = ""):
    return templates.TemplateResponse(
        "cabinet.html",
        {
            "request": request,
            "user": None,
            "avatar": None,
            "interests_tags": [],
            "matches": [],
            "login_error": message,
            "login_identifier": identifier,
            "password_reset_done": bool(request.session.pop(PASSWORD_RESET_DONE_SESSION_KEY, False)),
        },
        status_code=400,
    )


@router.get("/")
def cabinet_root(
    request: Request,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)

    if not user:
        password_reset_done = bool(request.session.pop(PASSWORD_RESET_DONE_SESSION_KEY, False))
        return templates.TemplateResponse(
            "cabinet.html",
            {
                "request": request,
                "user": None,
                "avatar": None,
                "goal_tags": [],
                "interests_tags": [],
                "matches": [],
                "password_reset_done": password_reset_done,
            },
        )

    matches = _build_match_items(request, db, user)
    changed = False
    for match in db.query(Match).filter(or_(Match.user1_id == user.id, Match.user2_id == user.id)).all():
        changed = _mark_messages_as_read(db, match, user) or changed
    if changed:
        db.commit()

    profile_completion = _build_profile_completion(request, user)
    moderation_state = _build_moderation_state(request, user, profile_completion)
    show_profile_nudge = bool(request.session.pop(PROFILE_NUDGE_SESSION_KEY, False))
    show_moderation_submitted = bool(request.session.pop(MODERATION_SUBMITTED_SESSION_KEY, False))
    show_profile_activated = bool(request.session.pop(PROFILE_ACTIVATED_SESSION_KEY, False))
    show_email_verification_sent = bool(request.session.pop(EMAIL_VERIFICATION_SENT_SESSION_KEY, False))
    show_email_verification_failed = bool(request.session.pop(EMAIL_VERIFICATION_FAILED_SESSION_KEY, False))
    show_email_verification_rate_limited = bool(request.session.pop(EMAIL_VERIFICATION_RATE_LIMITED_SESSION_KEY, False))
    show_email_verified = bool(request.session.pop(EMAIL_VERIFIED_SESSION_KEY, False))
    match_sections = _partition_match_items(matches)
    notifications = (
        db.query(UserNotification)
        .filter(UserNotification.user_id == user.id)
        .order_by(UserNotification.created_at.desc(), UserNotification.id.desc())
        .limit(8)
        .all()
    )
    unread_notifications = (
        db.query(UserNotification)
        .filter(UserNotification.user_id == user.id, UserNotification.is_read.is_(False))
        .count()
    )
    queue_request = get_user_pending_request(db, user.id)
    queue_size = db.query(MatchRequest).filter(MatchRequest.status == "pending").count()

    return templates.TemplateResponse(
        "cabinet.html",
        {
            "request": request,
            "user": user,
            "avatar": _build_avatar(user),
            "user_status": _status_meta(request, bool(user.is_active)),
            "moderation_state": moderation_state,
            "goal_tags": _build_goal_tags(user),
            "interests_tags": _build_interest_tags(user),
            "matches": matches,
            "match_sections": match_sections,
            "profile_completion": profile_completion,
            "show_profile_nudge": show_profile_nudge,
            "show_moderation_submitted": show_moderation_submitted,
            "show_profile_activated": show_profile_activated,
            "show_email_verification_sent": show_email_verification_sent,
            "show_email_verification_failed": show_email_verification_failed,
            "show_email_verification_rate_limited": show_email_verification_rate_limited,
            "show_email_verified": show_email_verified,
            "notifications": _build_notification_items(notifications),
            "unread_notifications": unread_notifications,
            "notification_preferences": _notification_preferences(user),
            "can_open_admin": _user_can_open_admin(db, user),
            "queue_request": queue_request,
            "queue_size": queue_size,
            "queue_window_minutes": settings.ON_DEMAND_MATCH_WINDOW_MINUTES,
        },
    )


@router.post("/login")
def cabinet_login_post(
    request: Request,
    db: Session = Depends(get_db),
    identifier: str = Form(""),
    password: str = Form(""),
):
    client_ip = (request.client.host if request.client else "unknown").strip() or "unknown"
    rate_key = f"user-login:{client_ip}"
    limited, retry_after = rate_limiter.is_limited(
        rate_key,
        limit=settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS,
        window_seconds=settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS,
    )
    if limited:
        return _login_error(
            request,
            f"Too many sign-in attempts. Please wait about {retry_after} seconds and try again.",
        )

    identifier_clean = _normalize_identifier(identifier)
    if not identifier_clean:
        return _login_error(request, _tr(request, "login.error.identifier_required"))

    user = (
        db.query(User)
        .filter(or_(User.email == identifier_clean, User.username == identifier_clean))
        .first()
    )
    invalid_login_message = _tr(request, "login.error.invalid_password")
    if not user:
        rate_limiter.record_failure(rate_key, window_seconds=settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS)
        return _login_error(request, invalid_login_message, identifier_clean)

    if not user.password_hash:
        rate_limiter.record_failure(rate_key, window_seconds=settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS)
        return _login_error(request, invalid_login_message, identifier_clean)

    if not verify_password(password, user.password_hash):
        rate_limiter.record_failure(rate_key, window_seconds=settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS)
        return _login_error(request, invalid_login_message, identifier_clean)

    rate_limiter.clear(rate_key)
    request.session.clear()
    request.session["user_id"] = user.id
    _maybe_queue_profile_nudge(request, user)
    return _redirect_to_cabinet()


@router.get("/password/forgot")
def cabinet_password_forgot_get(request: Request):
    reset_sent = bool(request.session.pop(PASSWORD_RESET_SENT_SESSION_KEY, False))
    return templates.TemplateResponse(
        "password_forgot.html",
        {
            "request": request,
            "reset_sent": reset_sent,
            "identifier": "",
        },
    )


@router.post("/password/forgot")
def cabinet_password_forgot_post(
    request: Request,
    db: Session = Depends(get_db),
    identifier: str = Form(""),
):
    client_ip = (request.client.host if request.client else "unknown").strip() or "unknown"
    rate_key = f"password-reset:{client_ip}"
    limited, retry_after = rate_limiter.is_limited(rate_key, limit=5, window_seconds=900)
    if limited:
        return templates.TemplateResponse(
            "password_forgot.html",
            {
                "request": request,
                "reset_sent": False,
                "identifier": identifier,
                "error": f"Too many reset requests. Please wait about {retry_after} seconds.",
            },
            status_code=429,
        )

    rate_limiter.record_failure(rate_key, window_seconds=900)
    identifier_clean = _normalize_identifier(identifier)
    if identifier_clean:
        user = (
            db.query(User)
            .filter(or_(User.email == identifier_clean, User.username == identifier_clean))
            .first()
        )
        if user and user.password_hash and user.email:
            _send_password_reset_email(db, user)

    request.session[PASSWORD_RESET_SENT_SESSION_KEY] = True
    return RedirectResponse(url="/profile/password/forgot", status_code=303)


@router.get("/password/reset")
def cabinet_password_reset_get(
    request: Request,
    token: str = "",
    db: Session = Depends(get_db),
):
    account_token = find_active_token(db, token, purpose=TOKEN_PURPOSE_PASSWORD_RESET)
    if not account_token:
        return _render_auth_message(
            request,
            title="Password reset link expired",
            body="This reset link is no longer valid. Request a new password reset link and try again.",
            tone="error",
            status_code=400,
        )

    return templates.TemplateResponse(
        "password_reset.html",
        {
            "request": request,
            "token": token,
            "errors": [],
        },
    )


@router.post("/password/reset")
def cabinet_password_reset_post(
    request: Request,
    db: Session = Depends(get_db),
    token: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
):
    account_token = find_active_token(db, token, purpose=TOKEN_PURPOSE_PASSWORD_RESET)
    if not account_token or not account_token.user:
        return _render_auth_message(
            request,
            title="Password reset link expired",
            body="This reset link is no longer valid. Request a new password reset link and try again.",
            tone="error",
            status_code=400,
        )

    errors: List[str] = []
    if not password:
        errors.append(_tr(request, "register.error.password_required"))
    elif password != confirm_password:
        errors.append(_tr(request, "register.error.password_mismatch"))
    elif not _password_is_valid(password):
        errors.append(_tr(request, "register.error.password_rules"))

    if errors:
        account_token.attempts = (account_token.attempts or 0) + 1
        db.commit()
        return templates.TemplateResponse(
            "password_reset.html",
            {
                "request": request,
                "token": token,
                "errors": errors,
            },
            status_code=400,
        )

    user = account_token.user
    user.password_hash = hash_password(password)
    account_token.consumed_at = datetime.now(timezone.utc)
    invalidate_active_tokens(
        db,
        user.id,
        purpose=TOKEN_PURPOSE_PASSWORD_RESET,
        except_token_id=account_token.id,
    )
    db.commit()

    request.session.clear()
    request.session[PASSWORD_RESET_DONE_SESSION_KEY] = True
    return RedirectResponse(url="/profile", status_code=303)


@router.post("/email/resend")
def cabinet_email_resend(
    request: Request,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)
    if _email_is_verified(user):
        return _redirect_to_cabinet()

    if _confirmation_email_retry_after_seconds(user):
        request.session[EMAIL_VERIFICATION_RATE_LIMITED_SESSION_KEY] = True
        return _redirect_to_cabinet()

    client_ip = (request.client.host if request.client else "unknown").strip() or "unknown"
    rate_key = f"email-verify:{client_ip}:{user.id}"
    limited, _ = rate_limiter.is_limited(rate_key, limit=1, window_seconds=EMAIL_RESEND_RATE_LIMIT_SECONDS)
    if limited:
        request.session[EMAIL_VERIFICATION_RATE_LIMITED_SESSION_KEY] = True
        return _redirect_to_cabinet()

    rate_limiter.record_failure(rate_key, window_seconds=EMAIL_RESEND_RATE_LIMIT_SECONDS)
    if _send_email_verification(db, user):
        request.session[EMAIL_VERIFICATION_SENT_SESSION_KEY] = True
    else:
        request.session[EMAIL_VERIFICATION_FAILED_SESSION_KEY] = True

    return _redirect_to_cabinet()


@router.get("/email/verify")
def cabinet_email_verify(
    request: Request,
    token: str = "",
    db: Session = Depends(get_db),
):
    account_token = find_active_token(db, token, purpose=TOKEN_PURPOSE_EMAIL_VERIFY)
    if not account_token or not account_token.user:
        return _render_auth_message(
            request,
            title="Email confirmation link expired",
            body="This email confirmation link is no longer valid. Sign in and request a new confirmation email.",
            tone="error",
            status_code=400,
        )

    user = account_token.user
    now = datetime.now(timezone.utc)
    user.email_verified_at = now
    account_token.consumed_at = now
    invalidate_active_tokens(
        db,
        user.id,
        purpose=TOKEN_PURPOSE_EMAIL_VERIFY,
        except_token_id=account_token.id,
    )
    profile_activated = _activate_user_for_matching(user)
    db.commit()

    request.session.clear()
    request.session["user_id"] = user.id
    request.session[EMAIL_VERIFIED_SESSION_KEY] = True
    if profile_activated:
        request.session[PROFILE_ACTIVATED_SESSION_KEY] = True
        _send_profile_activated_email(user)

    return _redirect_to_cabinet()


@router.get("/auth/linkedin/start")
def cabinet_linkedin_start(request: Request):
    if not settings.linkedin_enabled:
        return RedirectResponse(url="/profile/register?linkedin=unavailable", status_code=303)

    state = build_state_token()
    request.session[LINKEDIN_STATE_SESSION_KEY] = state
    return RedirectResponse(url=build_authorization_url(state), status_code=303)


@router.get("/auth/linkedin/callback")
def cabinet_linkedin_callback(
    request: Request,
    db: Session = Depends(get_db),
):
    if not settings.linkedin_enabled:
        return RedirectResponse(url="/profile/register?linkedin=unavailable", status_code=303)

    state = (request.query_params.get("state") or "").strip()
    code = (request.query_params.get("code") or "").strip()
    expected_state = request.session.get(LINKEDIN_STATE_SESSION_KEY)

    if not state or not code or not expected_state or not secrets.compare_digest(state, expected_state):
        request.session.pop(LINKEDIN_STATE_SESSION_KEY, None)
        return RedirectResponse(url="/profile/register?linkedin=error", status_code=303)

    request.session.pop(LINKEDIN_STATE_SESSION_KEY, None)

    try:
        token_payload = exchange_code_for_token(code)
        access_token = token_payload.get("access_token") or ""
        if not access_token:
            raise ValueError("missing access token")
        userinfo = fetch_userinfo(access_token)
    except Exception:
        return RedirectResponse(url="/profile/register?linkedin=error", status_code=303)

    linkedin_prefill = _build_linkedin_prefill(userinfo)
    if "r_profile_basicinfo" in settings.LINKEDIN_SCOPE.split():
        try:
            linkedin_prefill = _merge_linkedin_profile_details(
                linkedin_prefill,
                fetch_profile_details(access_token),
            )
        except Exception:
            pass

    linkedin_sub = linkedin_prefill.get("sub") or ""
    if linkedin_sub:
        existing_user = db.query(User).filter(User.linkedin_sub == linkedin_sub).first()
        if existing_user:
            existing_user.name = linkedin_prefill.get("name") or existing_user.name
            existing_user.email = linkedin_prefill.get("email") or existing_user.email
            existing_user.linkedin_avatar_url = linkedin_prefill.get("picture") or existing_user.linkedin_avatar_url
            existing_user.linkedin_url = linkedin_prefill.get("profile_url") or existing_user.linkedin_url
            db.commit()
            request.session.clear()
            request.session["user_id"] = existing_user.id
            _maybe_queue_profile_nudge(request, existing_user)
            return _redirect_to_cabinet()

    request.session[LINKEDIN_PREFILL_SESSION_KEY] = linkedin_prefill
    return RedirectResponse(url="/profile/register?linkedin=connected", status_code=303)


@router.get("/auth/linkedin/test")
def cabinet_linkedin_test(request: Request):
    if settings.ENV == "prod":
        raise HTTPException(status_code=404, detail="Not found")

    if not settings.test_onboarding_enabled:
        return RedirectResponse(url="/profile/register?linkedin=unavailable", status_code=303)

    token = (request.query_params.get("token") or "").strip()
    if not token or not secrets.compare_digest(token, settings.TEST_ONBOARDING_TOKEN):
        return RedirectResponse(url="/profile/register?linkedin=error", status_code=303)

    demo_name = (request.query_params.get("name") or "").strip()
    demo_email = (request.query_params.get("email") or "").strip()
    request.session[LINKEDIN_PREFILL_SESSION_KEY] = _build_demo_linkedin_prefill(
        name=demo_name,
        email=demo_email,
    )
    return RedirectResponse(url="/profile/register?linkedin=connected", status_code=303)


@router.get("/register")
def cabinet_register_get(
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = _get_current_user(request, db)
    linkedin_prefill = request.session.get(LINKEDIN_PREFILL_SESSION_KEY)
    linkedin_notice_key = request.query_params.get("linkedin")

    if not current_user:
        base_form = {
            "communications": ["video"],
            "video_platform": DEFAULT_VIDEO_PLATFORM,
            "goals": [],
            "interest_tags": [],
            "interests_custom": "",
        }
        if isinstance(linkedin_prefill, dict):
            base_form["name"] = linkedin_prefill.get("name", "")
            base_form["email"] = linkedin_prefill.get("email", "")
            base_form["avatar_path"] = linkedin_prefill.get("picture", "")
            base_form["linkedin_url"] = linkedin_prefill.get("profile_url", "")
        return templates.TemplateResponse(
            "register.html",
            {
                "request": request,
                "errors": [],
                **_build_form_context(
                    current_user=None,
                    form=base_form,
                    editing=False,
                    linkedin_prefill=linkedin_prefill if isinstance(linkedin_prefill, dict) else None,
                    linkedin_notice_key=linkedin_notice_key,
                ),
            },
        )

    interest_values = _split_custom_tags(current_user.interests or "")
    selected_interest_tags = [item for item in interest_values if item in INTEREST_OPTIONS]
    custom_interest_tags = [item for item in interest_values if item not in INTEREST_OPTIONS]

    return templates.TemplateResponse(
        "register.html",
        {
            "request": request,
            "errors": [],
            **_build_form_context(
                current_user=current_user,
                form={
                    "name": current_user.name or "",
                    "username": current_user.username or "",
                    "email": current_user.email or "",
                    "city": current_user.city or "",
                    "profession": current_user.profession or "",
                    "goals": _parse_json_list(current_user.goals),
                    "interest_tags": selected_interest_tags,
                    "interests_custom": ", ".join(custom_interest_tags),
                    "interests": current_user.interests or "",
                    "about": current_user.about or "",
                    "linkedin_url": current_user.linkedin_url or "",
                    "avatar_path": current_user.avatar_path or current_user.linkedin_avatar_url or "",
                    "communications": ["video"],
                    "video_platform": current_user.video_platform or DEFAULT_VIDEO_PLATFORM,
                },
                editing=True,
                linkedin_notice_key=linkedin_notice_key,
            ),
        },
    )


@router.post("/register")
def cabinet_register_post(
    request: Request,
    db: Session = Depends(get_db),
    name: str = Form(""),
    username: str = Form(""),
    email: str = Form(""),
    city: str = Form(""),
    profession: str = Form(""),
    linkedin_url: str = Form(""),
    profile_photo: Optional[UploadFile] = File(default=None),
    remove_profile_photo: Optional[str] = Form(default=None),
    password: str = Form(""),
    confirm_password: str = Form(""),
    goals: List[str] = Form(default=[]),
    interest_tags: List[str] = Form(default=[]),
    interests_custom: str = Form(""),
    about: str = Form(""),
    video_platform: str = Form(DEFAULT_VIDEO_PLATFORM),
    consent_privacy: Optional[str] = Form(default=None),
):
    current_user = _get_current_user(request, db)
    is_new_user = current_user is None
    editing = current_user is not None
    previous_email = (current_user.email or "").strip().lower() if current_user else ""
    errors: List[str] = []
    linkedin_prefill = request.session.get(LINKEDIN_PREFILL_SESSION_KEY)

    name_clean = name.strip()
    username_clean = _normalize_username(username)
    email_clean = email.strip().lower()
    linkedin_url_clean = linkedin_url.strip()
    password_input = password or ""
    confirm_password_input = confirm_password or ""
    remove_profile_photo_selected = bool(remove_profile_photo)
    selected_goals = _unique_selected(goals, ONBOARDING_GOAL_OPTIONS)
    selected_interest_tags = _unique_selected(interest_tags, INTEREST_OPTIONS)
    combined_interests = _compose_interests(selected_interest_tags, interests_custom)
    unique_communications = ["video"]
    avatar_upload: Optional[Tuple[bytes, str]] = None

    try:
        avatar_upload = _prepare_avatar_upload(request, profile_photo)
    except ValueError as exc:
        errors.append(str(exc))

    if isinstance(linkedin_prefill, dict) and not editing:
        if not name_clean:
            name_clean = (linkedin_prefill.get("name") or "").strip()
        if not email_clean:
            email_clean = (linkedin_prefill.get("email") or "").strip().lower()
        if not username_clean:
            seed = (
                (linkedin_prefill.get("email") or "").split("@", 1)[0]
                or linkedin_prefill.get("name")
                or "member"
            )
            username_clean = _generate_unique_username(db, seed)

    if not name_clean:
        errors.append(_tr(request, "register.error.name_required"))

    if not username_clean:
        errors.append(_tr(request, "register.error.username_required"))
    elif not USERNAME_PATTERN.fullmatch(username_clean):
        errors.append(_tr(request, "register.error.username_format"))

    if not email_clean:
        errors.append(_tr(request, "register.error.email_required"))

    if username_clean:
        existing_username = db.query(User).filter(User.username == username_clean).first()
        if existing_username and (not current_user or existing_username.id != current_user.id):
            errors.append(_tr(request, "register.error.username_taken"))

    if email_clean:
        existing_email = db.query(User).filter(User.email == email_clean).first()
        if existing_email and (not current_user or existing_email.id != current_user.id):
            errors.append(_tr(request, "register.error.email_taken"))

    if not selected_goals:
        errors.append(_tr(request, "register.error.goals_required"))

    if not combined_interests:
        errors.append(_tr(request, "register.error.interests_required"))

    if not editing and not password_input:
        errors.append(_tr(request, "register.error.password_required"))

    if password_input or confirm_password_input:
        if not confirm_password_input:
            errors.append(_tr(request, "register.error.confirm_required"))
        elif password_input != confirm_password_input:
            errors.append(_tr(request, "register.error.password_mismatch"))
        elif not _password_is_valid(password_input):
            errors.append(_tr(request, "register.error.password_rules"))

    if not editing and not consent_privacy:
        errors.append(_tr(request, "register.error.privacy_required"))

    form_data = {
        "name": name_clean,
        "username": username_clean,
        "email": email_clean,
        "city": city,
        "profession": profession,
        "linkedin_url": linkedin_url_clean,
        "avatar_path": (
            (current_user.avatar_path or current_user.linkedin_avatar_url)
            if current_user
            else ((linkedin_prefill.get("picture") if isinstance(linkedin_prefill, dict) else "") or "")
        ),
        "goals": selected_goals,
        "interest_tags": selected_interest_tags,
        "interests_custom": interests_custom,
        "interests": combined_interests,
        "about": about,
        "communications": unique_communications,
        "video_platform": video_platform or DEFAULT_VIDEO_PLATFORM,
    }

    if errors:
        return templates.TemplateResponse(
            "register.html",
            {
                "request": request,
                "errors": errors,
                **_build_form_context(
                    current_user=current_user,
                    form=form_data,
                    editing=editing,
                    linkedin_prefill=linkedin_prefill if isinstance(linkedin_prefill, dict) else None,
                    password_change_open=editing and bool(password_input or confirm_password_input),
                ),
            },
            status_code=400,
        )

    user = current_user or User()
    if current_user is None:
        db.add(user)
        user.is_active = False
        user.moderation_status = "draft"

    email_changed = bool(previous_email and previous_email != email_clean)
    user.name = name_clean
    user.username = username_clean
    user.email = email_clean or None
    user.city = city.strip() or None
    user.profession = profession.strip() or None
    user.linkedin_url = linkedin_url_clean or None
    user.goals = json.dumps(selected_goals, ensure_ascii=False)
    user.interests = combined_interests or None
    user.about = about.strip() or None
    user.whatsapp_contact = None
    user.telegram_contact = None
    user.video_platform = (video_platform or DEFAULT_VIDEO_PLATFORM).strip() or DEFAULT_VIDEO_PLATFORM
    user.prefer_in_person = False
    user.contact_channels = json.dumps(unique_communications, ensure_ascii=False)

    if isinstance(linkedin_prefill, dict):
        user.linkedin_sub = linkedin_prefill.get("sub") or user.linkedin_sub
        user.linkedin_avatar_url = linkedin_prefill.get("picture") or user.linkedin_avatar_url
        if user.linkedin_sub:
            user.auth_provider = "linkedin"

    if email_changed:
        user.email_verified_at = None
        user.is_active = False
        if user.moderation_status == "approved":
            user.moderation_status = "draft"
            user.moderation_note = None

    db.flush()

    previous_avatar_path = user.avatar_path
    saved_avatar_path: Optional[str] = None

    if remove_profile_photo_selected:
        user.avatar_path = None

    if avatar_upload:
        payload, suffix = avatar_upload
        saved_avatar_path = _save_avatar_upload(user.id, payload, suffix)
        user.avatar_path = saved_avatar_path

    if password_input:
        user.password_hash = hash_password(password_input)

    current_completion_percent = _profile_completion_value(user)
    profile_activated = False
    if current_completion_percent < 100 and user.moderation_status == "approved":
        user.moderation_status = "draft"
        user.moderation_note = None
        user.is_active = False
    elif current_completion_percent == 100 and _email_is_verified(user):
        profile_activated = _activate_user_for_matching(user)

    try:
        db.commit()
    except Exception:
        db.rollback()
        if saved_avatar_path:
            _delete_avatar_file(saved_avatar_path)
        raise
    db.refresh(user)

    if (remove_profile_photo_selected or saved_avatar_path) and previous_avatar_path != user.avatar_path:
        _delete_avatar_file(previous_avatar_path)

    request.session.clear()
    request.session["user_id"] = user.id
    _maybe_queue_profile_nudge(request, user)
    if not _email_is_verified(user) and user.email:
        if _confirmation_email_retry_after_seconds(user):
            request.session[EMAIL_VERIFICATION_RATE_LIMITED_SESSION_KEY] = True
        elif _send_email_verification(db, user):
            request.session[EMAIL_VERIFICATION_SENT_SESSION_KEY] = True
        else:
            request.session[EMAIL_VERIFICATION_FAILED_SESSION_KEY] = True
    if is_new_user and current_completion_percent < 100:
        _send_pre_registration_email(user)
    if profile_activated:
        request.session[PROFILE_ACTIVATED_SESSION_KEY] = True
        _send_profile_activated_email(user)
    return _redirect_to_cabinet()


@router.get("/edit")
@router.get("/profile/edit")
def cabinet_profile_edit(
    request: Request,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile/register", status_code=303)

    interest_values = _split_custom_tags(user.interests or "")
    selected_interest_tags = [item for item in interest_values if item in INTEREST_OPTIONS]
    custom_interest_tags = [item for item in interest_values if item not in INTEREST_OPTIONS]

    return templates.TemplateResponse(
        "register.html",
        {
            "request": request,
            "errors": [],
            **_build_form_context(
                current_user=user,
                form={
                    "name": user.name or "",
                    "username": user.username or "",
                    "email": user.email or "",
                    "city": user.city or "",
                    "profession": user.profession or "",
                    "goals": _parse_json_list(user.goals),
                    "interest_tags": selected_interest_tags,
                    "interests_custom": ", ".join(custom_interest_tags),
                    "interests": user.interests or "",
                    "about": user.about or "",
                    "linkedin_url": user.linkedin_url or "",
                    "avatar_path": user.avatar_path or user.linkedin_avatar_url or "",
                    "communications": ["video"],
                    "video_platform": user.video_platform or DEFAULT_VIDEO_PLATFORM,
                },
                editing=True,
            ),
        },
    )


@router.post("/status")
def cabinet_status_update(
    request: Request,
    status_value: str = Form("active"),
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    next_status = (status_value or "").strip().lower()
    if next_status not in STATUS_OPTIONS:
        return _redirect_to_cabinet()

    if next_status == "active" and ((user.moderation_status or "draft") != "approved" or not _email_is_verified(user)):
        user.is_active = False
        db.commit()
        return _redirect_to_cabinet()

    user.is_active = next_status == "active"
    db.commit()
    return _redirect_to_cabinet()


@router.post("/moderation/submit")
def cabinet_submit_for_moderation(
    request: Request,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    if _profile_completion_value(user) < 100:
        return _redirect_to_cabinet()
    if not _email_is_verified(user):
        if _confirmation_email_retry_after_seconds(user):
            request.session[EMAIL_VERIFICATION_RATE_LIMITED_SESSION_KEY] = True
        elif _send_email_verification(db, user):
            request.session[EMAIL_VERIFICATION_SENT_SESSION_KEY] = True
        else:
            request.session[EMAIL_VERIFICATION_FAILED_SESSION_KEY] = True
        return _redirect_to_cabinet()

    profile_activated = _activate_user_for_matching(user)
    db.commit()
    if profile_activated:
        request.session[PROFILE_ACTIVATED_SESSION_KEY] = True
        _send_profile_activated_email(user)
    return _redirect_to_cabinet()


@router.post("/queue/join")
def cabinet_queue_join(
    request: Request,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    if not is_profile_ready(user):
        return _redirect_to_cabinet()

    join_match_request_queue(db, user)
    return _redirect_to_cabinet()


@router.post("/queue/cancel")
def cabinet_queue_cancel(
    request: Request,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    cancel_match_request_queue(db, user)
    return _redirect_to_cabinet()


@router.post("/notifications/read-all")
def cabinet_notifications_read_all(
    request: Request,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    now = datetime.now(timezone.utc)
    db.query(UserNotification).filter(
        UserNotification.user_id == user.id,
        UserNotification.is_read.is_(False),
    ).update(
        {
            UserNotification.is_read: True,
            UserNotification.read_at: now,
        },
        synchronize_session=False,
    )
    db.commit()
    if _is_ajax(request):
        return JSONResponse({"ok": True})
    return _redirect_to_cabinet()


@router.post("/notification-preferences")
def cabinet_notification_preferences_update(
    request: Request,
    unread_messages_email: Optional[str] = Form(default=None),
    match_events_email: Optional[str] = Form(default=None),
    system_email: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    user.notify_unread_messages_email = unread_messages_email == "on"
    user.notify_match_events_email = match_events_email == "on"
    user.notify_system_email = system_email == "on"
    db.commit()
    return _redirect_to_cabinet()


@router.get("/notifications/json")
def cabinet_notifications_json(
    request: Request,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return JSONResponse(status_code=401, content={"error": "auth required"})

    notifications = (
        db.query(UserNotification)
        .filter(UserNotification.user_id == user.id)
        .order_by(UserNotification.created_at.desc(), UserNotification.id.desc())
        .limit(8)
        .all()
    )
    unread_notifications = (
        db.query(UserNotification)
        .filter(UserNotification.user_id == user.id, UserNotification.is_read.is_(False))
        .count()
    )
    return {
        "items": _build_notification_items(notifications),
        "unread_count": unread_notifications,
    }


@router.post("/match/{match_id}/accept")
def cabinet_match_accept(
    request: Request,
    match_id: int,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    match = db.get(Match, match_id)
    if not match:
        return _redirect_to_cabinet()

    if match.user1_id != user.id and match.user2_id != user.id:
        return _redirect_to_cabinet()

    if match.status == "rejected":
        return _redirect_to_cabinet()

    if not user.is_active:
        if _is_ajax(request):
            return JSONResponse(status_code=409, content={"error": _tr(request, "cabinet.status.inactive_hint")})
        return _redirect_to_cabinet()

    was_accepted = match.status == "accepted"

    if match.user1_id == user.id:
        match.user1_accepted = True
        partner = match.user2
    else:
        match.user2_accepted = True
        partner = match.user1

    if match.user1_accepted and match.user2_accepted:
        match.status = "accepted"
        match.completed_at = datetime.now(timezone.utc)
        if not was_accepted:
            user.matches_count = (user.matches_count or 0) + 1
            if partner:
                partner.matches_count = (partner.matches_count or 0) + 1
                create_notification(
                    db,
                    user_id=partner.id,
                    type="match",
                    title="Your match was accepted",
                    body=f"{user.name or 'Your match'} accepted the match. You can now chat and coordinate the meeting.",
                    link="/profile",
                )
            create_notification(
                db,
                user_id=user.id,
                type="match",
                title="Mutual match confirmed",
                body="Both sides accepted the match. You can now continue in chat.",
                link="/profile",
            )
    else:
        match.status = "pending"
        match.completed_at = None

    db.commit()
    if match.status == "accepted":
        send_user_email_notification(
            user,
            subject="Your match is now mutual",
            body=(
                f"Hello {user.name or 'there'},\n\n"
                "Both sides accepted the match. You can now continue the conversation in chat and agree on the details.\n\n"
                f"{_profile_url()}\n"
            ),
            preference_key="notify_match_events_email",
        )
        if partner:
            send_user_email_notification(
                partner,
                subject="Your match is now mutual",
                body=(
                    f"Hello {partner.name or 'there'},\n\n"
                    "Both sides accepted the match. You can now continue the conversation in chat and agree on the details.\n\n"
                    f"{_profile_url()}\n"
                ),
                preference_key="notify_match_events_email",
            )
    if _is_ajax(request):
        return JSONResponse({"ok": True, "match_id": match.id, "status": match.status})
    return _redirect_to_cabinet()


@router.post("/match/{match_id}/reject")
def cabinet_match_reject(
    request: Request,
    match_id: int,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    match = db.get(Match, match_id)
    if not match:
        return _redirect_to_cabinet()

    if match.user1_id != user.id and match.user2_id != user.id:
        return _redirect_to_cabinet()

    if match.status == "accepted":
        return _redirect_to_cabinet()

    match.status = "rejected"
    if match.user1_id == user.id:
        match.user1_accepted = False
        partner = match.user2
    else:
        match.user2_accepted = False
        partner = match.user1

    create_notification(
        db,
        user_id=user.id,
        type="match",
        title="Match closed",
        body="This match was closed and will no longer wait for a decision.",
        link="/profile",
    )
    if partner:
        create_notification(
            db,
            user_id=partner.id,
            type="match",
            title="Match closed",
            body=f"{user.name or 'A member'} declined the match.",
            link="/profile",
        )

    db.commit()
    send_user_email_notification(
        user,
        subject="A match was closed",
        body=(
            f"Hello {user.name or 'there'},\n\n"
            "This match was closed and is no longer waiting for a decision.\n\n"
            f"{_profile_url()}\n"
        ),
        preference_key="notify_match_events_email",
    )
    if partner:
        send_user_email_notification(
            partner,
            subject="A match was closed",
            body=(
                f"Hello {partner.name or 'there'},\n\n"
                f"{user.name or 'A member'} declined the match, so this round was closed.\n\n"
                f"{_profile_url()}\n"
            ),
            preference_key="notify_match_events_email",
        )
    if _is_ajax(request):
        return JSONResponse({"ok": True, "match_id": match.id, "status": match.status})
    return _redirect_to_cabinet()


@router.post("/match/{match_id}/pin")
def cabinet_match_pin_toggle(
    request: Request,
    match_id: int,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    match = db.get(Match, match_id)
    if not match or (match.user1_id != user.id and match.user2_id != user.id):
        return _redirect_to_cabinet()

    state = _get_or_create_match_participant_state(db, match.id, user.id)
    if not state.pinned:
        pinned_count = (
            db.query(MatchParticipantState)
            .filter(
                MatchParticipantState.user_id == user.id,
                MatchParticipantState.pinned.is_(True),
                MatchParticipantState.deleted_at.is_(None),
            )
            .count()
        )
        if pinned_count >= 5:
            if _is_ajax(request):
                return JSONResponse(status_code=409, content={"error": _tr(request, "cabinet.match.pin_limit")})
            return _redirect_to_cabinet()

    state.pinned = not state.pinned
    if state.pinned:
        state.hidden = False
    state.updated_at = datetime.now(timezone.utc)
    db.commit()
    if _is_ajax(request):
        return JSONResponse({"ok": True})
    return _redirect_to_cabinet()


@router.post("/match/{match_id}/hide")
def cabinet_match_hide_toggle(
    request: Request,
    match_id: int,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    match = db.get(Match, match_id)
    if not match or (match.user1_id != user.id and match.user2_id != user.id):
        return _redirect_to_cabinet()

    state = _get_or_create_match_participant_state(db, match.id, user.id)
    state.hidden = not state.hidden
    if state.hidden:
        state.pinned = False
    state.updated_at = datetime.now(timezone.utc)
    db.commit()
    if _is_ajax(request):
        return JSONResponse({"ok": True})
    return _redirect_to_cabinet()


@router.post("/match/{match_id}/video-ready")
def cabinet_match_video_ready(
    match_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        if _is_ajax(request):
            return JSONResponse(status_code=401, content={"error": "auth required"})
        return RedirectResponse(url="/profile", status_code=303)

    match = db.query(Match).filter(Match.id == match_id).first()
    if not match or (match.user1_id != user.id and match.user2_id != user.id):
        if _is_ajax(request):
            return JSONResponse(status_code=404, content={"error": "match not found"})
        return RedirectResponse(url="/profile", status_code=303)
    if match.status != "accepted":
        if _is_ajax(request):
            return JSONResponse(status_code=409, content={"error": _tr(request, "cabinet.match.video_unavailable")})
        return RedirectResponse(url="/profile", status_code=303)

    state = _get_or_create_match_participant_state(db, match_id, user.id)
    state.video_ready = not state.video_ready
    state.updated_at = datetime.now(timezone.utc)
    partner_id = match.user2_id if match.user1_id == user.id else match.user1_id
    partner_state = _get_or_create_match_participant_state(db, match_id, partner_id)
    room_created = False
    if state.video_ready and partner_state.video_ready:
        room_created = _ensure_match_video_room(db, match, user.id)
    db.commit()

    if _is_ajax(request):
        return JSONResponse(
            {
                "ok": True,
                "match_id": match.id,
                "my_video_ready": state.video_ready,
                "partner_video_ready": bool(partner_state and partner_state.video_ready),
                "jitsi_url": match.jitsi_room_url,
                "room_created": room_created,
            }
        )
    return RedirectResponse(url="/profile", status_code=303)


@router.post("/match/{match_id}/delete")
def cabinet_match_delete(
    request: Request,
    match_id: int,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    match = db.get(Match, match_id)
    if not match or (match.user1_id != user.id and match.user2_id != user.id):
        return _redirect_to_cabinet()

    state = _get_or_create_match_participant_state(db, match.id, user.id)
    state.pinned = False
    state.hidden = False
    state.deleted_at = datetime.now(timezone.utc)
    state.updated_at = state.deleted_at
    db.commit()
    if _is_ajax(request):
        return JSONResponse({"ok": True})
    return _redirect_to_cabinet()


@router.get("/logout")
def cabinet_logout(request: Request):
    request.session.clear()
    return _redirect_to_cabinet()


@router.post("/match/{match_id}/message")
def cabinet_match_message(
    request: Request,
    match_id: int,
    message_text: str = Form(""),
    attachment: Optional[UploadFile] = File(default=None),
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    match = db.get(Match, match_id)
    if not match:
        return _redirect_to_cabinet()

    if match.user1_id != user.id and match.user2_id != user.id:
        return _redirect_to_cabinet()

    if match.status != "accepted":
        return _redirect_to_cabinet()

    recipient = match.user2 if match.user1_id == user.id else match.user1

    text = (message_text or "").strip()
    try:
        prepared_attachment = _prepare_message_attachment(request, attachment)
    except ValueError as exc:
        if _is_ajax(request):
            return JSONResponse(status_code=400, content={"error": str(exc)})
        return _redirect_to_cabinet()

    if not text and not prepared_attachment:
        if _is_ajax(request):
            return JSONResponse(status_code=400, content={"error": _tr(request, "cabinet.chat.message_required")})
        return _redirect_to_cabinet()

    attachment_path: Optional[str] = None
    attachment_name: Optional[str] = None
    attachment_content_type: Optional[str] = None
    attachment_size: Optional[int] = None
    saved_file = False

    if prepared_attachment:
        payload, suffix, attachment_name, attachment_content_type, attachment_size = prepared_attachment
        attachment_path = _save_message_attachment(match.id, payload, suffix)
        saved_file = True

    db.add(
        MatchMessage(
            match_id=match.id,
            author_id=user.id,
            text=text,
            attachment_name=attachment_name,
            attachment_path=attachment_path,
            attachment_content_type=attachment_content_type,
            attachment_size=attachment_size,
        )
    )
    if recipient:
        message_preview = text or attachment_name or _tr(request, "cabinet.chat.attachment_generic")
        create_notification(
            db,
            user_id=recipient.id,
            type="message",
            title=f"New message from {user.name or 'Your match'}",
            body=message_preview[:180],
            link="/profile",
        )
    try:
        db.commit()
    except Exception:
        db.rollback()
        if saved_file:
            target = _message_file_path(attachment_path)
            if target and target.exists():
                target.unlink(missing_ok=True)
        raise
    if _is_ajax(request):
        return JSONResponse({"ok": True, "match_id": match.id})
    return _redirect_to_cabinet()


@router.get("/match/{match_id}/card")
def cabinet_match_card_html(
    request: Request,
    match_id: int,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return JSONResponse(status_code=401, content={"error": "auth required"})

    match = db.get(Match, match_id)
    if not match or (match.user1_id != user.id and match.user2_id != user.id):
        return JSONResponse(status_code=404, content={"error": "match not found"})

    if _mark_messages_as_read(db, match, user):
        db.commit()

    _partner_id = match.user2_id if match.user1_id == user.id else match.user1_id
    item = _build_match_item(
        request,
        match,
        user,
        _get_match_participant_states(db, user.id).get(match.id),
        _get_match_participant_states(db, _partner_id).get(match.id),
    )
    if not item:
        return JSONResponse(status_code=404, content={"error": "match not found"})

    return {"html": _render_match_card(request, item, user), "status": item["status"]}


@router.get("/match/{match_id}/messages")
def cabinet_match_messages_json(
    request: Request,
    match_id: int,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return JSONResponse(status_code=401, content={"error": "auth required"})

    match = db.get(Match, match_id)
    if not match or (match.user1_id != user.id and match.user2_id != user.id):
        return JSONResponse(status_code=404, content={"error": "match not found"})

    if _mark_messages_as_read(db, match, user):
        db.commit()

    messages: List[Dict] = []
    for msg in (match.messages or []):
        payload = _serialize_match_message(request, msg, user)
        payload["created_at"] = msg.created_at.isoformat() if msg.created_at else None
        payload["read_at"] = msg.read_at.isoformat() if msg.read_at else None
        messages.append(payload)

    partner_id = match.user2_id if match.user1_id == user.id else match.user1_id
    participant_state = _get_match_participant_states(db, user.id).get(match.id)
    partner_state = _get_match_participant_states(db, partner_id).get(match.id)

    return {
        "messages": messages,
        "video_state": {
            "my_video_ready": bool(participant_state and participant_state.video_ready),
            "partner_video_ready": bool(partner_state and partner_state.video_ready),
            "video_call_ready": bool(
                participant_state
                and participant_state.video_ready
                and partner_state
                and partner_state.video_ready
                and match.jitsi_room_url
            ),
            "jitsi_url": match.jitsi_room_url or "",
        },
    }


@router.get("/message/{message_id}/download")
def cabinet_message_download(
    request: Request,
    message_id: int,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/profile", status_code=303)

    message = db.get(MatchMessage, message_id)
    if not message or not message.match:
        return RedirectResponse(url="/profile", status_code=303)

    match = message.match
    if match.user1_id != user.id and match.user2_id != user.id:
        return RedirectResponse(url="/profile", status_code=303)

    target = _message_file_path(message.attachment_path)
    if not target or not target.exists():
        return RedirectResponse(url="/profile", status_code=303)

    return FileResponse(
        path=target,
        media_type=message.attachment_content_type or "application/octet-stream",
        filename=message.attachment_name or target.name,
    )
