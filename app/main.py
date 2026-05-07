import shutil

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.core.config import settings
from app.core.db import init_db
from app.routers.public import router as public_router
from app.routers.cabinet import router as cabinet_router
from app.routers.admin import router as admin_router
from app.utils.email_delivery import check_smtp_connection
from app.utils.matching_scheduler import start_matching_scheduler
from app.utils.notifications import start_notification_worker


app = FastAPI()
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.SECRET_KEY,
    session_cookie=settings.SESSION_COOKIE_NAME,
    max_age=settings.SESSION_MAX_AGE,
    same_site="lax",
    https_only=settings.SESSION_HTTPS_ONLY,
)


def _migrate_legacy_message_uploads() -> None:
    legacy_dir = settings.LEGACY_MESSAGE_UPLOAD_DIR
    private_dir = settings.MESSAGE_UPLOAD_DIR
    if not legacy_dir.exists():
        return

    private_dir.mkdir(parents=True, exist_ok=True)

    for source in legacy_dir.rglob("*"):
        if not source.is_file():
            continue

        target = private_dir / source.name
        if not target.exists():
            shutil.move(str(source), str(target))
        else:
            source.unlink(missing_ok=True)

    for leftover_dir in sorted((p for p in legacy_dir.rglob("*") if p.is_dir()), reverse=True):
        try:
            leftover_dir.rmdir()
        except OSError:
            pass


@app.on_event("startup")
def on_startup() -> None:
    """
    При старте приложения создаём таблицы в БД, если их ещё нет.
    Для dev-режима с SQLite этого достаточно.
    """
    init_db()
    check_smtp_connection()
    _migrate_legacy_message_uploads()
    start_notification_worker()
    start_matching_scheduler()


@app.get("/favicon.svg", include_in_schema=False)
def favicon_svg() -> FileResponse:
    return FileResponse(
        settings.STATIC_ROOT / "brand" / "mixin-mark.svg",
        media_type="image/svg+xml",
    )


@app.get("/favicon.ico", include_in_schema=False)
def favicon_ico() -> RedirectResponse:
    return RedirectResponse(url="/favicon.svg?v=3", status_code=307)


@app.get("/sw.js", include_in_schema=False)
def service_worker_reset() -> Response:
    return Response(
        content=(
            "self.addEventListener('install', event => self.skipWaiting());\n"
            "self.addEventListener('activate', event => {\n"
            "  event.waitUntil((async () => {\n"
            "    const keys = await caches.keys();\n"
            "    await Promise.all(keys.map(key => caches.delete(key)));\n"
            "    await self.registration.unregister();\n"
            "    const clientsList = await self.clients.matchAll({ type: 'window' });\n"
            "    for (const client of clientsList) client.navigate(client.url);\n"
            "  })());\n"
            "});\n"
        ),
        media_type="application/javascript",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


# Статика
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Подключаем роутеры
app.include_router(public_router)
app.include_router(cabinet_router, prefix="/profile")
app.include_router(cabinet_router, prefix="/cabinet")
app.include_router(admin_router, prefix="/admin")
