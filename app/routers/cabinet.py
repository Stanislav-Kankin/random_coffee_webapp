import json
from typing import Optional, List, Dict

from fastapi import APIRouter, Request, Depends, Query, Form
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import User

templates = Jinja2Templates(directory="app/templates")
router = APIRouter()


# -----------------------------
# Вспомогалки
# -----------------------------


def _get_user(db: Session, user_id: Optional[int]) -> Optional[User]:
    if not user_id:
        return None
    return db.get(User, user_id)


def _build_avatar(user: User) -> Dict[str, str]:
    """
    Простая генерация аватарки: инициалы + цвет по id.
    """
    name = (user.name or "").strip()
    if not name:
        initials = "🙂"
    else:
        parts = name.split()
        if len(parts) == 1:
            initials = parts[0][0].upper()
        else:
            initials = (parts[0][0] + parts[1][0]).upper()

    palette = [
        "#FDE68A",  # amber-200
        "#A5B4FC",  # indigo-300
        "#6EE7B7",  # emerald-300
        "#FCA5A5",  # red-300
        "#F9A8D4",  # pink-300
        "#7DD3FC",  # sky-300
    ]
    idx = (user.id or 0) % len(palette)
    return {
        "initials": initials,
        "color": palette[idx],
    }


def _build_interest_tags(user: User) -> List[Dict[str, str]]:
    """
    Разбираем строку интересов на теги и даём каждому мягкий цвет.
    """
    raw = (user.interests or "").strip()
    if not raw:
        return []

    # разделяем по запятым / точкам с запятой / переносам
    parts: List[str] = []
    for chunk in raw.replace(";", ",").split(","):
        t = chunk.strip()
        if t:
            parts.append(t)

    if not parts:
        return []

    palette = [
        "#FDE68A",  # amber-200
        "#BFDBFE",  # blue-200
        "#BBF7D0",  # green-200
        "#FBCFE8",  # pink-200
        "#E9D5FF",  # purple-200
        "#BAE6FD",  # sky-200
    ]

    tags: List[Dict[str, str]] = []
    for i, name in enumerate(parts):
        color = palette[i % len(palette)]
        tags.append({"name": name, "color": color})
    return tags


# -----------------------------
# Роуты кабинета
# -----------------------------


@router.get("/")
def cabinet_root(
    request: Request,
    user_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    user = _get_user(db, user_id)

    # Если пользователя нет — просто отрисовываем "пустой" кабинет
    if not user:
        return templates.TemplateResponse(
            "cabinet.html",
            {
                "request": request,
                "user": None,
                # чтобы шаблон не падал, даже если где-то есть проверки
                "avatar": None,
                "interests_tags": [],
                "matches": [],
            },
        )

    avatar = _build_avatar(user)
    interests_tags = _build_interest_tags(user)

    # Пока аккуратно: список мэтчей оставим пустым, позже подцепим реальную выборку из БД
    matches: list = []

    return templates.TemplateResponse(
        "cabinet.html",
        {
            "request": request,
            "user": user,
            "avatar": avatar,
            "interests_tags": interests_tags,
            "matches": matches,
        },
    )


@router.get("/register")
def cabinet_register_get(
    request: Request,
):
    # Просто рендер пустой формы
    return templates.TemplateResponse(
        "register.html",
        {
            "request": request,
            "errors": [],
            "form": {},
        },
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
        errors.append("Для WhatsApp укажите контакт (номер или ссылку).")

    if "telegram" in communications and not telegram_contact.strip():
        errors.append("Для Telegram укажите @username или ссылку.")

    if "email" in communications and not email_contact.strip():
        errors.append("Для Email укажите адрес.")

    if "video" in communications and not video_platform.strip():
        errors.append("Укажите сервис для видеосвязи (Zoom / Meet / Teams / другое).")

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

    user = User(
        name=name.strip(),
        city=city.strip() or None,
        profession=profession.strip() or None,
        interests=interests.strip() or None,
        about=about.strip() or None,
        linkedin_url=linkedin_url.strip() or None,
        whatsapp_contact=whatsapp_contact.strip() or None,
        telegram_contact=telegram_contact.strip() or None,
        email=email_contact.strip() or None,
        video_platform=video_platform.strip() or None,
        contact_channels=json.dumps(communications, ensure_ascii=False),
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    return RedirectResponse(
        url=f"/cabinet/?user_id={user.id}",
        status_code=303,
    )
