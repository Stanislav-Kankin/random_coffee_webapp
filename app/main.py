from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.routers.public import router as public_router
from app.routers.cabinet import router as cabinet_router
from app.routers.admin import router as admin_router


app = FastAPI()

# Статика
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Templates
templates = Jinja2Templates(directory="app/templates")

# Подключаем роутеры
app.include_router(public_router)
app.include_router(cabinet_router, prefix="/cabinet")
app.include_router(admin_router, prefix="/admin")
