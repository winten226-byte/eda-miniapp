from __future__ import annotations

"""Статичні константи Mini App (без змінних оточення)."""
from price_finder import STORES


HOST = "0.0.0.0"


PORT = 8000


INITIAL_RESULT_CARDS = 36


PAGE_SIZE = 24


DEFAULT_RESULT_LIMIT = 300


POPULAR_QUERIES = [
    "молоко",
    "яйця",
    "банани",
    "огірки",
    "курка",
    "сир",
    "картопля",
    "помідори",
]


WARMUP_QUERIES = (
    "молоко",
    "сир",
    "ковбаса",
    "хліб",
    "м'ясо",
    "яйця",
    "масло",
    "картопля",
)


STORE_LABELS = {key: value[0] for key, value in STORES.items()}


SALE_LABELS = {
    "weighted": "на вагу",
    "piece": "штучно",
    "packed": "упаковка",
}


SALE_CLASS = {
    "weighted": "tag-weight",
    "piece": "tag-piece",
    "packed": "tag-packed",
}


FEEDBACK_CATEGORIES = {
    "idea": "💡 Ідея",
    "bug": "🐛 Несправність",
    "other": "✍️ Інше",
}


FEEDBACK_WINDOW = 600


FEEDBACK_MAX = 10


USER_SEARCH_QUIET_SECONDS = 15.0
