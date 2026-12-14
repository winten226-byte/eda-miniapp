# -*- coding: utf-8 -*-
"""Обране та сповіщення про зниження ціни.

Mini App додає товари в обране (сердечко на картці), а worker бота
періодично порівнює останні знімки цін із збереженою ціною та надсилає
повідомлення, коли ціна знизилась.

Змінні оточення:
    ALERTS_ENABLED                — ``0`` вимикає фоновий цикл сповіщень
    ALERTS_INTERVAL_HOURS         — інтервал перевірки (типово 1)
    ALERTS_INITIAL_DELAY_SECONDS  — затримка першого запуску (типово 60)
    ALERTS_MAX_PER_RUN            — максимум повідомлень за один прохід
"""
from __future__ import annotations

import asyncio
import html
import os
import threading
import time
from typing import Any, Callable

from price_history import product_row
from storage import Database

# Режими сповіщень.
ALERT_MODES = {
    "any": "будь-яке зниження",
    "target": "цільова ціна",
    "percent": "мінімальна знижка",
}
ALERT_LABELS = {
    "any": "будь-яке зниження",
    "target": "цільова ціна",
    "percent": "мінімальна знижка",
}

# Захист від зловживань: одна людина не може тримати тисячі товарів.
FAVORITE_LIMIT = 100
MAX_ALERT_FAVORITES = 5000
MAX_ALERT_PER_RUN = 200
DEFAULT_INTERVAL_HOURS = 1.0
DEFAULT_INITIAL_DELAY = 60.0

__all__ = [
    "ALERT_LABELS",
    "ALERT_MODES",
    "FAVORITE_LIMIT",
    "FavoriteStore",
    "alert_decision",
    "alerts_loop",
    "build_alert",
    "favorite_row",
    "format_alert",
]


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def favorite_row(product: Any) -> dict | None:
    """Нормалізувати товар для таблиці ``favorites``."""
    base = product_row(product)
    if not base:
        return None
    try:
        data = product.to_dict() if hasattr(product, "to_dict") else dict(product)
    except (TypeError, ValueError):
        data = {}
    price = _num(base.get("price")) or 0.0
    old_price = _num(base.get("old_price"))
    raw_discount = data.get("discount_percent")
    if raw_discount is None or raw_discount == "":
        discount = (
            round((old_price - price) / old_price * 100, 1)
            if old_price is not None and old_price > price
            else 0.0
        )
    else:
        try:
            discount = float(raw_discount)
        except (TypeError, ValueError):
            discount = 0.0
    base.update(
        {
            "image": str(data.get("image") or "")[:1000],
            "weight": str(data.get("weight") or "")[:60],
            "price_unit": str(data.get("price_unit") or "шт")[:20],
            "sale_type": str(data.get("sale_type") or "packed")[:20],
            "form": str(data.get("form") or "свіжий")[:40],
            "on_sale": 1 if (data.get("on_sale") or discount) else 0,
            "discount_percent": round(float(discount or 0), 1),
        }
    )
    # Ключ, який надіслав Mini App, має пріоритет: він уже враховує
    # історію цін і гарантовано збігається з сердечком на картці.
    provided = str(
        data.get("history_key") or data.get("product_key") or ""
    ).strip()
    if provided:
        base["product_key"] = provided[:64]
    return base


