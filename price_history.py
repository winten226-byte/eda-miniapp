# -*- coding: utf-8 -*-
"""Історія цін і підказки «купувати зараз / зачекати».

Worker бота періодично зберігає знімки цін за популярними запитами.
Mini App показує на картці міні-графік, мінімум за період і порівняння зі
звичайною ціною. Окремий endpoint ``/api/history`` віддає історію в JSON.

Змінні оточення:
    HISTORY_ENABLED                 — ``0`` вимикає фоновий збір у боті
    HISTORY_INTERVAL_HOURS          — інтервал збору (типово 6)
    HISTORY_INITIAL_DELAY_SECONDS   — затримка першого запуску (типово 90)
    HISTORY_QUERIES                 — свої запити через кому
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

from price_finder import find_products, is_relevant
from storage import Database

# Популярні запити, за якими збираємо історію. Список навмисно короткий:
# кожен запит — це паралельний похід у 6 магазинів.
TRACKED_QUERIES: tuple[str, ...] = (
    "молоко",
    "хліб",
    "яйця",
    "курка",
    "цукор",
    "олія",
    "банани",
    "яблука",
    "картопля",
    "сир",
    "вода",
    "сік",
)

DEFAULT_INTERVAL_HOURS = 6.0
DEFAULT_INITIAL_DELAY = 90.0
DEFAULT_PER_QUERY = 25


def _normalize_name(name: Any) -> str:
    text = re.sub(r"[^\w\s]+", " ", str(name or "").lower(), flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def normalize_url(url: Any) -> str:
    """Прибрати query/fragment, щоб трекінгові параметри не дробили історію."""
    text = str(url or "").strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    scheme = (parsed.scheme or "https").lower()
    if scheme == "http":
        scheme = "https"
    if scheme not in ("http", "https"):
        scheme = "https"
    host = parsed.netloc.lower()
    path = parsed.path.rstrip("/")
    return urlunsplit((scheme, host, path, "", ""))


def product_key(store: Any, url: Any = "", name: Any = "") -> str:
    """Стабільний ключ товару для історії цін.

    Основа — нормалізоване посилання. Якщо посилання немає, використовується
    назва. Магазин входить у ключ, щоб однакові назви не змішувалися.
    """
    store_text = str(store or "").strip()
    normalized = normalize_url(url)
    if normalized:
        basis = f"{store_text}|url|{normalized}"
    else:
        basis = f"{store_text}|name|{_normalize_name(name)}"
        if basis.endswith("|"):
            return ""
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def product_row(product: Any) -> dict | None:
    """Перетворити ``Product`` або dict у рядок для таблиці знімків."""
    try:
        data = product.to_dict() if hasattr(product, "to_dict") else dict(product)
    except (TypeError, ValueError):
        return None
    price = _as_float(data.get("price"))
    if price is None:
        return None
    unit_price = _as_float(data.get("unit_price"))
    key = product_key(
        data.get("store"),
        data.get("url"),
        data.get("name"),
    )
    if not key:
        return None
    return {
        "product_key": key,
        "store": str(data.get("store") or ""),
        "name": str(data.get("name") or ""),
        "url": str(data.get("url") or ""),
        "price": round(price, 2),
        "old_price": _as_float(data.get("old_price")),
        "unit_price": round(unit_price, 2) if unit_price is not None else None,
        "unit_label": str(data.get("unit_label") or ""),
    }


def _window_label(span_days: float, days: int) -> str:
    if span_days >= max(1, days) - 1:
        return f"{max(1, days)} дн."
    return f"{max(2, int(round(span_days)))} дн."


def build_insight(
    stats: dict | None,
    *,
    current: float | None = None,
    days: int = 90,
) -> dict | None:
    """Порада для картки на основі агрегованої історії.

    ``current`` — ціна саме цього товару зараз (з урахуванням обраного
    магазину), а не останній знімок. Так підказка не бреше, якщо ціна
    відрізняється від відділення, яке збирало історію.
    """
    if not stats:
        return None
    if int(stats.get("count") or 0) < 2:
        return None
    if float(stats.get("span_days") or 0) < 2:
        return None
    if int(stats.get("distinct_values") or 0) < 2:
        return None

    minimum = _as_float(stats.get("min"))
    maximum = _as_float(stats.get("max"))
    median = _as_float(stats.get("median"))
    if minimum is None or maximum is None or median is None:
        return None
    value = _as_float(current)
    if value is None:
        value = _as_float(stats.get("current"))
    if value is None:
        return None

    if maximum > minimum:
        position = min(1.0, max(0.0, (value - minimum) / (maximum - minimum)))
        score = round((1.0 - position) * 100)
    else:
        score = 50
    is_min = value <= minimum + 0.005
    is_max = value >= maximum - 0.005
    vs_median = round((median - value) / median * 100, 1) if median > 0 else 0.0
    span_days = float(stats.get("span_days") or 0)
    window = _window_label(span_days, days)
    window_days = (
        max(1, days) if span_days >= max(1, days) - 1 else max(2, int(round(span_days)))
    )

    note_key = "near_min"
    note_value: float | None = None
    if is_min or score >= 78:
        verdict = "buy"
        label = "Купувати зараз"
        if is_min:
            note_key = "min"
            note = f"мінімум за {window}"
        elif vs_median >= 1:
            note_key = "below"
            note_value = round(vs_median)
            note = f"на {vs_median:.0f}% нижче звичної"
        else:
            note_key = "near_min"
            note = "близько до мінімуму"
    elif score >= 55:
        verdict = "good"
        label = "Гарна ціна"
        if vs_median >= 1:
            note_key = "below"
            note_value = round(vs_median)
            note = f"на {vs_median:.0f}% нижче звичної"
        else:
            note_key = "lower_mid"
            note = "нижче середини діапазону"
    elif is_max or score <= 25:
        verdict = "wait"
        label = "Можна зачекати"
        if is_max:
            note_key = "max"
            note = f"максимум за {window}"
        elif vs_median <= -1:
            note_key = "above"
            note_value = abs(round(vs_median))
            note = f"на {abs(vs_median):.0f}% вище звичної"
        else:
            note_key = "upper_mid"
            note = "вище середини діапазону"
    else:
        verdict = "neutral"
        label = "Звична ціна"
        note_key = "avg"
        note_value = round(median, 2)
        note = f"середня {median:.2f} грн"

    return {
        "verdict": verdict,
        "label": label,
        "note": note,
        "i18n": {
            "label": verdict,
            "note": note_key,
            "value": note_value,
            "window_days": window_days,
            "min": round(minimum, 2),
            "median": round(median, 2),
            "max": round(maximum, 2),
        },
        "score": score,
        "current": round(value, 2),
        "min": minimum,
        "max": maximum,
        "median": median,
        "avg": stats.get("avg"),
        "vs_median": vs_median,
        "is_min": is_min,
        "is_max": is_max,
        "count": int(stats.get("count") or 0),
        "span_days": float(stats.get("span_days") or 0),
        "days": days,
        "points": stats.get("points") or [],
        "title": (
            f"Історія ціни: мін. {minimum:.2f}, сер. {median:.2f}, "
            f"макс. {maximum:.2f} грн"
        ),
    }


class PriceHistory:
    """Ліниве підключення до БД + операції з історією цін."""

    def __init__(self, db: Database | None = None, retry_seconds: float = 30.0):
        self._db = db
        self._retry_seconds = retry_seconds
        self._failed_at = 0.0
        self._lock = threading.Lock()

    def _get_db(self) -> Database | None:
        if self._db is not None:
            return self._db
        now = time.time()
        if now - self._failed_at < self._retry_seconds:
            return None
        with self._lock:
            if self._db is not None:
                return self._db
            if time.time() - self._failed_at < self._retry_seconds:
                return None
            try:
                db = Database()
                self._db = db
                return db
            except Exception as exc:  # noqa: BLE001 — бот не має падати через БД
                self._failed_at = time.time()
                print(f"[history] Сховище недоступне: {exc}", flush=True)
                return None

    def record_rows(
        self,
        rows: list[dict],
        *,
        min_gap_hours: float = 20,
        captured_at: str | None = None,
    ) -> int:
        if not rows:
            return 0
        try:
            db = self._get_db()
            if db is None:
                return 0
            return db.add_price_snapshots(
                rows,
                min_gap_hours=min_gap_hours,
                captured_at=captured_at,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[history] Не вдалося зберегти знімки: {exc}", flush=True)
            return 0

    def record_products(
        self,
        products: list[Any],
        *,
        min_gap_hours: float = 20,
        captured_at: str | None = None,
    ) -> int:
        rows = [row for product in products if (row := product_row(product))]
        return self.record_rows(
            rows,
            min_gap_hours=min_gap_hours,
            captured_at=captured_at,
        )

    def price_stats(self, keys: list[str], days: int = 90) -> dict[str, dict]:
        try:
            db = self._get_db()
            if db is None:
                return {}
            return db.price_stats_many(keys, days)
        except Exception as exc:  # noqa: BLE001
            print(f"[history] Не вдалося прочитати історію: {exc}", flush=True)
            return {}

    def stats_for_products(self, products: list[dict], days: int = 90) -> list[dict]:
        """Додати ``history_key`` та ``insight`` до товарів для рендеру."""
        if not products:
            return products
        try:
            keys: list[str] = []
            currents: dict[str, float | None] = {}
            for product in products:
                key = product_key(
                    product.get("store"),
                    product.get("url"),
                    product.get("name"),
                )
                product["history_key"] = key
                keys.append(key)
                current = product.get("unit_price")
                if current is None:
                    current = product.get("price")
                currents[key] = _as_float(current)
            stats_map = self.price_stats(keys, days)
            for product in products:
                key = product.get("history_key") or ""
                stats = stats_map.get(key)
                if not stats:
                    continue
                insight = build_insight(
                    stats,
                    current=currents.get(key),
                    days=days,
                )
                if insight:
                    product["insight"] = insight
        except Exception as exc:  # noqa: BLE001 — картка має рендеритися і без історії
            print(f"[history] Не вдалося побудувати підказки: {exc}", flush=True)
        return products

    def overview(self) -> dict:
        try:
            db = self._get_db()
            if db is None:
                return {}
            return db.price_history_overview()
        except Exception as exc:  # noqa: BLE001
            print(f"[history] Не вдалося отримати огляд: {exc}", flush=True)
            return {}

    def snapshot_once(
        self,
        queries: list[str] | tuple[str, ...] | None = None,
        *,
        per_query: int = DEFAULT_PER_QUERY,
        store_keys: list[str] | None = None,
        finder: Callable[..., Any] | None = None,
        sleep_seconds: float = 0.4,
    ) -> dict:
        """Один прохід по популярних запитах і збереження знімків."""
        query_list = [str(q).strip() for q in (queries or TRACKED_QUERIES) if str(q).strip()]
        find = finder or find_products
        rows: dict[str, dict] = {}
        errors = 0
        for index, query in enumerate(query_list):
            try:
                products, _store_errors = find(
                    query,
                    store_keys,
                    per_query,
                    filter_mode="auto",
                )
                relevant = [p for p in products if is_relevant(p.name, query)]
                chosen = (relevant or products)[:per_query]
                for product in chosen:
                    row = product_row(product)
                    if row:
                        rows[row["product_key"]] = row
            except Exception as exc:  # noqa: BLE001 — один запит не зупиняє збір
                errors += 1
                print(f"[history] Запит «{query}» не вдався: {exc}", flush=True)
            if sleep_seconds > 0 and index + 1 < len(query_list):
                time.sleep(sleep_seconds)
        saved = self.record_rows(list(rows.values()))
        if rows:
            try:
                db = self._get_db()
                if db is not None:
                    db.prune_price_snapshots()
            except Exception as exc:  # noqa: BLE001
                print(f"[history] Не вдалося почистити старі знімки: {exc}", flush=True)
        return {
            "queries": len(query_list),
            "found": len(rows),
            "saved": saved,
            "errors": errors,
        }


def env_queries() -> list[str] | None:
    raw = (os.getenv("HISTORY_QUERIES") or "").strip()
    if not raw:
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    return items or None


def env_interval_hours() -> float:
    raw = (os.getenv("HISTORY_INTERVAL_HOURS") or "").strip()
    try:
        return max(1.0, float(raw))
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL_HOURS


def env_initial_delay() -> float:
    raw = (os.getenv("HISTORY_INITIAL_DELAY_SECONDS") or "").strip()
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return DEFAULT_INITIAL_DELAY


async def history_loop(
    history: PriceHistory,
    *,
    interval_hours: float | None = None,
    initial_delay: float | None = None,
    queries: list[str] | None = None,
    extra_queries: Callable[[], list[str]] | None = None,
) -> None:
    """Фоновий цикл для worker'а бота.

    ``extra_queries`` викликається перед кожним проходом — так назви товарів
    з обраного потрапляють в історію без перезапуску бота.
    """
    interval = (
        env_interval_hours()
        if interval_hours is None
        else max(1.0, float(interval_hours))
    )
    delay = env_initial_delay() if initial_delay is None else max(0.0, float(initial_delay))
    query_list = queries if queries is not None else env_queries()
    if delay:
        await asyncio.sleep(delay)
    while True:
        try:
            base = list(query_list) if query_list is not None else list(TRACKED_QUERIES)
            if extra_queries is not None:
                try:
                    extra = extra_queries() or []
                except Exception as exc:  # noqa: BLE001 — додаткові запити не критичні
                    print(f"[history] Не вдалося отримати додаткові запити: {exc}", flush=True)
                    extra = []
                base = list(dict.fromkeys([*base, *extra]))
            result = await asyncio.to_thread(
                history.snapshot_once,
                base,
            )
            print(
                "[history] Збір завершено: "
                f"{result['queries']} запитів, {result['found']} товарів, "
                f"{result['saved']} нових знімків, помилок: {result['errors']}",
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001 — цикл не має помирати
            print(f"[history] Помилка циклу: {exc}", flush=True)
        await asyncio.sleep(interval * 3600)


def main() -> None:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description="Збір історії цін")
    parser.add_argument("--once", action="store_true", help="один прохід і вихід")
    parser.add_argument("--interval", type=float, default=None, help="годин між проходами")
    parser.add_argument("--queries", default="", help="свої запити через кому")
    parser.add_argument("--limit", type=int, default=DEFAULT_PER_QUERY)
    args = parser.parse_args()

    queries = [part.strip() for part in args.queries.split(",") if part.strip()] or None
    history = PriceHistory()
    if args.once:
        result = history.snapshot_once(queries=queries, per_query=max(1, args.limit))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    asyncio.run(
        history_loop(
            history,
            interval_hours=args.interval,
            initial_delay=0,
            queries=queries,
        )
    )


if __name__ == "__main__":
    main()
