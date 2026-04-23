from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_, select

from app.core.db import SessionLocal
from app.core.i18n import LANGUAGE_COOKIE_NAME, normalize_language, sanitize_next_url
from app.core.templating import templates
from app.models import Match, User

router = APIRouter()


def _format_compact_number(value: int) -> str:
    if value >= 1000:
        return f"{value:,}".replace(",", " ")
    return str(value)


def _load_home_stats() -> dict[str, str]:
    week_ago = datetime.now(timezone.utc) - timedelta(days=7)

    with SessionLocal() as db:
        matched_users = db.scalar(
            select(func.count(func.distinct(User.id))).where(
                or_(
                    User.id.in_(select(Match.user1_id).where(Match.status == "accepted")),
                    User.id.in_(select(Match.user2_id).where(Match.status == "accepted")),
                )
            )
        ) or 0

        accepted_matches = db.scalar(
            select(func.count()).select_from(Match).where(Match.status == "accepted")
        ) or 0
        rejected_matches = db.scalar(
            select(func.count()).select_from(Match).where(Match.status == "rejected")
        ) or 0
        decided_matches = accepted_matches + rejected_matches
        acceptance_rate = round((accepted_matches / decided_matches) * 100) if decided_matches else 0

        active_cities = db.scalar(
            select(func.count(func.distinct(User.city))).where(
                User.is_active.is_(True),
                User.moderation_status == "approved",
                User.city.is_not(None),
                User.city != "",
            )
        ) or 0

        weekly_matches = db.scalar(
            select(func.count()).select_from(Match).where(Match.created_at >= week_ago)
        ) or 0

    return {
        "professionals_matched": _format_compact_number(matched_users),
        "acceptance_rate": f"{acceptance_rate}%",
        "active_cities": str(active_cities),
        "weekly_matches": _format_compact_number(weekly_matches),
    }


@router.get("/")
def index(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "page_title": "BlendIn",
            "home_stats": _load_home_stats(),
        },
    )


@router.get("/register")
def register_redirect():
    return RedirectResponse(url="/cabinet/register", status_code=307)


@router.get("/language/{lang}")
def set_language(request: Request, lang: str, next: str = "/"):
    chosen_lang = normalize_language(lang)
    target_url = sanitize_next_url(next)

    response = RedirectResponse(url=target_url, status_code=303)
    response.set_cookie(
        key=LANGUAGE_COOKIE_NAME,
        value=chosen_lang,
        max_age=60 * 60 * 24 * 365,
        samesite="lax",
        httponly=False,
    )
    return response
