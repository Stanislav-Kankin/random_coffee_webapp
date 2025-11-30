import json
from typing import Optional, List, Dict, Any

from fastapi import (
    APIRouter,
    Request,
    Depends,
    Query,
    Form,
    HTTPException,
)
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import User, Match
from app.utils.avatar import build_avatar

templates = Jinja2Templates(directory="app/templates")
router = APIRouter()


def _get_user(db: Session, user_id: Optional[int]) -> Optional[User]:
    if not user_id:
        return None
    return db.get(User, user_id)


def _get_user_matches(db: Session, user_id: int) -> List[Match]:
    return (
        db.query(Match)
        .filter(
            or_(
                Match.user1_id == user_id,
                Match.user2_id == user_id,
            ),
            Match.status != "rejected",
        )
        .order_by(Match.created_at.desc())
        .all()
    )


def _build_match_view(match: Match, current_user_id: int) -> Dict[str, Any]:
    if current_user_id == match.user1_id:
        partner = match.user2
        user_accepted = match.user1_accepted
        other_accepted = match.user2_accepted
    else:
        partner = match.user1
        user_accepted = match.user2_accepted
        other_accepted = match.user1_accepted

    try:
        channels = json.loads(partner.contact_channels or "{}")
    except Exception:
        channels = {}

    return {
        "id": match.id,
        "status": match.status,
        "score": match.match_score,
        "created_at": match.created_at,
        "partner": partner,
        "partner_avatar": build_avatar(partner.name or "?"),
        "channels": channels,
        "user_accepted": user_accepted,
        "other_accepted": other_accepted,
    }


@router.get("/")
def cabinet_root(
    request: Request,
    user_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    user = _get_user(db, user_id)

    matches_view: List[Dict[str, Any]] = []
    if user:
        for m in _get_user_matches(db, user.id):
            matches_view.append(_build_match_view(m, user.id))

    return templates.TemplateResponse(
        "cabinet.html",
        {
            "request": request,
            "user": user,
            "avatar": build_avatar(user.name) if user else None,
            "matches": matches_view,
        },
    )


@router.get("/register")
def cabinet_register_get(request: Request):
    return templates.TemplateResponse(
        "register.html",
        {"request": request, "errors": []},
    )


@router.post("/register")
def cabinet_register_post(
    request: Request,
    db: Session = Depends(get_db),

    name: str = Form(""),
    city: str = Form(""),
    profession: str = Form(""),
    interests: str = Form(""),
    about: str = Form(""),
    linkedin_url: str = Form(""),

    communications: list[str] = Form(default=[]),

    whatsapp_contact: str = Form(""),
    telegram_contact: str = Form(""),
    email_contact: str = Form(""),
    video_platform: str = Form(""),
    consent_privacy: str | None = Form(default=None),
):
    errors: list[str] = []

    if not name.strip():
        errors.append("Пожалуйста, укажите имя.")

    if not communications:
        errors.append("Выберите хотя бы один удобный способ общения.")

    if "whatsapp" in communications and not whatsapp_contact.strip():
        errors.append("Для WhatsApp укажите контакт.")

    if "telegram" in communications and not telegram_contact.strip():
        errors.append("Для Telegram укажите @username.")

    if "email" in communications and not email_contact.strip():
        errors.append("Для Email укажите адрес.")

    if "video" in communications and not video_platform.strip():
        errors.append("Укажите сервис видеосвязи.")

    if not consent_privacy:
        errors.append("Нужно согласиться с правилами конфиденциальности.")

    if errors:
        return templates.TemplateResponse(
            "register.html",
            {
                "request": request,
                "errors": errors,
                "form": {
                    "name": name,
                    "city": city,
                    "profession": profession,
                    "interests": interests,
                    "about": about,
                    "linkedin_url": linkedin_url,
                    "whatsapp_contact": whatsapp_contact,
                    "telegram_contact": telegram_contact,
                    "email_contact": email_contact,
                    "video_platform": video_platform,
                    "communications": communications,
                },
            },
            status_code=400,
        )

    channels = {
        "whatsapp": "whatsapp" in communications,
        "telegram": "telegram" in communications,
        "email": "email" in communications,
        "in_person": "in_person" in communications,
        "video": "video" in communications,
    }

    user = User(
        name=name.strip(),
        city=city.strip() or None,
        profession=profession.strip() or None,
        interests=interests.strip() or None,
        about=about.strip() or None,
        linkedin_url=linkedin_url.strip() or None,
        contact_channels=json.dumps(channels, ensure_ascii=False),
        whatsapp_contact=whatsapp_contact.strip() or None,
        telegram_contact=telegram_contact.strip() or None,
        email=email_contact.strip() or None,
        video_platform=video_platform.strip() or None,
        prefer_in_person=channels.get("in_person", False),
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    return RedirectResponse(
        url=f"/cabinet/?user_id={user.id}",
        status_code=303,
    )


# ===== MATCH ACTIONS =====

@router.post("/match/{match_id}/accept")
def accept_match(match_id: int, user_id: int = Query(...), db: Session = Depends(get_db)):
    match = db.get(Match, match_id)
    if not match:
        raise HTTPException(404)

    if user_id not in (match.user1_id, match.user2_id):
        raise HTTPException(404)

    if user_id == match.user1_id:
        match.user1_accepted = True
    else:
        match.user2_accepted = True

    if match.user1_accepted and match.user2_accepted:
        match.status = "accepted"
        u1 = db.get(User, match.user1_id)
        u2 = db.get(User, match.user2_id)
        u1.matches_count += 1
        u2.matches_count += 1

    db.commit()
    return RedirectResponse(url=f"/cabinet/?user_id={user_id}", status_code=303)


@router.post("/match/{match_id}/reject")
def reject_match(match_id: int, user_id: int = Query(...), db: Session = Depends(get_db)):
    match = db.get(Match, match_id)
    if not match:
        raise HTTPException(404)

    if user_id not in (match.user1_id, match.user2_id):
        raise HTTPException(404)

    if user_id == match.user1_id:
        match.user1_accepted = False
    else:
        match.user2_accepted = False

    match.status = "rejected"
    db.commit()

    return RedirectResponse(url=f"/cabinet/?user_id={user_id}", status_code=303)
