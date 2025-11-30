import random
from typing import List

from fastapi import APIRouter, Request, Depends
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import User, Match

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


def _run_matching_round(db: Session) -> int:
    """Очень простой мэтчинг: случайно разбиваем пользователей по парам.

    Алгоритм:
    - берём всех пользователей;
    - перемешиваем;
    - идём по списку по 2;
    - если пары раньше не было (кроме rejected) — создаём Match;
    - в score учитываем совпадение по городу и интересам.
    """
    users: List[User] = db.query(User).order_by(User.id).all()
    if len(users) < 2:
        return 0

    random.shuffle(users)
    created = 0

    for i in range(0, len(users) - 1, 2):
        u1 = users[i]
        u2 = users[i + 1]

        if u1.id == u2.id:
            continue

        # Проверяем, что такой мэтч ещё не активен
        existing = (
            db.query(Match)
            .filter(
                or_(
                    (Match.user1_id == u1.id) & (Match.user2_id == u2.id),
                    (Match.user1_id == u2.id) & (Match.user2_id == u1.id),
                ),
                Match.status != "rejected",
            )
            .first()
        )
        if existing:
            continue

        score = 10  # базовые баллы

        # Совпадение по городу
        if u1.city and u2.city and u1.city.strip().lower() == u2.city.strip().lower():
            score += 30

        # Немного магии по интересам
        if u1.interests and u2.interests:
            s1 = {x.strip().lower() for x in u1.interests.split(",") if x.strip()}
            s2 = {x.strip().lower() for x in u2.interests.split(",") if x.strip()}
            common = s1 & s2
            score += len(common) * 15

        match = Match(
            user1_id=u1.id,
            user2_id=u2.id,
            match_score=score,
        )
        db.add(match)
        created += 1

    db.commit()
    return created


@router.get("/")
def admin_index(request: Request, db: Session = Depends(get_db)):
    users_count = db.query(User).count()
    matches_count = db.query(Match).count()

    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "users_count": users_count,
            "matches_count": matches_count,
            "message": None,
        },
    )


@router.post("/run")
def admin_run_matching(request: Request, db: Session = Depends(get_db)):
    created = _run_matching_round(db)

    if created == 0:
        message = "Недостаточно пользователей для мэтчинга или пары уже существуют."
    else:
        message = f"Создано пар в этом раунде: {created}"

    users_count = db.query(User).count()
    matches_count = db.query(Match).count()

    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "users_count": users_count,
            "matches_count": matches_count,
            "message": message,
        },
    )
