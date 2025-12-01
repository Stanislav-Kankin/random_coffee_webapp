import json
from typing import Optional, List, Dict

from fastapi import APIRouter, Request, Depends, Query, Form
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from sqlalchemy import or_

from app.core.db import get_db
from app.models import User, Match
from app.utils.auth import verify_password, hash_password

templates = Jinja2Templates(directory="app/templates")
router = APIRouter()


# -----------------------------
# Вспомогалки
# -----------------------------


def _get_user(db: Session, user_id: Optional[int]) -> Optional[User]:
    if not user_id:
        return None
    return db.get(User, user_id)


def _build_avatar(user: User) -> Dict[str, str]:
    """
    Простая генерация аватарки: инициалы + цвет по id.
    """
    name = (user.name or "").strip()
    if not name:
        initials = "🙂"
    else:
        parts = name.split()
        if len(parts) == 1:
            initials = parts[0][0].upper()
        else:
            initials = (parts[0][0] + parts[1][0]).upper()

    palette = [
        "#FDE68A",  # amber-200
        "#A5B4FC",  # indigo-300
        "#6EE7B7",  # emerald-300
        "#FCA5A5",  # red-300
        "#F9A8D4",  # pink-300
        "#7DD3FC",  # sky-300
    ]
    idx = (user.id or 0) % len(palette)
    return {
        "initials": initials,
        "color": palette[idx],
    }


def _build_interest_tags(user: User) -> List[Dict[str, str]]:
    """
    Разбираем строку интересов на теги и даём каждому мягкий цвет.
    """
    raw = (user.interests or "").strip()
    if not raw:
        return []

    # разделяем по запятым / точкам с запятой / переносам
    parts: List[str] = []
    for chunk in raw.replace(";", ",").split(","):
        t = chunk.strip()
        if t:
            parts.append(t)

    if not parts:
        return []

    palette = [
        "#FDE68A",  # amber-200
        "#BFDBFE",  # blue-200
        "#BBF7D0",  # green-200
        "#FBCFE8",  # pink-200
        "#E9D5FF",  # purple-200
        "#BAE6FD",  # sky-200
    ]

    tags: List[Dict[str, str]] = []
    for i, name in enumerate(parts):
        color = palette[i % len(palette)]
        tags.append({"name": name, "color": color})
    return tags


def _parse_channels(raw: str) -> set[str]:
    """
    Парсим поле User.contact_channels.

    Сейчас мы сохраняем туда JSON-строку с list[str], например:
      ["whatsapp", "telegram", "email"]

    Но на всякий случай поддержим и формат-словарь:
      {"whatsapp": true, "telegram": false, ...}
    """
    if not raw:
        return set()
    try:
        data = json.loads(raw)
    except Exception:
        return set()

    if isinstance(data, list):
        return {str(x) for x in data}
    if isinstance(data, dict):
        return {k for k, v in data.items() if v}
    return set()


def _build_messages_list(match: Match, user: User) -> List[Dict]:
    """Собираем сообщения мэтча в удобный вид."""
    msg_items: List[Dict] = []
    for msg in (match.messages or []):
        msg_items.append(
            {
                "id": msg.id,
                "author_id": msg.author_id,
                "is_self": (msg.author_id == user.id),
                "text": msg.text,
                "created_at": msg.created_at,
            }
        )
    return msg_items


