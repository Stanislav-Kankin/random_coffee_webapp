from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import AccountToken, User

TOKEN_TTL_MINUTES = 15
TOKEN_PURPOSE_EMAIL_VERIFY = "email_verify"
TOKEN_PURPOSE_PASSWORD_RESET = "password_reset"


def _hash_token(raw_token: str) -> str:
    return hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        raw_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def create_account_token(db: Session, user: User, *, purpose: str) -> Tuple[AccountToken, str]:
    now = datetime.now(timezone.utc)
    raw_token = secrets.token_urlsafe(32)
    token = AccountToken(
        user_id=user.id,
        purpose=purpose,
        token_hash=_hash_token(raw_token),
        expires_at=now + timedelta(minutes=TOKEN_TTL_MINUTES),
        last_sent_at=now,
    )
    db.add(token)
    db.flush()
    return token, raw_token


def invalidate_active_tokens(db: Session, user_id: int, *, purpose: str, except_token_id: int | None = None) -> None:
    now = datetime.now(timezone.utc)
    query = db.query(AccountToken).filter(
        AccountToken.user_id == user_id,
        AccountToken.purpose == purpose,
        AccountToken.consumed_at.is_(None),
    )
    if except_token_id is not None:
        query = query.filter(AccountToken.id != except_token_id)
    (
        query
        .update({AccountToken.consumed_at: now}, synchronize_session=False)
    )


def find_active_token(db: Session, raw_token: str, *, purpose: str) -> Optional[AccountToken]:
    token_hash = _hash_token((raw_token or "").strip())
    if not token_hash:
        return None

    token = (
        db.query(AccountToken)
        .filter(
            AccountToken.token_hash == token_hash,
            AccountToken.purpose == purpose,
            AccountToken.consumed_at.is_(None),
        )
        .first()
    )
    if not token:
        return None

    now = datetime.now(timezone.utc)
    expires_at = token.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        token.consumed_at = now
        db.commit()
        return None

    return token
