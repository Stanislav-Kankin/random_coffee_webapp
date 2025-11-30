import hashlib

# Тональные палитры для разноцветных аватаров
PALETTE = [
    "#F59E0B",  # amber
    "#10B981",  # emerald
    "#3B82F6",  # blue
    "#EC4899",  # pink
    "#8B5CF6",  # violet
    "#EF4444",  # red
    "#14B8A6",  # teal
    "#F97316",  # orange
]


def name_to_initials(name: str) -> str:
    """Преобразует 'John Doe' → 'JD'."""
    if not name:
        return "?"
    parts = name.strip().split()
    if len(parts) == 1:
        return parts[0][0].upper()
    return (parts[0][0] + parts[1][0]).upper()


def name_to_color(name: str) -> str:
    """Возвращает предсказуемый цвет по имени."""
    h = hashlib.md5(name.encode("utf-8")).hexdigest()
    idx = int(h, 16) % len(PALETTE)
    return PALETTE[idx]


def build_avatar(name: str) -> dict:
    """
    Возвращает структуру:
    {
        "initials": "JD",
        "color": "#F59E0B",
    }
    """
    name = name or "?"
    return {
        "initials": name_to_initials(name),
        "color": name_to_color(name),
    }