def _build_match_items(db: Session, user: User) -> List[Dict]:
    """
    Формируем список мэтчей для кабинета.

    На выходе — список dict'ов, которые удобно использовать в Jinja:
      m.id
      m.status
      m.user_accepted
      m.other_accepted
      m.score
      m.created_at
      m.partner
      m.partner_avatar
      m.channels.whatsapp / telegram / email / video / in_person
      m.messages: [{text, is_self, created_at}, ...]
    """
    q = (
        db.query(Match)
        .filter(
            or_(Match.user1_id == user.id, Match.user2_id == user.id)
        )
        .order_by(Match.created_at.desc())
    )

    items: List[Dict] = []

    # каналы текущего пользователя
    user_channels = _parse_channels(user.contact_channels or "[]")

    for m in q.all():
        # Определяем, кто собеседник и какие поля согласия наши
        if m.user1_id == user.id:
            partner = m.user2
            user_accepted = m.user1_accepted
            other_accepted = m.user2_accepted
        else:
            partner = m.user1
            user_accepted = m.user2_accepted
            other_accepted = m.user1_accepted

        if not partner:
            # на всякий случай защитимся от битых данных
            continue

        partner_channels = _parse_channels(partner.contact_channels or "[]")
        common_channels = user_channels & partner_channels

        channels = {
            "whatsapp": "whatsapp" in common_channels,
            "telegram": "telegram" in common_channels,
            "email": "email" in common_channels,
            "video": "video" in common_channels,
            "in_person": "in_person" in common_channels,
        }

        msg_items = _build_messages_list(m, user)

        items.append(
            {
                "id": m.id,
                "status": m.status,
                "user_accepted": user_accepted,
                "other_accepted": other_accepted,
                "score": m.match_score,
                "created_at": m.created_at,
                "partner": partner,
                "partner_avatar": _build_avatar(partner),
                "channels": channels,
                "messages": msg_items,
            }
        )

    return items


# -----------------------------
# Роуты кабинета — просмотр
# -----------------------------


