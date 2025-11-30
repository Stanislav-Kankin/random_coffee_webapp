from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

templates = Jinja2Templates(directory="app/templates")
router = APIRouter()


@router.get("/")
def index(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "page_title": "Random Coffee — встречи по интересам",
        },
    )


@router.get("/register")
def register_redirect():
    """
    Удобный короткий адрес /register, который ведёт на форму регистрации.
    """
    return RedirectResponse(url="/cabinet/register", status_code=307)
