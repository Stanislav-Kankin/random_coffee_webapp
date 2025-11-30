from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import String, Integer, Boolean, DateTime, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # Базовая инфа
    name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    city: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    profession: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    interests: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    about: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    linkedin_url: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Способы связи
    # contact_channels — JSON-строка: {"whatsapp": true, "email": false, ...}
    contact_channels: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    whatsapp_contact: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    telegram_contact: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    video_platform: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    prefer_in_person: Mapped[bool] = mapped_column(Boolean, default=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow
    )
