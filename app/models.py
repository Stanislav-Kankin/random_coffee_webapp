from __future__ import annotations

from datetime import datetime
from typing import Optional, List

from sqlalchemy import (
    String,
    Integer,
    Boolean,
    Text,
    DateTime,
    ForeignKey,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Базовый класс моделей."""
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # Основная информация
    name: Mapped[str] = mapped_column(String(255))
    city: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    profession: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    interests: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    about: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    linkedin_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)

    # Каналы связи и контакты
    # contact_channels — JSON строка с флагами, типа:
    # {"whatsapp": true, "telegram": false, "email": true, ...}
    contact_channels: Mapped[str] = mapped_column(Text)

    whatsapp_contact: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    telegram_contact: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    video_platform: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    prefer_in_person: Mapped[bool] = mapped_column(Boolean, default=False)

    # Статистика
    matches_count: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    # Связи с мэтчами
    matches_as_user1: Mapped[List["Match"]] = relationship(
        back_populates="user1",
        foreign_keys="Match.user1_id",
        cascade="all, delete-orphan",
    )
    matches_as_user2: Mapped[List["Match"]] = relationship(
        back_populates="user2",
        foreign_keys="Match.user2_id",
        cascade="all, delete-orphan",
    )


class Match(Base):
    __tablename__ = "matches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    user1_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    user2_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )

    match_score: Mapped[int] = mapped_column(Integer, default=0)

    # Общий статус мэтча
    # pending  — кто-то ещё не ответил
    # accepted — оба подтвердили
    # rejected — кто-то отказался
    status: Mapped[str] = mapped_column(
        String(32),
        default="pending",
    )

    # Ответы каждой стороны (None — ещё не отвечал)
    user1_accepted: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    user2_accepted: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    user1: Mapped["User"] = relationship(
        back_populates="matches_as_user1",
        foreign_keys=[user1_id],
    )
    user2: Mapped["User"] = relationship(
        back_populates="matches_as_user2",
        foreign_keys=[user2_id],
    )
