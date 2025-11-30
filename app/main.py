from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.core.db import init_db
from app.routers import public, cabinet, admin

app = FastAPI(title="Random Coffee Web")

# статика (если вдруг понадобится)
app.mount("/static", StaticFiles(directory="app/static"), name="static")

app.include_router(public.router)
app.include_router(cabinet.router, prefix="/cabinet")
app.include_router(admin.router, prefix="/admin")


@app.on_event("startup")
def on_startup() -> None:
    init_db()
