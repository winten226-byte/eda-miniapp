# -*- coding: utf-8 -*-
"""Нормалізація пошукових запитів для спільного кешу.

Модуль приводить українські та російські запити до єдиного вигляду, щоб
«колбаса», «ковбаса» і «rjd,fcf» (лат. розкладка) влучали в один запис кешу.
Нормалізація навмисно консервативна: реальні латинські назви брендів не
перетворюються, а виправлення розкладки вмикається лише тоді, коли результат
схожий на відоме продуктове слово.
"""
from __future__ import annotations

import re

__all__ = [
    "normalize_query",
    "search_variants",
    "kyiv_day",
]

# Літери, які зберігаємо без змін (окрім нижнього регістру та `ё`→`е`).
# `ъ ы э` лишаємо, бо запит може бути російським, а не помилковим.
_APOSTROPHES = ("\u2019", "\u2018", "\u02bc", "\u00b4", "`")
_EDGE_PUNCT = " \t\r\n.,!?;:()[]{}\"«»…—–-'\u2019\u2018\u02bc"
_REPEAT_RE = re.compile(r"([^\W\d_])\1{2,}", re.UNICODE)
_CYRILLIC_RE = re.compile(r"[а-яёіїєґ]", re.IGNORECASE)

# Російські слова та основи -> українські відповідники. Пари навмисно
# обмежені продуктами, які справді трапляються в запитах.
_WORD_SYNONYMS = {
    "яйца": "яйця",
    "яйцо": "яйце",
    "яиц": "яєць",
    "курица": "курка",
    "курицу": "курку",
    "курицы": "курки",
    "картошка": "картопля",
    "картошку": "картоплю",
    "картошки": "картоплі",
    "картофель": "картопля",
    "свекла": "буряк",
    "свеклу": "буряк",
    "свеклы": "буряка",
    "морковь": "морква",
    "огурец": "огірок",
    "огурца": "огірка",
    "огурцы": "огірки",
    "огурцов": "огірків",
    "помидор": "помідор",
    "помидоры": "помідори",
    "помидоров": "помідорів",
    "сахар": "цукор",
    "сахара": "цукру",
    "соль": "сіль",
    "соли": "солі",
    "хлеб": "хліб",
    "хлеба": "хліба",
    "мясо": "м'ясо",
    "мяса": "м'яса",
    "рыба": "риба",
    "рыбы": "риби",
    "рыбу": "рибу",
    "сыр": "сир",
    "сыра": "сиру",
    "сырок": "сирок",
    "колбаса": "ковбаса",
    "колбасу": "ковбасу",
    "колбасы": "ковбаси",
    "колбаски": "ковбаски",
    "сметана": "сметана",
    "кефир": "кефір",
    "творог": "сир",
    "говядина": "яловичина",
    "свинина": "свинина",
    "масло": "масло",
    "растительное": "олія",
}

# Основі відмінювання: замінюємо лише початок, закінчення лишаємо.
_STEM_SYNONYMS = tuple(
    sorted(
        {
            "колбас": "ковбас",
            "сыр": "сир",
            "хлеб": "хліб",
            "мяс": "м'яс",
            "рыб": "риб",
            "сахар": "цукор",
            "морков": "моркв",
            "помидор": "помідор",
            "куриц": "курк",
        }.items(),
        key=lambda item: len(item[0]),
        reverse=True,
    )
)

# Фрази, де прямий послівний переклад був би неточним.
_PHRASE_SYNONYMS = (
    ("растительное масло", "олія"),
    ("растительная масло", "олія"),
    ("оливковое масло", "оливкова олія"),
    ("сливочное масло", "масло вершкове"),
    ("куриная грудка", "куряче філе"),
    ("куриное филе", "куряче філе"),
)

