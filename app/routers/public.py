from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from app.core.i18n import LANGUAGE_COOKIE_NAME, normalize_language, sanitize_next_url
from app.core.templating import templates

router = APIRouter()


@router.get("/")
def index(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "page_title": "Random Coffee",
        },
    )


@router.get("/register")
def register_redirect():
    return RedirectResponse(url="/cabinet/register", status_code=307)


@router.get("/language/{lang}")
def set_language(request: Request, lang: str, next: str = "/"):
    chosen_lang = normalize_language(lang)
    target_url = sanitize_next_url(next)

    response = RedirectResponse(url=target_url, status_code=303)
    response.set_cookie(
        key=LANGUAGE_COOKIE_NAME,
        value=chosen_lang,
        max_age=60 * 60 * 24 * 365,
        samesite="lax",
        httponly=False,
    )
    return response
