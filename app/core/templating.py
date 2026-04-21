from __future__ import annotations

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.core.i18n import build_language_options, get_language_from_request, translate


def _build_template_context(request: Request) -> dict:
    current_lang = get_language_from_request(request)

    def _t(key: str, **kwargs) -> str:
        return translate(current_lang, key, **kwargs)

    return {
        "current_lang": current_lang,
        "language_options": build_language_options(request),
        "t": _t,
    }


templates = Jinja2Templates(
    directory="app/templates",
    context_processors=[_build_template_context],
)


def render_fragment(request: Request, template_name: str, **context) -> str:
    final_context = {
        "request": request,
        **_build_template_context(request),
        **context,
    }
    return templates.env.get_template(template_name).render(final_context)