# Словник продуктів для перевірки «чи це схоже на українське слово».
# Потрібен лише для виправлення латинської розкладки/транслітерації.
_FOOD_WORDS = (
    "молоко", "сир", "ковбаса", "ковбаски", "хліб", "мясо", "яйця", "масло",
    "олія", "картопля", "курка", "свинина", "яловичина", "риба", "цукор",
    "сіль", "борошно", "рис", "гречка", "макарони", "сметана", "кефір",
    "йогурт", "вершки", "морозиво", "шоколад", "цукерки", "печиво", "торт",
    "вафлі", "мед", "джем", "кава", "чай", "сік", "вода", "пиво", "вино",
    "горілка", "банани", "яблука", "груші", "апельсини", "мандарини",
    "лимони", "виноград", "кавун", "диня", "полуниця", "малина", "чорниця",
    "вишня", "персики", "абрикоси", "сливи", "помідори", "огірки", "перець",
    "капуста", "морква", "буряк", "цибуля", "часник", "редиска", "кабачки",
    "баклажани", "гарбуз", "квасоля", "горох", "кукурудза", "гриби",
    "печериці", "зелень", "петрушка", "кріп", "салат", "шпинат", "селера",
    "імбир", "горіхи", "мигдаль", "родзинки", "фініки", "чорнослив", "курага",
    "халва", "зефір", "мармелад", "пастила", "пряники", "круасан", "батон",
    "булочка", "лаваш", "піта", "пельмені", "вареники", "сосиски",
    "сардельки", "бекон", "шинка", "паштет", "ікра", "креветки", "кальмари",
    "мідії", "тунець", "лосось", "оселедець", "скумбрія", "хек", "фарш",
    "стейк", "ребра", "крила", "стегно", "гомілка", "грудка", "філе",
    "салямі", "прошутто", "котлети", "нагетси", "соус", "кетчуп", "майонез",
    "гірчиця", "спеції", "приправа", "ваніль", "кориця", "дріжджі", "сода",
    "крохмаль", "пластівці", "мюслі", "каші", "суп", "бульйон", "консерви",
)
_FOOD_SET = frozenset(_FOOD_WORDS)

# Реальні латинські бренди/слова, які не можна «виправляти».
_LATIN_KEEP = frozenset(
    {
        "coca", "cola", "pepsi", "fanta", "sprite", "mirinda", "schweppes",
        "red", "bull", "monster", "milka", "roshen", "korona", "snickers",
        "mars", "twix", "bounty", "kitkat", "nutella", "ferrero", "kinder",
        "nescafe", "jacobs", "lavazza", "tchibo", "lipton", "brooke", "bond",
        "ahmad", "lay", "lays", "pringles", "cheetos", "doritos", "chipsy",
        "orbit", "dirol", "skittles", "heineken", "bud", "corona", "stella",
        "guinness", "aperol", "malibu", "baileys", "absolut", "smirnoff",
        "activia", "danone", "president", "galbani", "philadelphia", "dorblu",
        "maasdam", "cheddar", "gouda", "mozzarella", "parmesan", "feta",
        "brie", "camembert", "barilla", "mutti", "heinz", "hellmann", "calve",
    }
)

# Українська QWERTY-розкладка: латинська клавіша -> кирилична літера.
_LAYOUT_UK = {
    "q": "й", "w": "ц", "e": "у", "r": "к", "t": "е", "y": "н", "u": "г",
    "i": "ш", "o": "щ", "p": "з", "[": "х", "]": "ї", "a": "ф", "s": "і",
    "d": "в", "f": "а", "g": "п", "h": "р", "j": "о", "k": "л", "l": "д",
    ";": "ж", "'": "є", "z": "я", "x": "ч", "c": "с", "v": "м", "b": "и",
    "n": "т", "m": "ь", ",": "б", ".": "ю",
}

# Зворотна транслітерація (латиниця -> кирилиця). Довші пари — першими.
_TRANSLIT_PAIRS = (
    ("shch", "щ"), ("sch", "щ"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"),
    ("ch", "ч"), ("sh", "ш"), ("yu", "ю"), ("ya", "я"), ("ye", "є"),
    ("yi", "ї"), ("yo", "йо"), ("je", "є"), ("ju", "ю"), ("ja", "я"),
    ("a", "а"), ("b", "б"), ("v", "в"), ("h", "г"), ("g", "г"), ("d", "д"),
    ("e", "е"), ("z", "з"), ("y", "и"), ("i", "і"), ("j", "й"), ("k", "к"),
    ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"), ("r", "р"),
    ("s", "с"), ("t", "т"), ("u", "у"), ("f", "ф"), ("c", "к"), ("q", "к"),
    ("w", "в"), ("x", "кс"), ("'", ""), ("’", ""), ("ʼ", ""),
)


def kyiv_day() -> str:
    """Поточна доба за Києвом у форматі ``YYYY-MM-DD``."""
    try:
        from zoneinfo import ZoneInfo
        from datetime import datetime

        return datetime.now(ZoneInfo("Europe/Kyiv")).date().isoformat()
    except Exception:  # pragma: no cover — Windows без tzdata
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).date().isoformat()


def _clean(text: str) -> str:
    text = str(text or "").lower()
    text = text.replace("ё", "е")
    for char in _APOSTROPHES:
        text = text.replace(char, "'")
    text = text.replace("\u00a0", " ")
    text = text.strip(_EDGE_PUNCT)
    text = re.sub(r"\s+", " ", text)
    # Прибираємо лише безпечні потрійні повтори літер: «колбасааа» -> «колбаса».
    text = _REPEAT_RE.sub(r"\1", text)
    return text.strip()


