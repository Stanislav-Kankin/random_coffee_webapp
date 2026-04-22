import json
import random
import secrets
from datetime import datetime, timedelta, timezone
from itertools import combinations
from typing import Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy.orm import Session

from app.core.config import ADMIN_CREDENTIALS
from app.core.db import get_db
from app.core.i18n import get_language_from_request, translate
from app.core.templating import templates
from app.models import Match, User

router = APIRouter()
security = HTTPBasic()

PAIR_COOLDOWN_DAYS = 30


def _tr(request: Request, key: str, **kwargs) -> str:
    return translate(get_language_from_request(request), key, **kwargs)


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


def _split_interests(interests: Optional[str]) -> List[str]:
    if not interests:
        return []

    tags: List[str] = []
    normalized = interests.replace(";", ",").replace("\n", ",")
    for part in normalized.split(","):
        tag_name = part.strip().lower()
        if tag_name:
            tags.append(tag_name)
    return tags


def _parse_channels(raw: Optional[str]) -> set[str]:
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


def _pair_key(user1_id: int, user2_id: int) -> Tuple[int, int]:
    return tuple(sorted((user1_id, user2_id)))


def _normalize_dt(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _build_latest_pair_matches(matches: List[Match]) -> Dict[Tuple[int, int], Match]:
    latest_by_pair: Dict[Tuple[int, int], Match] = {}

    for match in matches:
        key = _pair_key(match.user1_id, match.user2_id)
        existing = latest_by_pair.get(key)
        if existing is None:
            latest_by_pair[key] = match
            continue

        existing_dt = _normalize_dt(existing.created_at) or datetime.min.replace(tzinfo=timezone.utc)
        current_dt = _normalize_dt(match.created_at) or datetime.min.replace(tzinfo=timezone.utc)
        if current_dt >= existing_dt:
            latest_by_pair[key] = match

    return latest_by_pair


def _is_profile_ready(user: User) -> bool:
    channels = _parse_channels(user.contact_channels)
    has_auth = bool(user.password_hash or user.linkedin_sub)
    return bool(user.is_active and user.name and user.email and has_auth and channels)


def _calc_match_score(user1: User, user2: User) -> int:
    score = 10

    city1 = (user1.city or "").strip().lower()
    city2 = (user2.city or "").strip().lower()
    same_city = bool(city1 and city1 == city2)

    if same_city:
        score += 24

    interests1 = set(_split_interests(user1.interests))
    interests2 = set(_split_interests(user2.interests))
    score += min(len(interests1 & interests2), 4) * 12

    goals1 = set(_split_interests(user1.goals))
    goals2 = set(_split_interests(user2.goals))
    score += min(len(goals1 & goals2), 3) * 9

    common_channels = _parse_channels(user1.contact_channels) & _parse_channels(user2.contact_channels)
    score += min(len(common_channels), 3) * 5

    if "video" in common_channels:
        score += 6

    if user1.linkedin_url and user2.linkedin_url:
        score += 4

    return score


def _run_matching_round(db: Session) -> Dict[str, int]:
    users: List[User] = db.query(User).all()
    ready_users = [user for user in users if _is_profile_ready(user)]

    if len(ready_users) < 2:
        return {
            "ready_users": len(ready_users),
            "available_users": len(ready_users),
            "busy_users": 0,
            "cooldown_skips": 0,
            "created_pairs": 0,
        }

    all_matches = db.query(Match).order_by(Match.created_at.desc()).all()
    latest_pair_matches = _build_latest_pair_matches(all_matches)

    pending_user_ids = set()
    for match in all_matches:
        if match.status == "pending":
            pending_user_ids.add(match.user1_id)
            pending_user_ids.add(match.user2_id)

    available_users = [user for user in ready_users if user.id not in pending_user_ids]
    if len(available_users) < 2:
        return {
            "ready_users": len(ready_users),
            "available_users": len(available_users),
            "busy_users": len(ready_users) - len(available_users),
            "cooldown_skips": 0,
            "created_pairs": 0,
        }

    now = datetime.now(timezone.utc)
    cooldown_skips = 0
    candidate_pairs: List[Tuple[float, int, User, User]] = []

    for user1, user2 in combinations(available_users, 2):
        latest_match = latest_pair_matches.get(_pair_key(user1.id, user2.id))
        if latest_match:
            latest_match_dt = _normalize_dt(latest_match.created_at)
            if latest_match_dt and now - latest_match_dt < timedelta(days=PAIR_COOLDOWN_DAYS):
                cooldown_skips += 1
                continue

        score = _calc_match_score(user1, user2)
        if latest_match:
            score -= 8

        candidate_pairs.append((score + random.random(), score, user1, user2))

    candidate_pairs.sort(key=lambda item: item[0], reverse=True)

    selected_user_ids = set()
    created_pairs = 0

    for _, score, user1, user2 in candidate_pairs:
        if user1.id in selected_user_ids or user2.id in selected_user_ids:
            continue

        db.add(
            Match(
                user1_id=user1.id,
                user2_id=user2.id,
                match_score=score,
                status="pending",
            )
        )
        selected_user_ids.add(user1.id)
        selected_user_ids.add(user2.id)
        created_pairs += 1

    db.commit()

    return {
        "ready_users": len(ready_users),
        "available_users": len(available_users),
        "busy_users": len(ready_users) - len(available_users),
        "cooldown_skips": cooldown_skips,
        "created_pairs": created_pairs,
    }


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

    return users_count, matches_count, recent_users, recent_matches


@router.get("/")
def admin_index(
    request: Request,
    db: Session = Depends(get_db),
    admin: str = Depends(get_current_admin),
):
    users_count, matches_count, recent_users, recent_matches = _get_dashboard_data(db)

    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "page_title": "MixIn Admin",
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
    result = _run_matching_round(db)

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

    users_count, matches_count, recent_users, recent_matches = _get_dashboard_data(db)

    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "page_title": "MixIn Admin",
            "users_count": users_count,
            "matches_count": matches_count,
            "message": message,
            "recent_users": recent_users,
            "recent_matches": recent_matches,
        },
    )
