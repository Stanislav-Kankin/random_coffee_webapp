from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from itertools import combinations
from typing import Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.models import Match, MatchingSettings, User

PAIR_COOLDOWN_DAYS = 30
MATCHING_FREQUENCIES = ("daily", "weekly", "monthly")


def _split_tags(raw: Optional[str]) -> List[str]:
    if not raw:
        return []

    tags: List[str] = []
    normalized = raw.replace(";", ",").replace("\n", ",")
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
    return value.astimezone(timezone.utc)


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


def is_profile_ready(user: User) -> bool:
    channels = _parse_channels(user.contact_channels)
    has_auth = bool(user.password_hash or user.linkedin_sub)
    return bool(user.is_active and user.name and user.email and has_auth and channels)


def calc_match_score(user1: User, user2: User) -> int:
    score = 10

    city1 = (user1.city or "").strip().lower()
    city2 = (user2.city or "").strip().lower()
    same_city = bool(city1 and city1 == city2)

    if same_city:
        score += 24

    interests1 = set(_split_tags(user1.interests))
    interests2 = set(_split_tags(user2.interests))
    score += min(len(interests1 & interests2), 4) * 12

    goals1 = set(_split_tags(user1.goals))
    goals2 = set(_split_tags(user2.goals))
    score += min(len(goals1 & goals2), 3) * 9

    common_channels = _parse_channels(user1.contact_channels) & _parse_channels(user2.contact_channels)
    score += min(len(common_channels), 3) * 5

    if "video" in common_channels:
        score += 6

    if user1.linkedin_url and user2.linkedin_url:
        score += 4

    return score


def run_matching_round(db: Session) -> Dict[str, int]:
    users: List[User] = db.query(User).all()
    ready_users = [user for user in users if is_profile_ready(user)]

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

        score = calc_match_score(user1, user2)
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


def get_matching_settings(db: Session) -> MatchingSettings:
    settings = db.query(MatchingSettings).order_by(MatchingSettings.id.asc()).first()
    if settings:
        return settings

    settings = MatchingSettings(auto_enabled=False, frequency="weekly", min_active_users=10)
    db.add(settings)
    db.commit()
    db.refresh(settings)
    return settings


def count_user_activity(db: Session) -> Dict[str, int]:
    active_users = db.query(User).filter(User.is_active.is_(True)).count()
    inactive_users = db.query(User).filter(User.is_active.is_(False)).count()
    ready_active_users = sum(1 for user in db.query(User).filter(User.is_active.is_(True)).all() if is_profile_ready(user))
    return {
        "active_users": active_users,
        "inactive_users": inactive_users,
        "ready_active_users": ready_active_users,
    }


def next_scheduled_time(from_dt: datetime, frequency: str) -> datetime:
    current = _normalize_dt(from_dt) or datetime.now(timezone.utc)
    if frequency == "daily":
        return current + timedelta(days=1)
    if frequency == "monthly":
        return current + timedelta(days=30)
    return current + timedelta(days=7)
