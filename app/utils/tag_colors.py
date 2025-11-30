import hashlib

PASTEL_COLORS = [
    "#FCE7F3",  # pink
    "#EDE9FE",  # purple
    "#D1FAE5",  # mint
    "#FEF9C3",  # yellow
    "#DBEAFE",  # blue
    "#FFE4E6",  # peach
    "#ECFDF5",  # green
    "#FFF7ED",  # orange
]


def get_pastel_color(text: str) -> str:
    """
    Стабильный пастельный цвет для тега:
    Один и тот же текст → всегда один цвет.
    """
    if not text:
        return PASTEL_COLORS[0]
    clean = text.strip().lower().encode("utf-8")
    h = hashlib.md5(clean).hexdigest()
    idx = int(h, 16) % len(PASTEL_COLORS)
    return PASTEL_COLORS[idx]
