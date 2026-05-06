from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from itertools import combinations
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Match, MatchRequest, MatchParticipantState, MatchingSettings, User
from app.services.notifications import create_bulk_notifications, send_user_email_notification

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


def get_pending_match_user_ids(db: Session) -> set[int]:
    pending_user_ids: set[int] = set()
    for match in db.query(Match).filter(Match.status == "pending").all():
        pending_user_ids.add(match.user1_id)
        pending_user_ids.add(match.user2_id)
    return pending_user_ids


def is_profile_ready(user: User) -> bool:
    channels = _parse_channels(user.contact_channels)
    has_auth = bool(user.password_hash or user.linkedin_sub)
    return bool(
        user.is_active
        and user.moderation_status == "approved"
        and user.name
        and user.email
        and user.email_verified_at
        and has_auth
        and channels
    )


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


def _build_eligible_users(db: Session, user_ids: Optional[Iterable[int]] = None) -> List[User]:
    query = db.query(User)
    if user_ids is not None:
        normalized_ids = [int(user_id) for user_id in user_ids if user_id]
        if not normalized_ids:
            return []
        query = query.filter(User.id.in_(normalized_ids))

    users = query.all()
    return [user for user in users if is_profile_ready(user)]


def _available_ready_users(db: Session, eligible_user_ids: Optional[Iterable[int]] = None) -> List[User]:
    ready_users = _build_eligible_users(db, eligible_user_ids)
    pending_user_ids = get_pending_match_user_ids(db)
    return [user for user in ready_users if user.id not in pending_user_ids]


def _record_match_participant_state(db: Session, match_id: int, user_ids: Iterable[int]) -> None:
    for user_id in user_ids:
        db.add(MatchParticipantState(match_id=match_id, user_id=user_id))


