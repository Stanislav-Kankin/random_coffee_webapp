import random
import secrets
from typing import List

from fastapi import (
    APIRouter,
    Request,
    Depends,
    HTTPException,
    status,
)
from fastapi.templating import Jinja2Templates
    # HTTP Basic для простой защиты админки
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy import or_, and_
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.config import ADMIN_CREDENTIALS
from app.models import User, Match

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")

security = HTTPBasic()


def get_current_admin(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    """
    Простейшая HTTP Basic авторизация для админки.
    Логины/пароли берём из переменной окружения ADMIN_CREDENTIALS.
    """
    # проверяем, что логин есть среди админов
    if credentials.username not in ADMIN_CREDENTIALS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )

    # сверяем пароль
    correct_password = ADMIN_CREDENTIALS[credentials.username]

    if not secrets.compare_digest(credentials.password, correct_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )

    return credentials.username


def _split_interests(interests: str | None) -> List[str]:
    """
    Разбиваем строку интересов "a, b, c" на список тегов в нижнем регистре.
    """
    if not interests:
        return []
    tags: List[str] = []
    for part in interests.split(","):
        name = part.strip().lower()
        if name:
            tags.append(name)
    return tags


def _calc_match_score(user1: User, user2: User) -> int:
    """
    Простейший скоринг:
      +20 за одинаковый город
      +10 за каждый общий интерес
    """
    score = 0

    if user1.city and user2.city:
        if user1.city.strip().lower() == user2.city.strip().lower():
            score += 20

    tags1 = set(_split_interests(user1.interests))
    tags2 = set(_split_interests(user2.interests))
    common = tags1 & tags2

    score += len(common) * 10
    return score


def _run_matching_round(db: Session) -> int:
    """
    Запускаем раунд мэтчинга:
    - Берём всех пользователей (можно отфильтровать "мусор" по желанию)
    - Перемешиваем
    - Пары пользователей -> создаём Match, если его ещё нет
    """
    users: List[User] = db.query(User).all()

    # Можно отфильтровать тех, у кого вообще нет контактов
    filtered_users: List[User] = []
    for u in users:
        channels_raw = (u.contact_channels or "").strip()
        if channels_raw and channels_raw != "[]":
            filtered_users.append(u)

    users = filtered_users

    if len(users) < 2:
        return 0

    random.shuffle(users)

    created = 0

    for i in range(0, len(users) - 1, 2):
        u1 = users[i]
        u2 = users[i + 1]

        if u1.id == u2.id:
            continue

        # Проверяем, нет ли уже такого мэтча (в любую сторону)
        existing = (
            db.query(Match)
            .filter(
                or_(
                    and_(Match.user1_id == u1.id, Match.user2_id == u2.id),
                    and_(Match.user1_id == u2.id, Match.user2_id == u1.id),
                )
            )
            .first()
        )
        if existing:
            continue

        score = _calc_match_score(u1, u2)

        match = Match(
            user1_id=u1.id,
            user2_id=u2.id,
            match_score=score,
            status="pending",
        )
        db.add(match)
        created += 1

    db.commit()
    return created


def _get_dashboard_data(db: Session):
    """
    Вспомогательная функция: собираем данные для админки.
    """
    users_count = db.query(User).count()
    matches_count = db.query(Match).count()

    # последние 10 пользователей
    recent_users = (
        db.query(User)
        .order_by(User.created_at.desc())
        .limit(10)
        .all()
    )

    # последние 10 мэтчей
    recent_matches = (
        db.query(Match)
        .order_by(Match.created_at.desc())
        .limit(10)
        .all()
    )

    return users_count, matches_count, recent_users, recent_matches


@router.get("/")
def admin_index(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    """
    GET /admin — показываем статистику и последние записи.
    """
    users_count, matches_count, recent_users, recent_matches = _get_dashboard_data(db)

    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "page_title": "Админ-панель",
            "users_count": users_count,
            "matches_count": matches_count,
            "message": None,
            "recent_users": recent_users,
            "recent_matches": recent_matches,
        },
    )


@router.post("/")
def admin_run_round(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    """
    POST /admin — запуск раунда мэтчинга по кнопке.
    """
    created = _run_matching_round(db)

    if created:
        message = f"Создано пар в этом раунде: {created}"
    else:
        message = "Новых пар не создано — недостаточно пользователей или пары уже существуют."

    users_count, matches_count, recent_users, recent_matches = _get_dashboard_data(db)

    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "page_title": "Админ-панель",
            "users_count": users_count,
            "matches_count": matches_count,
            "message": message,
            "recent_users": recent_users,
            "recent_matches": recent_matches,
        },
    )
