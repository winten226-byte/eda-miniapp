from __future__ import annotations

"""Обране та сповіщення про зниження ціни."""
from .core import _num, chunks, iso_now

class FavoritesMixin:
    def add_favorite(self, user_id: str, row: dict) -> str:
        """Додати товар в обране або оновити його ціну й дані картки."""
        user_id = str(user_id or "")
        key = str(row.get("product_key") or "")
        price = _num(row.get("price"))
        if not user_id or not key or price is None:
            return ""
        now = iso_now()
        old_price = _num(row.get("old_price"))
        unit_price = _num(row.get("unit_price"))
        discount = 0.0
        if old_price is not None and old_price > price:
            discount = round((old_price - price) / old_price * 100, 1)
        on_sale = 1 if discount else 0
        with self._lock, self._connect() as conn:
            conn.execute(
                self._sql(
                    """
                    INSERT INTO favorites (
                        user_id, product_key, store, name, url, price, old_price,
                        unit_price, unit_label, image, weight, price_unit,
                        sale_type, form, on_sale, discount_percent,
                        alert_mode, target_price, alert_percent,
                        last_notified_price, last_notified_at,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (user_id, product_key) DO UPDATE SET
                        store = excluded.store,
                        name = excluded.name,
                        url = excluded.url,
                        price = excluded.price,
                        old_price = excluded.old_price,
                        unit_price = excluded.unit_price,
                        unit_label = excluded.unit_label,
                        image = excluded.image,
                        weight = excluded.weight,
                        price_unit = excluded.price_unit,
                        sale_type = excluded.sale_type,
                        form = excluded.form,
                        on_sale = excluded.on_sale,
                        discount_percent = excluded.discount_percent,
                        updated_at = excluded.updated_at
                    """
                ),
                (
                    user_id,
                    key,
                    str(row.get("store") or "")[:60],
                    str(row.get("name") or "")[:300],
                    str(row.get("url") or "")[:1000],
                    round(price, 2),
                    old_price,
                    round(unit_price, 2) if unit_price is not None else None,
                    str(row.get("unit_label") or "")[:20],
                    str(row.get("image") or "")[:1000],
                    str(row.get("weight") or "")[:60],
                    str(row.get("price_unit") or "шт")[:20],
                    str(row.get("sale_type") or "packed")[:20],
                    str(row.get("form") or "свіжий")[:40],
                    on_sale,
                    discount,
                    "any",
                    None,
                    0.0,
                    None,
                    "",
                    now,
                    now,
                ),
            )
        return key

    def remove_favorite(self, user_id: str, product_key: str) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                self._sql(
                    "DELETE FROM favorites WHERE user_id = ? AND product_key = ?"
                ),
                (str(user_id or ""), str(product_key or "")),
            )
            return int(cursor.rowcount or 0) > 0

    def clear_favorites(self, user_id: str) -> int:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                self._sql("DELETE FROM favorites WHERE user_id = ?"),
                (str(user_id or ""),),
            )
            return int(cursor.rowcount or 0)

    def list_favorites(self, user_id: str, limit: int = 100) -> list[dict]:
        with self._connect() as conn:
            return self._rows(
                conn.execute(
                    self._sql(
                        "SELECT * FROM favorites WHERE user_id = ? "
                        "ORDER BY created_at DESC LIMIT ?"
                    ),
                    (str(user_id or ""), max(1, min(int(limit), 500))),
                )
            )

    def favorite_keys(self, user_id: str) -> list[str]:
        with self._connect() as conn:
            rows = self._rows(
                conn.execute(
                    self._sql(
                        "SELECT product_key FROM favorites WHERE user_id = ?"
                    ),
                    (str(user_id or ""),),
                )
            )
        return [str(row["product_key"]) for row in rows]

    def favorite_meta(self, user_id: str) -> dict[str, dict]:
        """Легкі метадані обраного (для позначки карток у пошуку)."""
        with self._connect() as conn:
            rows = self._rows(
                conn.execute(
                    self._sql(
                        "SELECT product_key, alert_mode, target_price, alert_percent "
                        "FROM favorites WHERE user_id = ?"
                    ),
                    (str(user_id or ""),),
                )
            )
        result: dict[str, dict] = {}
        for row in rows:
            key = str(row.get("product_key") or "")
            if not key:
                continue
            result[key] = {
                "alert_mode": row.get("alert_mode") or "any",
                "target_price": row.get("target_price"),
                "alert_percent": float(row.get("alert_percent") or 0),
            }
        return result

    def favorite_count(self, user_id: str) -> int:
        with self._connect() as conn:
            return self._scalar(
                conn,
                "SELECT COUNT(*) FROM favorites WHERE user_id = ?",
                (str(user_id or ""),),
            )

    def set_favorite_alert(
        self,
        user_id: str,
        product_key: str,
        *,
        mode: str = "any",
        target_price: float | None = None,
        alert_percent: float = 0.0,
    ) -> bool:
        mode = mode if mode in ("any", "target", "percent") else "any"
        target = _num(target_price)
        percent = _num(alert_percent) or 0.0
        if mode == "target" and target is None:
            return False
        percent = max(1.0, min(90.0, percent)) if mode == "percent" else 0.0
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                self._sql(
                    "UPDATE favorites SET alert_mode = ?, target_price = ?, "
                    "alert_percent = ?, updated_at = ? "
                    "WHERE user_id = ? AND product_key = ?"
                ),
                (
                    mode,
                    target if mode == "target" else None,
                    percent if mode == "percent" else 0.0,
                    iso_now(),
                    str(user_id or ""),
                    str(product_key or ""),
                ),
            )
            return int(cursor.rowcount or 0) > 0

    def favorite_alert_candidates(self, limit: int = 5000) -> list[dict]:
        """Усі товари в обраному разом зі станом сповіщень користувача."""
        with self._connect() as conn:
            return self._rows(
                conn.execute(
                    self._sql(
                        """
                        SELECT f.*, COALESCE(s.alerts_enabled, 1) AS alerts_enabled
                        FROM favorites f
                        LEFT JOIN user_settings s ON s.user_id = f.user_id
                        ORDER BY f.updated_at
                        LIMIT ?
                        """
                    ),
                    (max(1, min(int(limit), 20000)),),
                )
            )

    def latest_price_snapshots(self, keys: list[str]) -> dict[str, dict]:
        """Останній знімок ціни для кожного товару."""
        unique = list(dict.fromkeys(str(key) for key in keys if key))[:5000]
        if not unique:
            return {}
        result: dict[str, dict] = {}
        with self._connect() as conn:
            for chunk in chunks(unique, 300):
                placeholders = ", ".join("?" for _ in chunk)
                rows = self._rows(
                    conn.execute(
                        self._sql(
                            "SELECT product_key, price, old_price, unit_price, "
                            "unit_label, captured_at FROM price_snapshots "
                            f"WHERE product_key IN ({placeholders}) "
                            "ORDER BY captured_at DESC"
                        ),
                        tuple(chunk),
                    )
                )
                for row in rows:
                    result.setdefault(str(row["product_key"]), row)
        return result

    def apply_favorite_snapshot(
        self,
        product_key: str,
        snapshot: dict,
        user_id: str | None = None,
    ) -> int:
        """Оновити збережену ціну обраного за останнім знімком."""
        key = str(product_key or "")
        price = _num(snapshot.get("price"))
        if not key or price is None:
            return 0
        old_price = _num(snapshot.get("old_price"))
        unit_price = _num(snapshot.get("unit_price"))
        discount = 0.0
        if old_price is not None and old_price > price:
            discount = round((old_price - price) / old_price * 100, 1)
        where = "product_key = ?"
        params: list[Any] = [
            round(price, 2),
            old_price,
            round(unit_price, 2) if unit_price is not None else None,
            str(snapshot.get("unit_label") or "")[:20],
            1 if discount else 0,
            discount,
            iso_now(),
            key,
        ]
        if user_id is not None:
            where += " AND user_id = ?"
            params.append(str(user_id))
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                self._sql(
                    "UPDATE favorites SET price = ?, old_price = ?, "
                    "unit_price = ?, unit_label = ?, on_sale = ?, "
                    "discount_percent = ?, updated_at = ? "
                    f"WHERE {where}"
                ),
                tuple(params),
            )
            return int(cursor.rowcount or 0)

    def mark_favorite_notified(
        self,
        user_id: str,
        product_key: str,
        snapshot: dict,
        notified_price: float,
    ) -> bool:
        """Зафіксувати надіслане сповіщення й оновити ціну товару."""
        key = str(product_key or "")
        price = _num(snapshot.get("price")) or _num(notified_price)
        if not key or price is None:
            return False
        old_price = _num(snapshot.get("old_price"))
        unit_price = _num(snapshot.get("unit_price"))
        discount = 0.0
        if old_price is not None and old_price > price:
            discount = round((old_price - price) / old_price * 100, 1)
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                self._sql(
                    "UPDATE favorites SET price = ?, old_price = ?, "
                    "unit_price = ?, unit_label = ?, on_sale = ?, "
                    "discount_percent = ?, last_notified_price = ?, "
                    "last_notified_at = ?, updated_at = ? "
                    "WHERE user_id = ? AND product_key = ?"
                ),
                (
                    round(price, 2),
                    old_price,
                    round(unit_price, 2) if unit_price is not None else None,
                    str(snapshot.get("unit_label") or "")[:20],
                    1 if discount else 0,
                    discount,
                    round(price, 2),
                    iso_now(),
                    iso_now(),
                    str(user_id or ""),
                    key,
                ),
            )
            return int(cursor.rowcount or 0) > 0

    def set_alerts_enabled(self, user_id: str, enabled: bool) -> None:
        now = iso_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                self._sql(
                    """
                    INSERT INTO user_settings (user_id, alerts_enabled, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT (user_id) DO UPDATE SET
                        alerts_enabled = excluded.alerts_enabled,
                        updated_at = excluded.updated_at
                    """
                ),
                (str(user_id or ""), 1 if enabled else 0, now),
            )

    def alerts_enabled(self, user_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                self._sql(
                    "SELECT alerts_enabled FROM user_settings WHERE user_id = ?"
                ),
                (str(user_id or ""),),
            ).fetchone()
        if row is None:
            return True
        if isinstance(row, dict):
            return bool(row.get("alerts_enabled", 1))
        return bool(row[0])