def run_matching_round(
    db: Session,
    *,
    eligible_user_ids: Optional[Iterable[int]] = None,
    source: str = "admin",
) -> Dict[str, int | List[int] | List[int]]:
    ready_users = _build_eligible_users(db, eligible_user_ids)

    if len(ready_users) < 2:
        return {
            "ready_users": len(ready_users),
            "available_users": len(ready_users),
            "busy_users": 0,
            "cooldown_skips": 0,
            "created_pairs": 0,
            "created_match_ids": [],
            "matched_user_ids": [],
        }

    all_matches = db.query(Match).order_by(Match.created_at.desc()).all()
    latest_pair_matches = _build_latest_pair_matches(all_matches)

    pending_user_ids = get_pending_match_user_ids(db)
    available_users = [user for user in ready_users if user.id not in pending_user_ids]
    if len(available_users) < 2:
        return {
            "ready_users": len(ready_users),
            "available_users": len(available_users),
            "busy_users": len(ready_users) - len(available_users),
            "cooldown_skips": 0,
            "created_pairs": 0,
            "created_match_ids": [],
            "matched_user_ids": [],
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
    created_match_ids: List[int] = []
    matched_user_ids: List[int] = []
    email_pairs: List[Tuple[User, User]] = []

    for _, score, user1, user2 in candidate_pairs:
        if user1.id in selected_user_ids or user2.id in selected_user_ids:
            continue

        match = Match(
            user1_id=user1.id,
            user2_id=user2.id,
            match_score=score,
            status="pending",
            source=source,
        )
        db.add(match)
        db.flush()
        _record_match_participant_state(db, match.id, [user1.id, user2.id])
        create_bulk_notifications(
            db,
            user_ids=[user1.id, user2.id],
            type="match",
            title="New match ready",
            body="A new match is waiting for your decision in MeetIn.",
            link="/profile",
        )
        selected_user_ids.add(user1.id)
        selected_user_ids.add(user2.id)
        matched_user_ids.extend([user1.id, user2.id])
        created_match_ids.append(match.id)
        created_pairs += 1
        email_pairs.append((user1, user2))

    if matched_user_ids:
        processed_at = datetime.now(timezone.utc)
        for request in (
            db.query(MatchRequest)
            .filter(MatchRequest.user_id.in_(matched_user_ids), MatchRequest.status == "pending")
            .all()
        ):
            request.status = "matched"
            request.processed_at = processed_at

    db.commit()

    for user1, user2 in email_pairs:
        send_user_email_notification(
            user1,
            subject="A new match is ready for you",
            body=(
                f"Hello {user1.name or 'there'},\n\n"
                f"You have a new match with {user2.name or 'another member'}.\n"
                "Open your profile to review the match and decide whether to accept it.\n\n"
                f"{settings.PUBLIC_BASE_URL}/profile\n"
            ),
            preference_key="notify_match_events_email",
        )
        send_user_email_notification(
            user2,
            subject="A new match is ready for you",
            body=(
                f"Hello {user2.name or 'there'},\n\n"
                f"You have a new match with {user1.name or 'another member'}.\n"
                "Open your profile to review the match and decide whether to accept it.\n\n"
                f"{settings.PUBLIC_BASE_URL}/profile\n"
            ),
            preference_key="notify_match_events_email",
        )

    return {
        "ready_users": len(ready_users),
        "available_users": len(available_users),
        "busy_users": len(ready_users) - len(available_users),
        "cooldown_skips": cooldown_skips,
        "created_pairs": created_pairs,
        "created_match_ids": created_match_ids,
        "matched_user_ids": matched_user_ids,
    }


def get_matching_settings(db: Session) -> MatchingSettings:
    match_settings = db.query(MatchingSettings).order_by(MatchingSettings.id.asc()).first()
    if match_settings:
        return match_settings

    match_settings = MatchingSettings(auto_enabled=False, frequency="weekly", min_active_users=10, threshold_enabled=False)
    db.add(match_settings)
    db.commit()
    db.refresh(match_settings)
    return match_settings


def count_user_activity(db: Session) -> Dict[str, int]:
    active_users = db.query(User).filter(User.is_active.is_(True)).count()
    inactive_users = db.query(User).filter(User.is_active.is_(False)).count()
    ready_active_users = sum(1 for user in db.query(User).filter(User.is_active.is_(True)).all() if is_profile_ready(user))
    available_ready_users = len(_available_ready_users(db))
    pending_requests = db.query(MatchRequest).filter(MatchRequest.status == "pending").count()
    return {
        "active_users": active_users,
        "inactive_users": inactive_users,
        "ready_active_users": ready_active_users,
        "available_ready_users": available_ready_users,
        "pending_requests": pending_requests,
    }


def next_scheduled_time(from_dt: datetime, frequency: str) -> datetime:
    current = _normalize_dt(from_dt) or datetime.now(timezone.utc)
    if frequency == "daily":
        return current + timedelta(days=1)
    if frequency == "monthly":
        return current + timedelta(days=30)
    return current + timedelta(days=7)


def get_pending_requests(db: Session) -> List[MatchRequest]:
    return (
        db.query(MatchRequest)
        .filter(MatchRequest.status == "pending")
        .order_by(MatchRequest.created_at.asc(), MatchRequest.id.asc())
        .all()
    )


def join_match_request_queue(db: Session, user: User) -> MatchRequest:
    existing = (
        db.query(MatchRequest)
        .filter(MatchRequest.user_id == user.id, MatchRequest.status == "pending")
        .order_by(MatchRequest.created_at.desc(), MatchRequest.id.desc())
        .first()
    )
    if existing:
        return existing

    request = MatchRequest(user_id=user.id, status="pending")
    db.add(request)
    db.commit()
    db.refresh(request)
    return request


def cancel_match_request_queue(db: Session, user: User) -> None:
    pending_request = (
        db.query(MatchRequest)
        .filter(MatchRequest.user_id == user.id, MatchRequest.status == "pending")
        .order_by(MatchRequest.created_at.desc(), MatchRequest.id.desc())
        .first()
    )
    if not pending_request:
        return

    pending_request.status = "cancelled"
    pending_request.processed_at = datetime.now(timezone.utc)
    db.commit()


def get_user_pending_request(db: Session, user_id: int) -> Optional[MatchRequest]:
    return (
        db.query(MatchRequest)
        .filter(MatchRequest.user_id == user_id, MatchRequest.status == "pending")
        .order_by(MatchRequest.created_at.desc(), MatchRequest.id.desc())
        .first()
    )


def run_requested_matching_round(db: Session) -> Dict[str, int]:
    pending_requests = get_pending_requests(db)
    if len(pending_requests) < 2:
        return {"queued_users": len(pending_requests), "created_pairs": 0}

    oldest = _normalize_dt(pending_requests[0].created_at)
    now = datetime.now(timezone.utc)
    if oldest and now - oldest < timedelta(minutes=settings.ON_DEMAND_MATCH_WINDOW_MINUTES):
        return {"queued_users": len(pending_requests), "created_pairs": 0}

    request_user_ids = [request.user_id for request in pending_requests]
    result = run_matching_round(db, eligible_user_ids=request_user_ids, source="request")
    matched_user_ids = set(int(user_id) for user_id in result.get("matched_user_ids", []))

    processed_at = datetime.now(timezone.utc)
    for request in pending_requests:
        if request.user_id in matched_user_ids:
            request.status = "matched"
            request.processed_at = processed_at

    db.commit()
    return {
        "queued_users": len(pending_requests),
        "created_pairs": int(result["created_pairs"]),
    }