@router.get("/")
def cabinet_root(
    request: Request,
    user_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    # 1) если user_id не передан в query — пробуем взять его из куки
    if user_id is None:
        cookie_val = request.cookies.get("rc_user_id")
        if cookie_val:
            try:
                user_id = int(cookie_val)
            except ValueError:
                user_id = None

    # 2) получаем пользователя
    user = _get_user(db, user_id)

    # Если пользователя нет — просто отрисовываем "пустой" кабинет
    if not user:
        return templates.TemplateResponse(
            "cabinet.html",
            {
                "request": request,
                "user": None,
                # чтобы шаблон не падал, даже если где-то есть проверки
                "avatar": None,
                "interests_tags": [],
                "matches": [],
            },
        )

    # Если пользователь есть — собираем данные для отображения
    avatar = _build_avatar(user)
    interests_tags = _build_interest_tags(user)
    matches = _build_match_items(db, user)

    return templates.TemplateResponse(
        "cabinet.html",
        {
            "request": request,
            "user": user,
            "avatar": avatar,
            "interests_tags": interests_tags,
            "matches": matches,
        },
    )


@router.post("/login")
def cabinet_login_post(
    request: Request,
    db: Session = Depends(get_db),
    email: str = Form(""),
    password: str = Form(""),
):
    email_clean = email.strip()

    user = db.query(User).filter(User.email == email_clean).first()

    if not user:
        return _login_error(request, "Пользователь не найден.")

    if not user.password_hash:
        return _login_error(request, "У этого профиля ещё не установлен пароль.")

    # проверяем пароль
    if not verify_password(password, user.password_hash):
        return _login_error(request, "Неверный пароль.")

    # вход успешен → ставим cookie
    redirect = RedirectResponse(
        url=f"/cabinet/?user_id={user.id}",
        status_code=303,
    )
    redirect.set_cookie(
        key="rc_user_id",
        value=str(user.id),
        max_age=60 * 60 * 24 * 365,
        httponly=False,
        samesite="lax",
    )
    return redirect


def _login_error(request: Request, message: str):
    return templates.TemplateResponse(
        "cabinet.html",
        {
            "request": request,
            "user": None,
            "avatar": None,
            "interests_tags": [],
            "matches": [],
            "login_error": message,
        },
        status_code=400,
    )


# -----------------------------
# Роуты кабинета — регистрация
# -----------------------------


@router.get("/register")
def cabinet_register_get(
    request: Request,
):
    # Просто рендер пустой формы
    return templates.TemplateResponse(
        "register.html",
        {
            "request": request,
            "errors": [],
            "form": {},
        },
    )


@router.post("/register")
def cabinet_register_post(
    request: Request,
    db: Session = Depends(get_db),

    # если есть — значит редактируем существующую анкету
    user_id: Optional[int] = Form(default=None),

    # поля анкеты
    name: str = Form(""),
    city: str = Form(""),
    profession: str = Form(""),
    interests: str = Form(""),
    about: str = Form(""),
    linkedin_url: str = Form(""),

    # способы связи
    communications: List[str] = Form(default=[]),
    whatsapp_contact: str = Form(""),
    telegram_contact: str = Form(""),
    email_contact: str = Form(""),
    video_platform: str = Form(""),

    # логин-email и пароль (email_contact используем как логин)
    password: str = Form(""),

    # согласие с политикой
    consent_privacy: Optional[str] = Form(default=None),
):
    errors: List[str] = []

    # ---------- ВАЛИДАЦИЯ ----------

    # имя
    if not name.strip():
        errors.append("Пожалуйста, укажите имя.")

    # email (он же login + контакт)
    email_clean = email_contact.strip()
    if not email_clean:
        errors.append("Укажите email — он нужен для входа в кабинет.")

    # уникальность email при создании
    if not user_id and email_clean:
        exists = db.query(User).filter(User.email == email_clean).first()
        if exists:
            errors.append("Пользователь с таким email уже существует.")

    # хотя бы один способ связи
    if not communications:
        errors.append("Выберите хотя бы один удобный способ общения.")

    if "whatsapp" in communications and not whatsapp_contact.strip():
        errors.append("Для WhatsApp укажите контакт (номер или ссылку).")

    if "telegram" in communications and not telegram_contact.strip():
        errors.append("Для Telegram укажите @username или ссылку.")

    if "email" in communications and not email_clean:
        errors.append("Для Email укажите адрес.")

    if "video" in communications and not video_platform.strip():
        errors.append("Укажите сервис для видеосвязи (Zoom / Meet / Teams / другое).")

    # пароль обязателен только при создании нового пользователя
    if not user_id and not password.strip():
        errors.append("Придумайте пароль для входа в кабинет.")

    if not consent_privacy:
        errors.append("Нужно согласиться с правилами конфиденциальности.")

    # данные формы, чтобы вернуть в шаблон при ошибке
    form_data = {
        "name": name,
        "city": city,
        "profession": profession,
        "interests": interests,
        "about": about,
        "linkedin_url": linkedin_url,
        "communications": communications,
        "whatsapp_contact": whatsapp_contact,
        "telegram_contact": telegram_contact,
        "email_contact": email_contact,
        "video_platform": video_platform,
    }

    if errors:
        return templates.TemplateResponse(
            "register.html",
            {
                "request": request,
                "errors": errors,
                "form": form_data,
                "editing": bool(user_id),
                "user_id": user_id,
            },
            status_code=400,
        )

    # ---------- СОЗДАНИЕ / ОБНОВЛЕНИЕ ПОЛЬЗОВАТЕЛЯ ----------

    if user_id:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            # на всякий случай — если id передали, а пользователя нет
            user = User()
            db.add(user)
    else:
        user = User()
        db.add(user)

    user.name = name.strip()
    user.city = city.strip() or None
    user.profession = profession.strip() or None
    user.interests = interests.strip() or None
    user.about = about.strip() or None
    user.linkedin_url = linkedin_url.strip() or None

    user.whatsapp_contact = whatsapp_contact.strip() or None
    user.telegram_contact = telegram_contact.strip() or None
    user.email = email_clean or None
    user.video_platform = video_platform.strip() or None
    user.contact_channels = json.dumps(communications, ensure_ascii=False)

    # если передали пароль (при создании или при редактировании) — обновляем hash
    if password.strip():
        user.password_hash = hash_password(password.strip())

    db.commit()
    db.refresh(user)

    # ---------- РЕДИРЕКТ В КАБИНЕТ + КУКА ----------

    redirect = RedirectResponse(
        url=f"/cabinet/?user_id={user.id}",
        status_code=303,
    )
    redirect.set_cookie(
        key="rc_user_id",
        value=str(user.id),
        max_age=60 * 60 * 24 * 365,  # 1 год
        httponly=False,
        samesite="lax",
    )
    return redirect


@router.get("/profile/edit")
def cabinet_profile_edit(
    request: Request,
    db: Session = Depends(get_db),
    user_id: int | None = Query(default=None),
):
    """
    Страница редактирования анкеты.
    Берём user_id из query или из куки rc_user_id.
    """
    # сначала пытаемся достать user_id из query
    if user_id is None:
        cookie_val = request.cookies.get("rc_user_id")
        if cookie_val:
            try:
                user_id = int(cookie_val)
            except ValueError:
                user_id = None

    if user_id is None:
        # если мы вообще не знаем пользователя — отправляем на регистрацию
        return RedirectResponse(url="/cabinet/register", status_code=303)

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        return RedirectResponse(url="/cabinet/register", status_code=303)

    # восстанавливаем каналы связи
    try:
        communications = json.loads(user.contact_channels or "[]")
    except Exception:
        communications = []

    form_data = {
        "name": user.name or "",
        "city": user.city or "",
        "profession": user.profession or "",
        "interests": user.interests or "",
        "about": user.about or "",
        "linkedin_url": user.linkedin_url or "",
        "communications": communications,
        "whatsapp_contact": user.whatsapp_contact or "",
        "telegram_contact": user.telegram_contact or "",
        "email_contact": user.email or "",
        "video_platform": user.video_platform or "",
    }

    return templates.TemplateResponse(
        "register.html",
        {
            "request": request,
            "errors": [],
            "form": form_data,
            "editing": True,
            "user_id": user.id,
        },
    )


# -----------------------------
# Роуты кабинета — принять / отклонить мэтч
# -----------------------------


@router.post("/match/{match_id}/accept")
def cabinet_match_accept(
    request: Request,
    match_id: int,
    user_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """
    Пользователь принимает предложение встретиться.
    Если оба приняли — статус мэтча становится accepted,
    и обоим увеличивается счётчик успешных мэтчей.
    """
    user = _get_user(db, user_id)
    if not user:
        return RedirectResponse(url="/cabinet", status_code=303)

    match = db.get(Match, match_id)
    if not match:
        return RedirectResponse(url=f"/cabinet/?user_id={user.id}", status_code=303)

    # пользователь не является участником мэтча — выходим
    if match.user1_id != user.id and match.user2_id != user.id:
        return RedirectResponse(url=f"/cabinet/?user_id={user.id}", status_code=303)

    # если мэтч уже отклонён — не даём ничего менять
    if match.status == "rejected":
        return RedirectResponse(url=f"/cabinet/?user_id={user.id}", status_code=303)

    # отмечаем согласие текущего пользователя
    if match.user1_id == user.id:
        match.user1_accepted = True
        partner = match.user2
    else:
        match.user2_accepted = True
        partner = match.user1

    # если оба согласились
    if match.user1_accepted and match.user2_accepted:
        match.status = "accepted"

        # увеличиваем счётчики успешных мэтчей
        if user.matches_count is None:
            user.matches_count = 0
        user.matches_count += 1

        if partner:
            if partner.matches_count is None:
                partner.matches_count = 0
            partner.matches_count += 1
    else:
        # иначе мэтч остаётся в ожидании
        match.status = "pending"

    db.commit()

    return RedirectResponse(
        url=f"/cabinet/?user_id={user.id}",
        status_code=303,
    )


@router.post("/match/{match_id}/reject")
def cabinet_match_reject(
    request: Request,
    match_id: int,
    user_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """
    Пользователь отклоняет предложение. Статус мэтча становится rejected.
    """
    user = _get_user(db, user_id)
    if not user:
        return RedirectResponse(url="/cabinet", status_code=303)

    match = db.get(Match, match_id)
    if not match:
        return RedirectResponse(url=f"/cabinet/?user_id={user.id}", status_code=303)

    # пользователь не является участником мэтча — выходим
    if match.user1_id != user.id and match.user2_id != user.id:
        return RedirectResponse(url=f"/cabinet/?user_id={user.id}", status_code=303)

    # если уже accepted — на всякий случай не даём "откатить" через UI
    if match.status == "accepted":
        return RedirectResponse(url=f"/cabinet/?user_id={user.id}", status_code=303)

    # ставим статус rejected и помечаем, что текущий не согласен
    match.status = "rejected"
    if match.user1_id == user.id:
        match.user1_accepted = False
    else:
        match.user2_accepted = False

    db.commit()

    return RedirectResponse(
        url=f"/cabinet/?user_id={user.id}",
        status_code=303,
    )


@router.get("/logout")
def cabinet_logout():
    """
    Выход из кабинета: очищаем куку и возвращаемся на /cabinet.
    """
    response = RedirectResponse(url="/cabinet", status_code=303)
    response.delete_cookie("rc_user_id")
    return response


# -----------------------------
# Роуты кабинета — сообщения в мэтче (микро-чат)
# -----------------------------


@router.post("/match/{match_id}/message")
def cabinet_match_message(
    request: Request,
    match_id: int,
    user_id: int = Query(...),
    message_text: str = Form(""),
    db: Session = Depends(get_db),
):
    """
    Простейший чат внутри мэтча:
    - пользователь пишет сообщение;
    - оно сохраняется в match_messages;
    - после чего делаем redirect обратно в кабинет.
    """
    user = _get_user(db, user_id)
    if not user:
        return RedirectResponse(url="/cabinet", status_code=303)

    match = db.get(Match, match_id)
    if not match:
        return RedirectResponse(url=f"/cabinet/?user_id={user.id}", status_code=303)

    # пользователь не участвует в мэтче
    if match.user1_id != user.id and match.user2_id != user.id:
        return RedirectResponse(url=f"/cabinet/?user_id={user.id}", status_code=303)

    # чат только для принятых мэтчей
    if match.status != "accepted":
        return RedirectResponse(url=f"/cabinet/?user_id={user.id}", status_code=303)

    text = (message_text or "").strip()
    if not text:
        return RedirectResponse(url=f"/cabinet/?user_id={user.id}", status_code=303)

    from app.models import MatchMessage  # локальный импорт, чтобы избежать циклов

    msg = MatchMessage(
        match_id=match.id,
        author_id=user.id,
        text=text,
    )
    db.add(msg)
    db.commit()

    return RedirectResponse(
        url=f"/cabinet/?user_id={user.id}",
        status_code=303,
    )


@router.get("/match/{match_id}/messages")
def cabinet_match_messages_json(
    match_id: int,
    user_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """
    JSON-эндпоинт для фронта:
    отдаём все сообщения мэтча для данного пользователя.
    Используется для периодического обновления чата.
    """
    user = _get_user(db, user_id)
    if not user:
        return JSONResponse(status_code=404, content={"error": "user not found"})

    match = db.get(Match, match_id)
    if not match or (match.user1_id != user.id and match.user2_id != user.id):
        return JSONResponse(status_code=404, content={"error": "match not found"})

    msgs: List[Dict] = []
    for msg in (match.messages or []):
        msgs.append(
            {
                "id": msg.id,
                "author_id": msg.author_id,
                "is_self": msg.author_id == user.id,
                "text": msg.text,
                "created_at": msg.created_at.isoformat() if msg.created_at else None,
            }
        )

    return {"messages": msgs}
