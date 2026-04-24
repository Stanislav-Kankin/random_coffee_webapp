from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_, select

from app.core.db import SessionLocal
from app.core.i18n import LANGUAGE_COOKIE_NAME, normalize_language, sanitize_next_url
from app.core.templating import templates
from app.models import Match, User

router = APIRouter()


LEGAL_PAGES = {
    "contact": {
        "title": "Contact BlendIn",
        "eyebrow": "Contact",
        "lead": "Use this page for support, partnership requests, moderation questions, or feedback about the product.",
        "blocks": [
            {
                "title": "General inquiries",
                "body": "Email hello@blendin.club for product questions, onboarding issues, and anything that blocks your work inside the platform.",
            },
            {
                "title": "Privacy and moderation",
                "body": "For profile review, moderation outcomes, data requests, or account access questions, contact support and include the email tied to your profile.",
            },
            {
                "title": "Partnerships",
                "body": "If you run a community and want to pilot BlendIn for your members, write a short note about your audience, geography, and desired matching format.",
            },
        ],
    },
    "privacy": {
        "title": "BlendIn Privacy Policy",
        "eyebrow": "Privacy",
        "lead": "BlendIn stores only the profile and conversation data needed to run professional introductions, moderation, and follow-up communication.",
        "blocks": [
            {
                "title": "What we collect",
                "body": "We may store your name, email, username, city, role, interests, profile text, uploaded avatar, LinkedIn data that you choose to connect, and messages exchanged inside the match chat.",
            },
            {
                "title": "How we use it",
                "body": "This data is used to create matches, show profiles to potential matches, moderate accounts, send service emails, and help participants continue the conversation safely inside BlendIn.",
            },
            {
                "title": "Your control",
                "body": "You can edit your profile, change notification settings, switch your availability off, and request account-related help through the contact page.",
            },
        ],
    },
    "terms": {
        "title": "BlendIn Terms",
        "eyebrow": "Terms",
        "lead": "BlendIn is built for respectful professional introductions. By using the service, you agree to act honestly, keep your account secure, and avoid harmful or misleading behaviour.",
        "blocks": [
            {
                "title": "Using the platform",
                "body": "Profiles should reflect real people and real intent. Do not impersonate others, misuse contact data, or use the platform for spam, harassment, or abusive sales tactics.",
            },
            {
                "title": "Moderation",
                "body": "BlendIn may review, suspend, or remove profiles that violate product rules, create trust risk, or interfere with the quality of the matching experience.",
            },
            {
                "title": "Availability and communication",
                "body": "If you accept a match, you are expected to respond in good faith. Built-in chat, video-readiness, and notification tools are provided as convenience features and may evolve over time.",
            },
        ],
    },
}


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
    return RedirectResponse(url="/profile/register", status_code=307)


@router.get("/contact")
def contact_page(request: Request):
    page = LEGAL_PAGES["contact"]
    return templates.TemplateResponse(
        "legal_page.html",
        {"request": request, "page_title": page["title"], "page": page},
    )


@router.get("/privacy")
def privacy_page(request: Request):
    page = LEGAL_PAGES["privacy"]
    return templates.TemplateResponse(
        "legal_page.html",
        {"request": request, "page_title": page["title"], "page": page},
    )


@router.get("/terms")
def terms_page(request: Request):
    page = LEGAL_PAGES["terms"]
    return templates.TemplateResponse(
        "legal_page.html",
        {"request": request, "page_title": page["title"], "page": page},
    )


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
