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


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    _ensure_schema_updates()


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
