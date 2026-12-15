from __future__ import annotations

"""Реестр адаптерів магазинів і аліаси."""
from typing import Callable

from .core import Product
from .atb import search_atb
from .novus import search_novus
from .silpo import search_silpo
from .thrash import search_thrash
from .varus import search_varus
from .velmart import search_velmart


StoreFunc = Callable[[str, int, dict | None], list[Product]]


STORES: dict[str, tuple[str, StoreFunc]] = {
    "silpo": ("╨б╤Ц╨╗╤М╨┐╨╛", search_silpo),
    "atb": ("╨Р╨в╨С", search_atb),
    "varus": ("╨Т╨░╤А╤Г╤Б", search_varus),
    "novus": ("╨Э╨╛╨▓╤Г╤Б", search_novus),
    "thrash": ("╨в╤А╨░╤И", search_thrash),
    "velmart": ("╨Т╨╡╨╗╨╝╨░╤А╤В", search_velmart),
}


ALIASES = {
    "╤Б╤Ц╨╗╤М╨┐╨╛": "silpo",
    "╤Б╨╕╨╗╤М╨┐╨╛": "silpo",
    "╨░╤В╨▒": "atb",
    "╨▓╨░╤А╤Г╤Б": "varus",
    "╨╜╨╛╨▓╤Г╤Б": "novus",
    "╤В╤А╨░╤И": "thrash",
    "╨▓╨╡╨╗╨╝╨░╤А╤В": "velmart",
    "╨▓╨╡╨╗-╨╝╨░╤А╤В": "velmart",
}


def resolve_stores(value: str) -> list[str]:
    if not value or value.strip().lower() in {"all", "╤Г╤Б╤Ц", "╨▓╤Б╤Ц"}:
        return list(STORES)

    result: list[str] = []
    for raw in value.split(","):
        key = raw.strip().lower()
        key = ALIASES.get(key, key)
        if key in STORES and key not in result:
            result.append(key)
        elif key:
            raise SystemExit(f"╨Э╨╡╨▓╤Ц╨┤╨╛╨╝╨╕╨╣ ╨╝╨░╨│╨░╨╖╨╕╨╜: {raw!r}. ╨Ф╨╛╤Б╤В╤Г╨┐╨╜╤Ц: {', '.join(STORES)}")
    return result