class FavoriteStore:
    """Ліниве підключення до БД та операції з обраним."""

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
                print(f"[favorites] Сховище недоступне: {exc}", flush=True)
                return None

    def add(
        self,
        user_id: str,
        product: Any,
        *,
        limit: int = FAVORITE_LIMIT,
    ) -> str:
        """Додати товар в обране. Повертає ключ або ``""``."""
        row = favorite_row(product)
        if not row:
            return ""
        db = self._get_db()
        if db is None:
            return ""
        try:
            keys = db.favorite_keys(user_id)
            if row["product_key"] not in keys and len(keys) >= limit:
                return ""
            return db.add_favorite(user_id, row)
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося додати товар: {exc}", flush=True)
            return ""

    def remove(self, user_id: str, product_key: str) -> bool:
        db = self._get_db()
        if db is None:
            return False
        try:
            return db.remove_favorite(user_id, product_key)
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося прибрати товар: {exc}", flush=True)
            return False

    def clear(self, user_id: str) -> int:
        db = self._get_db()
        if db is None:
            return 0
        try:
            return db.clear_favorites(user_id)
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося очистити обране: {exc}", flush=True)
            return 0

    def list(self, user_id: str, limit: int = FAVORITE_LIMIT) -> list[dict]:
        db = self._get_db()
        if db is None:
            return []
        try:
            rows = db.list_favorites(user_id, limit)
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося прочитати обране: {exc}", flush=True)
            return []
        items: list[dict] = []
        for row in rows:
            items.append(
                {
                    "store": row.get("store") or "",
                    "name": row.get("name") or "",
                    "url": row.get("url") or "",
                    "price": row.get("price") or 0,
                    "old_price": row.get("old_price"),
                    "unit_price": row.get("unit_price"),
                    "unit_label": row.get("unit_label") or "",
                    "price_unit": row.get("price_unit") or "шт",
                    "image": row.get("image") or "",
                    "weight": row.get("weight") or "",
                    "sale_type": row.get("sale_type") or "packed",
                    "form": row.get("form") or "свіжий",
                    "on_sale": bool(row.get("on_sale")),
                    "discount_percent": float(row.get("discount_percent") or 0),
                    "history_key": row.get("product_key") or "",
                    "product_key": row.get("product_key") or "",
                    "is_favorite": True,
                    "alert_mode": row.get("alert_mode") or "any",
                    "target_price": row.get("target_price"),
                    "alert_percent": float(row.get("alert_percent") or 0),
                    "created_at": row.get("created_at") or "",
                }
            )
        return items

    def keys(self, user_id: str) -> list[str]:
        db = self._get_db()
        if db is None:
            return []
        try:
            return db.favorite_keys(user_id)
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося прочитати ключі: {exc}", flush=True)
            return []

    def keys_meta(self, user_id: str) -> dict[str, dict]:
        """Ключі обраного + налаштування сповіщень (без важких полів)."""
        db = self._get_db()
        if db is None:
            return {}
        try:
            return db.favorite_meta(user_id)
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося прочитати метадані: {exc}", flush=True)
            return {}

    def count(self, user_id: str) -> int:
        db = self._get_db()
        if db is None:
            return 0
        try:
            return db.favorite_count(user_id)
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося порахувати обране: {exc}", flush=True)
            return 0

    def set_alert(
        self,
        user_id: str,
        product_key: str,
        *,
        mode: str = "any",
        target_price: float | None = None,
        alert_percent: float = 0.0,
    ) -> bool:
        db = self._get_db()
        if db is None:
            return False
        try:
            return db.set_favorite_alert(
                user_id,
                product_key,
                mode=mode,
                target_price=target_price,
                alert_percent=alert_percent,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося зберегти сповіщення: {exc}", flush=True)
            return False

    def enabled(self, user_id: str) -> bool:
        db = self._get_db()
        if db is None:
            return True
        try:
            return db.alerts_enabled(user_id)
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося прочитати налаштування: {exc}", flush=True)
            return True

    def set_enabled(self, user_id: str, enabled: bool) -> bool:
        db = self._get_db()
        if db is None:
            return False
        try:
            db.set_alerts_enabled(user_id, enabled)
            return True
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося змінити налаштування: {exc}", flush=True)
            return False

    def names_for_history(self, limit: int = 40) -> list[str]:
        """Назви товарів з обраного — додаємо до запитів історії цін."""
        db = self._get_db()
        if db is None:
            return []
        try:
            names = db.favorite_names(limit)
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося прочитати назви: {exc}", flush=True)
            return []
        result: list[str] = []
        seen: set[str] = set()
        for name in names:
            text = str(name or "").strip()[:80]
            if not text or text in seen:
                continue
            seen.add(text)
            result.append(text)
        return result

    def collect_alerts(self, *, limit: int = MAX_ALERT_FAVORITES) -> dict:
        """Підготувати сповіщення за останніми знімками цін."""
        db = self._get_db()
        if db is None:
            return {"checked": 0, "alerts": [], "refreshed": 0}
        try:
            rows = db.favorite_alert_candidates(limit)
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося прочитати обране: {exc}", flush=True)
            return {"checked": 0, "alerts": [], "refreshed": 0}
        keys = list(
            dict.fromkeys(
                str(row.get("product_key") or "")
                for row in rows
                if row.get("product_key")
            )
        )
        try:
            latest = db.latest_price_snapshots(keys)
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося прочитати знімки: {exc}", flush=True)
            return {"checked": len(rows), "alerts": [], "refreshed": 0}

        alerts: list[dict] = []
        refreshed = 0
        for row in rows:
            key = str(row.get("product_key") or "")
            snapshot = latest.get(key)
            if not snapshot:
                continue
            if int(row.get("alerts_enabled") or 0):
                decision = alert_decision(row, snapshot)
                if decision:
                    alerts.append(build_alert(row, snapshot, decision))
                    continue
            # Ціну оновлюємо навіть без сповіщення, щоб наступного разу
            # порівнювати з актуальним рівнем.
            refreshed += db.apply_favorite_snapshot(key, snapshot, row.get("user_id"))
        return {"checked": len(rows), "alerts": alerts, "refreshed": refreshed}

    def mark_notified(self, alert: dict) -> bool:
        db = self._get_db()
        if db is None:
            return False
        try:
            return db.mark_favorite_notified(
                str(alert.get("user_id") or ""),
                str(alert.get("product_key") or ""),
                alert.get("snapshot") or {},
                float(alert.get("price") or 0),
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[favorites] Не вдалося позначити сповіщення: {exc}", flush=True)
            return False


def alert_decision(favorite: dict, snapshot: dict) -> dict | None:
    """Вирішити, чи варто надсилати сповіщення про цей знімок."""
    current = _num(snapshot.get("price"))
    previous = _num(favorite.get("price"))
    if current is None or previous is None:
        return None
    last = _num(favorite.get("last_notified_price"))
    # Не повторюємо повідомлення про ту саму ціну, але нове зниження
    # навіть вище попереднього мінімуму все одно показуємо.
    if last is not None and abs(current - last) < 0.005:
        return None

    drop = previous - current
    drop_percent = (drop / previous * 100) if previous else 0.0
    mode = str(favorite.get("alert_mode") or "any")
    if mode not in ALERT_MODES:
        mode = "any"

    if mode == "target":
        target = _num(favorite.get("target_price"))
        if target is None or current > target + 0.005:
            return None
        if drop <= 0.005:
            return None
        return {
            "mode": mode,
            "drop": round(drop, 2),
            "drop_percent": round(drop_percent, 1),
            "target": round(target, 2),
        }

    if mode == "percent":
        need = _num(favorite.get("alert_percent")) or 0.0
        if need <= 0 or drop_percent + 0.05 < need:
            return None
        if drop <= 0.005:
            return None
        return {
            "mode": mode,
            "drop": round(drop, 2),
            "drop_percent": round(drop_percent, 1),
            "need": round(need, 1),
        }

    if drop <= 0.005:
        return None
    return {
        "mode": "any",
        "drop": round(drop, 2),
        "drop_percent": round(drop_percent, 1),
    }


def format_alert(favorite: dict, snapshot: dict, decision: dict) -> str:
    """HTML-текст повідомлення про зниження ціни."""
    name = html.escape(str(favorite.get("name") or "Товар"))
    store = html.escape(str(favorite.get("store") or ""))
    previous = _num(favorite.get("price")) or 0.0
    current = _num(snapshot.get("price")) or 0.0
    drop = float(decision.get("drop") or max(0.0, previous - current))
    percent = float(
        decision.get("drop_percent")
        or ((drop / previous * 100) if previous else 0.0)
    )
    lines = ["📉 <b>Ціна знизилась!</b>", "", f"<b>{name}</b>"]
    if store:
        lines.append(store)
    lines += [
        "",
        f"Було: <s>{previous:.2f} грн</s>",
        f"Зараз: <b>{current:.2f} грн</b>",
        f"Зниження: <b>−{drop:.2f} грн</b> ({percent:.0f}%)",
    ]
    mode = decision.get("mode")
    if mode == "target" and decision.get("target") is not None:
        lines.append(f"Досягнуто цільової ціни {float(decision['target']):.2f} грн.")
    elif mode == "percent" and decision.get("need"):
        lines.append(f"Це не менше заданих {float(decision['need']):.0f}%.")
    unit_label = str(snapshot.get("unit_label") or favorite.get("unit_label") or "")
    unit_price = _num(snapshot.get("unit_price")) or _num(favorite.get("unit_price"))
    if unit_label and unit_price is not None:
        lines.append(f"Ціна за одиницю: {unit_price:.2f} {html.escape(unit_label)}")
    lines += [
        "",
        "Відкрийте Mini App, щоб переглянути товар або змінити сповіщення.",
    ]
    return "\n".join(lines)


def build_alert(favorite: dict, snapshot: dict, decision: dict) -> dict:
    current = _num(snapshot.get("price")) or 0.0
    return {
        "user_id": str(favorite.get("user_id") or ""),
        "product_key": str(favorite.get("product_key") or ""),
        "store": str(favorite.get("store") or ""),
        "name": str(favorite.get("name") or ""),
        "price": round(current, 2),
        "old_price": _num(snapshot.get("old_price")),
        "unit_price": _num(snapshot.get("unit_price")),
        "unit_label": str(
            snapshot.get("unit_label") or favorite.get("unit_label") or ""
        ),
        "drop": decision.get("drop"),
        "drop_percent": decision.get("drop_percent"),
        "mode": decision.get("mode") or "any",
        "text": format_alert(favorite, snapshot, decision),
        "snapshot": snapshot,
    }


def env_alerts_enabled() -> bool:
    raw = (os.getenv("ALERTS_ENABLED") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def env_interval_hours() -> float:
    raw = (os.getenv("ALERTS_INTERVAL_HOURS") or "").strip()
    try:
        return max(0.05, float(raw))
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL_HOURS


def env_initial_delay() -> float:
    raw = (os.getenv("ALERTS_INITIAL_DELAY_SECONDS") or "").strip()
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return DEFAULT_INITIAL_DELAY


def env_max_per_run() -> int:
    raw = (os.getenv("ALERTS_MAX_PER_RUN") or "").strip()
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return MAX_ALERT_PER_RUN


async def alerts_loop(
    favorites: FavoriteStore,
    send: Callable[[str, str], Any],
    *,
    interval_hours: float | None = None,
    initial_delay: float | None = None,
    max_per_run: int | None = None,
) -> None:
    """Фоновий цикл: перевірити ціни й надіслати сповіщення."""
    interval = (
        env_interval_hours()
        if interval_hours is None
        else max(0.05, float(interval_hours))
    )
    delay = (
        env_initial_delay()
        if initial_delay is None
        else max(0.0, float(initial_delay))
    )
    limit = env_max_per_run() if max_per_run is None else max(1, int(max_per_run))
    if delay:
        await asyncio.sleep(delay)
    while True:
        try:
            result = await asyncio.to_thread(favorites.collect_alerts)
            alerts = result.get("alerts") or []
            sent = 0
            failed = 0
            for alert in alerts[:limit]:
                try:
                    ok = await send(alert.get("user_id") or "", alert.get("text") or "")
                except Exception as exc:  # noqa: BLE001 — один збій не зупиняє цикл
                    ok = False
                    print(f"[alerts] Помилка надсилання: {exc}", flush=True)
                if ok:
                    favorites.mark_notified(alert)
                    sent += 1
                else:
                    failed += 1
            if result.get("checked") or sent or failed:
                print(
                    "[alerts] Перевірено "
                    f"{result.get('checked', 0)}, надіслано {sent}, "
                    f"не вдалося {failed}",
                    flush=True,
                )
        except Exception as exc:  # noqa: BLE001 — цикл не має помирати
            print(f"[alerts] Помилка циклу: {exc}", flush=True)
        await asyncio.sleep(interval * 3600)
