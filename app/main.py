from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.core.db import init_db
from app.routers import public, cabinet


app = FastAPI(title="Random Coffee Web")

# Шаблоны и статика
templates = Jinja2Templates(directory="app/templates")
app.mount("/static", StaticFiles(directory="app/static"), name="static")

app.include_router(public.router)
app.include_router(cabinet.router, prefix="/cabinet", tags=["cabinet"])


@app.on_event("startup")
def on_startup() -> None:
    init_db()
