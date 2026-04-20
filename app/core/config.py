import os
from pathlib import Path
from dataclasses import dataclass, field

# чтобы .env реально подхватывался
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    # если python-dotenv не установлен — просто игнорируем
    # (но тогда переменные нужно задавать через системные ENV)
    pass


def _parse_admin_credentials(raw: str) -> dict[str, str]:
    """
    Парсим строку с учётками админов из .env.

    Формат:
      ADMIN_CREDENTIALS="stas:pass1,oleg:pass2,admin:qwerty"
    -> {"stas": "pass1", "oleg": "pass2", "admin": "qwerty"}
    """
    admins: dict[str, str] = {}
    if not raw:
        return admins

    for pair in raw.split(","):
        pair = pair.strip()
        if not pair:
            continue
        if ":" not in pair:
            continue
        login, password = pair.split(":", 1)
        login = login.strip()
        password = password.strip()
        if login and password:
            admins[login] = password
    return admins


def _get_env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _static_root() -> Path:
    return _project_root() / "app" / "static"


def _normalize_database_url(raw: str) -> str:
    value = (raw or "").strip()
    if not value:
        return value

    if value.startswith("postgresql://"):
        return value.replace("postgresql://", "postgresql+psycopg://", 1)

    if value.startswith("postgres://"):
        return value.replace("postgres://", "postgresql+psycopg://", 1)

    if value.startswith("sqlite:///./") or value.startswith("sqlite:///../"):
        rel_path = value[len("sqlite:///"):]
        abs_path = (_project_root() / Path(rel_path)).resolve()
        return f"sqlite:///{abs_path.as_posix()}"

    return value


@dataclass
class Settings:
    PROJECT_ROOT: Path = field(default_factory=_project_root)
    STATIC_ROOT: Path = field(default_factory=_static_root)
    AVATAR_UPLOAD_DIR: Path = field(default_factory=lambda: _static_root() / "uploads" / "avatars")
    AVATAR_UPLOAD_WEB_PREFIX: str = field(default="/static/uploads/avatars")
    MAX_AVATAR_SIZE_BYTES: int = field(
        default_factory=lambda: int(os.getenv("MAX_AVATAR_SIZE_BYTES", str(5 * 1024 * 1024)))
    )
    # Режим работы: dev / prod
    ENV: str = field(default_factory=lambda: os.getenv("ENV", "dev"))

    # База данных
    DATABASE_URL: str = field(
        default_factory=lambda: _normalize_database_url(
            os.getenv(
                "DATABASE_URL",
                "postgresql+psycopg://user:password@localhost:5432/randomcoffee" if os.getenv("ENV") == "prod" else "sqlite:///./data/coffee_web.sqlite3"
            )
        )
    )

    # Секрет — пригодится позже (сессии, токены)
    SECRET_KEY: str = field(
        default_factory=lambda: os.getenv("SECRET_KEY", "super-secret-dev-key")
    )

    SESSION_COOKIE_NAME: str = field(
        default_factory=lambda: os.getenv("SESSION_COOKIE_NAME", "rc_session")
    )
    SESSION_MAX_AGE: int = field(
        default_factory=lambda: int(os.getenv("SESSION_MAX_AGE", str(60 * 60 * 24 * 30)))
    )
    SESSION_HTTPS_ONLY: bool = field(
        default_factory=lambda: _get_env_bool(
            "SESSION_HTTPS_ONLY",
            os.getenv("ENV", "dev") == "prod",
        )
    )

    # Сырые креды админов из .env (строка)
    ADMIN_CREDENTIALS_RAW: str = field(
        default_factory=lambda: os.getenv("ADMIN_CREDENTIALS", "")
    )

    @property
    def admin_credentials(self) -> dict[str, str]:
        return _parse_admin_credentials(self.ADMIN_CREDENTIALS_RAW)


settings = Settings()

# Удобная константа для импорта в admin.py
ADMIN_CREDENTIALS: dict[str, str] = settings.admin_credentials
