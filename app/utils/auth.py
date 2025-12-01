import bcrypt


def hash_password(password: str) -> str:
    """
    Хешируем пароль для хранения в БД (bcrypt).
    """
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(password: str, hash_str: str) -> bool:
    """
    Проверяем пароль: сравниваем введённый пароль с хешем из БД.
    """
    if not hash_str:
        return False

    try:
        return bcrypt.checkpw(password.encode("utf-8"), hash_str.encode("utf-8"))
    except Exception:
        return False
