from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.models import Base


def _prepare_database_url(database_url: str) -> str:
    if database_url.startswith("sqlite:///"):
        db_path = Path(database_url[len("sqlite:///"):])
        if db_path.name:
            db_path.parent.mkdir(parents=True, exist_ok=True)
    return database_url


engine = create_engine(
    _prepare_database_url(settings.DATABASE_URL),
    echo=False,
    future=True,
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    future=True,
)


def _ensure_schema_updates() -> None:
    inspector = inspect(engine)
    if "users" not in inspector.get_table_names():
        return

    user_columns = {column["name"] for column in inspector.get_columns("users")}

    with engine.begin() as connection:
        if "username" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN username VARCHAR(64)"))
        if "avatar_path" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN avatar_path VARCHAR(512)"))
        if "goals" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN goals TEXT"))
        if "linkedin_sub" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN linkedin_sub VARCHAR(255)"))
        if "linkedin_avatar_url" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN linkedin_avatar_url VARCHAR(1024)"))
        if "auth_provider" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN auth_provider VARCHAR(32)"))
        if "is_active" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN is_active BOOLEAN DEFAULT TRUE"))
        if "moderation_status" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN moderation_status VARCHAR(32) DEFAULT 'draft'"))
        if "moderation_submitted_at" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN moderation_submitted_at TIMESTAMP NULL"))
        if "moderation_reviewed_at" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN moderation_reviewed_at TIMESTAMP NULL"))
        if "moderation_note" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN moderation_note TEXT"))
        if "email_verified_at" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN email_verified_at TIMESTAMP NULL"))
            connection.execute(
                text(
                    "UPDATE users "
                    "SET email_verified_at = CURRENT_TIMESTAMP "
                    "WHERE email IS NOT NULL AND TRIM(email) != ''"
                )
            )
        if "confirmation_email_sent_at" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN confirmation_email_sent_at TIMESTAMP NULL"))
        if "notify_unread_messages_email" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN notify_unread_messages_email BOOLEAN NOT NULL DEFAULT TRUE"))
        if "notify_match_events_email" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN notify_match_events_email BOOLEAN NOT NULL DEFAULT TRUE"))
        if "notify_system_email" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN notify_system_email BOOLEAN NOT NULL DEFAULT TRUE"))
        connection.execute(
            text(
                "UPDATE users "
                "SET moderation_status = 'approved' "
                "WHERE is_active = TRUE AND (moderation_status IS NULL OR moderation_status = 'draft')"
            )
        )
        connection.execute(
            text(
                "UPDATE users "
                "SET notify_unread_messages_email = TRUE "
                "WHERE notify_unread_messages_email IS NULL"
            )
        )
        connection.execute(
            text(
                "UPDATE users "
                "SET notify_match_events_email = TRUE "
                "WHERE notify_match_events_email IS NULL"
            )
        )
        connection.execute(
            text(
                "UPDATE users "
                "SET notify_system_email = TRUE "
                "WHERE notify_system_email IS NULL"
            )
        )

        message_columns = {column["name"] for column in inspector.get_columns("match_messages")} if "match_messages" in inspector.get_table_names() else set()
        match_columns = {column["name"] for column in inspector.get_columns("matches")} if "matches" in inspector.get_table_names() else set()
        participant_state_columns = (
            {column["name"] for column in inspector.get_columns("match_participant_states")}
            if "match_participant_states" in inspector.get_table_names()
            else set()
        )
        if "match_messages" in inspector.get_table_names():
            if "read_at" not in message_columns:
                connection.execute(text("ALTER TABLE match_messages ADD COLUMN read_at TIMESTAMP NULL"))
            if "email_notified_at" not in message_columns:
                connection.execute(text("ALTER TABLE match_messages ADD COLUMN email_notified_at TIMESTAMP NULL"))
            if "attachment_name" not in message_columns:
                connection.execute(text("ALTER TABLE match_messages ADD COLUMN attachment_name VARCHAR(255)"))
            if "attachment_path" not in message_columns:
                connection.execute(text("ALTER TABLE match_messages ADD COLUMN attachment_path VARCHAR(512)"))
            if "attachment_content_type" not in message_columns:
                connection.execute(text("ALTER TABLE match_messages ADD COLUMN attachment_content_type VARCHAR(255)"))
            if "attachment_size" not in message_columns:
                connection.execute(text("ALTER TABLE match_messages ADD COLUMN attachment_size INTEGER"))
        if "matches" in inspector.get_table_names():
            if "completed_at" not in match_columns:
                connection.execute(text("ALTER TABLE matches ADD COLUMN completed_at TIMESTAMP NULL"))
            if "source" not in match_columns:
                connection.execute(text("ALTER TABLE matches ADD COLUMN source VARCHAR(32) DEFAULT 'admin'"))
            if "jitsi_room_url" not in match_columns:
                connection.execute(text("ALTER TABLE matches ADD COLUMN jitsi_room_url VARCHAR(512)"))
        if "match_participant_states" in inspector.get_table_names():
            if "video_ready" not in participant_state_columns:
                connection.execute(text("ALTER TABLE match_participant_states ADD COLUMN video_ready BOOLEAN NOT NULL DEFAULT FALSE"))

        settings_columns = {column["name"] for column in inspector.get_columns("matching_settings")} if "matching_settings" in inspector.get_table_names() else set()
        if "matching_settings" in inspector.get_table_names():
            if "threshold_enabled" not in settings_columns:
                connection.execute(text("ALTER TABLE matching_settings ADD COLUMN threshold_enabled BOOLEAN DEFAULT FALSE"))
            if "threshold_last_run_at" not in settings_columns:
                connection.execute(text("ALTER TABLE matching_settings ADD COLUMN threshold_last_run_at TIMESTAMP NULL"))
            if "threshold_last_result" not in settings_columns:
                connection.execute(text("ALTER TABLE matching_settings ADD COLUMN threshold_last_result TEXT"))
            if "admin_notification_emails" not in settings_columns:
                connection.execute(
                    text(
                        "ALTER TABLE matching_settings "
                        "ADD COLUMN admin_notification_emails TEXT DEFAULT 'stanislav.kankin@gmail.com'"
                    )
                )
            connection.execute(
                text(
                    "UPDATE matching_settings "
                    "SET admin_notification_emails = 'stanislav.kankin@gmail.com' "
                    "WHERE admin_notification_emails IS NULL OR TRIM(admin_notification_emails) = ''"
                )
            )


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    _ensure_schema_updates()


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
