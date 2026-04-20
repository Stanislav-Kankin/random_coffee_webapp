import os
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


@dataclass
class Settings:
    # Режим работы: dev / prod
    ENV: str = field(default_factory=lambda: os.getenv("ENV", "dev"))

    # База данных
    DATABASE_URL: str = field(
        default_factory=lambda: os.getenv(
            "DATABASE_URL",
            "postgresql://user:password@localhost:5432/randomcoffee" if os.getenv("ENV") == "prod" else "sqlite:///./coffee_web.db"
        )
    )

    # Секрет — пригодится позже (сессии, токены)
    SECRET_KEY: str = field(
        default_factory=lambda: os.getenv("SECRET_KEY", "super-secret-dev-key")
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