def _has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC_RE.search(text))


def _apply_synonyms(word: str) -> str:
    if not word:
        return word
    if word in _WORD_SYNONYMS:
        return _WORD_SYNONYMS[word]
    for stem, replacement in _STEM_SYNONYMS:
        if len(word) > len(stem) and word.startswith(stem):
            return replacement + word[len(stem) :]
    return word


def _apply_phrase_synonyms(text: str) -> str:
    for phrase, replacement in _PHRASE_SYNONYMS:
        text = text.replace(phrase, replacement)
    return text


def _token_key(word: str) -> str:
    return word.replace("'", "").replace("’", "").replace("ʼ", "")


def _looks_food_cyrillic(word: str) -> bool:
    word = _token_key(word)
    if word in _FOOD_SET:
        return True
    if len(word) < 3:
        return False
    prefix = word[:4] if len(word) >= 4 else word[:3]
    for known in _FOOD_WORDS:
        if len(known) >= len(prefix) and known.startswith(prefix):
            return True
        if len(word) >= 4 and len(known) >= 4 and word.startswith(known[:4]):
            return True
        # Короткі харчові слова ("сир", "мед", "сік", "чай", "рис") мають
        # перевірятися за 3-символьним префіксом, інакше "сирок" не матчиться.
        if len(known) == 3 and word.startswith(known):
            return True
        if len(word) == 3 and known.startswith(word):
            return True
    return False


def _layout_candidate(word: str) -> str:
    out: list[str] = []
    for char in word:
        mapped = _LAYOUT_UK.get(char)
        if mapped is None:
            return ""
        out.append(mapped)
    return "".join(out)


def _translit_candidates(word: str) -> list[str]:
    def convert(mapping: dict[str, str]) -> str:
        out: list[str] = []
        index = 0
        while index < len(word):
            pair = None
            for length in (4, 3, 2, 1):
                chunk = word[index : index + length]
                if chunk in mapping:
                    pair = (chunk, mapping[chunk])
                    break
            if pair is None:
                return ""
            out.append(pair[1])
            index += len(pair[0])
        return "".join(out)

    standard = dict(_TRANSLIT_PAIRS)
    variants = [convert(standard)]
    # «sir» → «сир», «sik» → «сік»: пробуємо обидва варіанти для i/y.
    alternative_pairs = [
        (key, "и" if key == "i" else value) for key, value in _TRANSLIT_PAIRS
    ]
    variants.append(convert(dict(alternative_pairs)))
    result: list[str] = []
    for variant in variants:
        if variant and variant not in result:
            result.append(variant)
    return result


def _convert_latin(word: str) -> str:
    if not word or word in _LATIN_KEEP:
        return ""
    layout = _layout_candidate(word)
    if layout:
        layout = _apply_synonyms(layout)
        if _looks_food_cyrillic(layout):
            return layout
    for candidate in _translit_candidates(word):
        converted = _apply_synonyms(candidate)
        if _looks_food_cyrillic(converted):
            return converted
    return ""


def _canonical_token(word: str) -> str:
    if not word:
        return word
    # Числа/одиниці на кшталт «2.5%» або «1л» лишаємо без змін.
    if any(char.isdigit() for char in word) or "%" in word:
        return word
    word = word.strip(".,!?;:()[]{}\"«»…—–-")
    if not word:
        return ""
    if _has_cyrillic(word):
        return _apply_synonyms(word)
    converted = _convert_latin(word)
    if converted:
        return converted
    return word


def normalize_query(text: str) -> str:
    """Канонічний вигляд запиту для ключа кешу та пошуку в мережах."""
    cleaned = _apply_phrase_synonyms(_clean(text))
    if not cleaned:
        return ""
    tokens = [_canonical_token(part) for part in cleaned.split(" ")]
    result = " ".join(part for part in tokens if part)
    result = _apply_phrase_synonyms(result)
    result = re.sub(r"\s+", " ", result).strip()
    return result


def search_variants(text: str) -> list[str]:
    """Варіанти запиту для повторної спроби, якщо основна нічого не дала.

    Перший варіант — канонічний (він же ключ кешу). Другий — очищений
    оригінал, якщо це кирилиця й він відрізняється лише синонімами.
    """
    canonical = normalize_query(text)
    variants: list[str] = [canonical] if canonical else []
    cleaned = _clean(text)
    if cleaned and cleaned != canonical and _has_cyrillic(cleaned):
        if cleaned not in variants:
            variants.append(cleaned)
    return variants
