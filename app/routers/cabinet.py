import json
import re
import secrets
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.i18n import get_language_from_request, translate
from app.core.db import get_db
from app.core.templating import templates
from app.models import Match, MatchMessage, User
from app.utils.auth import hash_password, verify_password

router = APIRouter()

LEGACY_USER_COOKIE = "rc_user_id"
USERNAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
PASSWORD_SPECIAL_CHARS = "!@#$%^&*_.-?"
ALLOWED_COMMUNICATIONS = {"whatsapp", "telegram", "email", "video", "in_person"}
ALLOWED_AVATAR_CONTENT_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
ALLOWED_AVATAR_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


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
    response = RedirectResponse(url="/cabinet", status_code=303)
    response.delete_cookie(LEGACY_USER_COOKIE)
    return response


def _normalize_username(raw: str) -> str:
    return raw.strip().lower()


def _normalize_identifier(raw: str) -> str:
    return raw.strip().lower()


def _password_is_valid(password: str) -> bool:
    has_upper = any(char.isupper() for char in password)
    has_digit = any(char.isdigit() for char in password)
    has_special = any(char in PASSWORD_SPECIAL_CHARS for char in password)
    return len(password) >= 8 and has_upper and has_digit and has_special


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
        "image_url": user.avatar_path,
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


def _build_messages_list(match: Match, user: User) -> List[Dict]:
    return [
        {
            "id": msg.id,
            "author_id": msg.author_id,
            "is_self": msg.author_id == user.id,
            "text": msg.text,
            "created_at": msg.created_at,
        }
        for msg in (match.messages or [])
    ]


def _build_match_items(db: Session, user: User) -> List[Dict]:
    query = (
        db.query(Match)
        .filter(or_(Match.user1_id == user.id, Match.user2_id == user.id))
        .order_by(Match.created_at.desc())
    )

    items: List[Dict] = []
    user_channels = _parse_channels(user.contact_channels or "[]")

    for match in query.all():
        if match.user1_id == user.id:
            partner = match.user2
            user_accepted = match.user1_accepted
            other_accepted = match.user2_accepted
        else:
            partner = match.user1
            user_accepted = match.user2_accepted
            other_accepted = match.user1_accepted

        if not partner:
            continue

        partner_channels = _parse_channels(partner.contact_channels or "[]")
        common_channels = user_channels & partner_channels

        items.append(
            {
                "id": match.id,
                "status": match.status,
                "user_accepted": user_accepted,
                "other_accepted": other_accepted,
                "score": match.match_score,
                "created_at": match.created_at,
                "partner": partner,
                "partner_avatar": _build_avatar(partner),
                "channels": {
                    "whatsapp": "whatsapp" in common_channels,
                    "telegram": "telegram" in common_channels,
                    "email": "email" in common_channels,
                    "video": "video" in common_channels,
                    "in_person": "in_person" in common_channels,
                },
                "messages": _build_messages_list(match, user),
            }
        )

    return items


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
        return templates.TemplateResponse(
            "cabinet.html",
            {
                "request": request,
                "user": None,
                "avatar": None,
                "interests_tags": [],
                "matches": [],
            },
        )

    return templates.TemplateResponse(
        "cabinet.html",
        {
            "request": request,
            "user": user,
            "avatar": _build_avatar(user),
            "interests_tags": _build_interest_tags(user),
            "matches": _build_match_items(db, user),
        },
    )


@router.post("/login")
def cabinet_login_post(
    request: Request,
    db: Session = Depends(get_db),
    identifier: str = Form(""),
    password: str = Form(""),
):
    identifier_clean = _normalize_identifier(identifier)
    if not identifier_clean:
        return _login_error(request, _tr(request, "login.error.identifier_required"))

    user = (
        db.query(User)
        .filter(or_(User.email == identifier_clean, User.username == identifier_clean))
        .first()
    )
    if not user:
        return _login_error(request, _tr(request, "login.error.user_not_found"), identifier_clean)

    if not user.password_hash:
        return _login_error(request, _tr(request, "login.error.no_password_set"), identifier_clean)

    if not verify_password(password, user.password_hash):
        return _login_error(request, _tr(request, "login.error.invalid_password"), identifier_clean)

    request.session.clear()
    request.session["user_id"] = user.id
    return _redirect_to_cabinet()


