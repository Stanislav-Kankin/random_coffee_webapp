from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.routers.public import router as public_router
from app.routers.cabinet import router as cabinet_router
from app.routers.admin import router as admin_router
from app.core.db import init_db


app = FastAPI()


@app.on_event("startup")
def on_startup() -> None:
    """
    При старте приложения создаём таблицы в БД, если их ещё нет.
    Для dev-режима с SQLite этого достаточно.
    """
    init_db()


# Статика
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Templates
templates = Jinja2Templates(directory="app/templates")

# Подключаем роутеры
app.include_router(public_router)
app.include_router(cabinet_router, prefix="/cabinet")
app.include_router(admin_router, prefix="/admin")
