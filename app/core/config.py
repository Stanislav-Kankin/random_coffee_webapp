import os
from dataclasses import dataclass, field


@dataclass
class Settings:
    # Режим работы: dev / prod
    ENV: str = field(default_factory=lambda: os.getenv("ENV", "dev"))

    # Отдельная база под веб-продукт
    # Для dev: SQLite файл; для прод: заменишь на Postgres URL
    DATABASE_URL: str = field(
        default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./coffee_web.db")
    )

    # Секрет для сессий / токенов (на будущее)
    SECRET_KEY: str = field(default_factory=lambda: os.getenv("SECRET_KEY", "super-secret-dev-key"))


settings = Settings()