@router.get("/register")
def cabinet_register_get(
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = _get_current_user(request, db)
    if not current_user:
        return templates.TemplateResponse(
            "register.html",
            {
                "request": request,
                "errors": [],
                "form": {},
            },
        )

    try:
        communications = json.loads(current_user.contact_channels or "[]")
    except Exception:
        communications = []

    return templates.TemplateResponse(
        "register.html",
        {
            "request": request,
            "errors": [],
            "editing": True,
            "form": {
                "name": current_user.name or "",
                "username": current_user.username or "",
                "email": current_user.email or "",
                "city": current_user.city or "",
                "profession": current_user.profession or "",
                "interests": current_user.interests or "",
                "about": current_user.about or "",
                "linkedin_url": current_user.linkedin_url or "",
                "avatar_path": current_user.avatar_path or "",
                "communications": communications,
                "whatsapp_contact": current_user.whatsapp_contact or "",
                "telegram_contact": current_user.telegram_contact or "",
                "video_platform": current_user.video_platform or "",
            },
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
    interests: str = Form(""),
    about: str = Form(""),
    communications: List[str] = Form(default=[]),
    whatsapp_contact: str = Form(""),
    telegram_contact: str = Form(""),
    video_platform: str = Form(""),
    consent_privacy: Optional[str] = Form(default=None),
):
    current_user = _get_current_user(request, db)
    editing = current_user is not None
    errors: List[str] = []

    name_clean = name.strip()
    username_clean = _normalize_username(username)
    email_clean = email.strip().lower()
    password_input = password or ""
    confirm_password_input = confirm_password or ""
    remove_profile_photo_selected = bool(remove_profile_photo)
    unique_communications = [
        channel for channel in dict.fromkeys(communications) if channel in ALLOWED_COMMUNICATIONS
    ]
    avatar_upload: Optional[Tuple[bytes, str]] = None

    try:
        avatar_upload = _prepare_avatar_upload(request, profile_photo)
    except ValueError as exc:
        errors.append(str(exc))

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

    if not unique_communications:
        errors.append(_tr(request, "register.error.communication_required"))

    if "whatsapp" in unique_communications and not whatsapp_contact.strip():
        errors.append(_tr(request, "register.error.whatsapp_required"))

    if "telegram" in unique_communications and not telegram_contact.strip():
        errors.append(_tr(request, "register.error.telegram_required"))

    if "video" in unique_communications and not video_platform.strip():
        errors.append(_tr(request, "register.error.video_required"))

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
        "linkedin_url": linkedin_url,
        "avatar_path": current_user.avatar_path if current_user else "",
        "interests": interests,
        "about": about,
        "communications": unique_communications,
        "whatsapp_contact": whatsapp_contact,
        "telegram_contact": telegram_contact,
        "video_platform": video_platform,
    }

    if errors:
        return templates.TemplateResponse(
            "register.html",
            {
                "request": request,
                "errors": errors,
                "form": form_data,
                "editing": editing,
            },
            status_code=400,
        )

    user = current_user or User()
    if current_user is None:
        db.add(user)

    user.name = name_clean
    user.username = username_clean
    user.email = email_clean or None
    user.city = city.strip() or None
    user.profession = profession.strip() or None
    user.linkedin_url = linkedin_url.strip() or None
    user.interests = interests.strip() or None
    user.about = about.strip() or None
    user.whatsapp_contact = whatsapp_contact.strip() or None
    user.telegram_contact = telegram_contact.strip() or None
    user.video_platform = video_platform.strip() or None
    user.prefer_in_person = "in_person" in unique_communications
    user.contact_channels = json.dumps(unique_communications, ensure_ascii=False)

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
    return _redirect_to_cabinet()


@router.get("/profile/edit")
def cabinet_profile_edit(
    request: Request,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/cabinet/register", status_code=303)

    try:
        communications = json.loads(user.contact_channels or "[]")
    except Exception:
        communications = []

    return templates.TemplateResponse(
        "register.html",
        {
            "request": request,
            "errors": [],
            "editing": True,
            "form": {
                "name": user.name or "",
                "username": user.username or "",
                "email": user.email or "",
                "city": user.city or "",
                "profession": user.profession or "",
                "interests": user.interests or "",
                "about": user.about or "",
                "linkedin_url": user.linkedin_url or "",
                "avatar_path": user.avatar_path or "",
                "communications": communications,
                "whatsapp_contact": user.whatsapp_contact or "",
                "telegram_contact": user.telegram_contact or "",
                "video_platform": user.video_platform or "",
            },
        },
    )


@router.post("/match/{match_id}/accept")
def cabinet_match_accept(
    request: Request,
    match_id: int,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/cabinet", status_code=303)

    match = db.get(Match, match_id)
    if not match:
        return _redirect_to_cabinet()

    if match.user1_id != user.id and match.user2_id != user.id:
        return _redirect_to_cabinet()

    if match.status == "rejected":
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
        if not was_accepted:
            user.matches_count = (user.matches_count or 0) + 1
            if partner:
                partner.matches_count = (partner.matches_count or 0) + 1
    else:
        match.status = "pending"

    db.commit()
    return _redirect_to_cabinet()


@router.post("/match/{match_id}/reject")
def cabinet_match_reject(
    request: Request,
    match_id: int,
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/cabinet", status_code=303)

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
    else:
        match.user2_accepted = False

    db.commit()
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
    db: Session = Depends(get_db),
):
    user = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/cabinet", status_code=303)

    match = db.get(Match, match_id)
    if not match:
        return _redirect_to_cabinet()

    if match.user1_id != user.id and match.user2_id != user.id:
        return _redirect_to_cabinet()

    if match.status != "accepted":
        return _redirect_to_cabinet()

    text = (message_text or "").strip()
    if not text:
        return _redirect_to_cabinet()

    db.add(
        MatchMessage(
            match_id=match.id,
            author_id=user.id,
            text=text,
        )
    )
    db.commit()
    return _redirect_to_cabinet()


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

    messages: List[Dict] = []
    for msg in (match.messages or []):
        messages.append(
            {
                "id": msg.id,
                "author_id": msg.author_id,
                "is_self": msg.author_id == user.id,
                "text": msg.text,
                "created_at": msg.created_at.isoformat() if msg.created_at else None,
            }
        )

    return {"messages": messages}
