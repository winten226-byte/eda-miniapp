from __future__ import annotations

"""Історія цін."""
from datetime import timedelta

from .core import chunks, parse_iso, utcnow

class HistoryMixin:
    def add_price_snapshots(
        self,
        rows: list[dict],
        *,
        min_gap_hours: float = 20,
        captured_at: str | None = None,
    ) -> int:
        """Зберегти знімки цін.

        Якщо ціна не змінилася й попередній знімок свіжіший за
        ``min_gap_hours``, новий рядок не додається — так історія лишається
        денною, а не роздувається кожні 6 годин.
        """
        if not rows:
            return 0
        now = utcnow()
        stamp = captured_at or now.isoformat(timespec="seconds")
        cutoff = (now - timedelta(hours=max(0.0, min_gap_hours))).isoformat(
            timespec="seconds"
        )
        keys = list(
            dict.fromkeys(
                str(row.get("product_key") or "")
                for row in rows
                if row.get("product_key")
            )
        )
        if not keys:
            return 0

        with self._lock, self._connect() as conn:
            last: dict[str, tuple[float, str]] = {}
            for chunk in chunks(keys, 300):
                placeholders = ", ".join("?" for _ in chunk)
                found = self._rows(
                    conn.execute(
                        self._sql(
                            "SELECT product_key, price, unit_price, captured_at "
                            "FROM price_snapshots "
                            f"WHERE product_key IN ({placeholders}) "
                            "AND captured_at >= ? "
                            "ORDER BY captured_at"
                        ),
                        (*chunk, cutoff),
                    )
                )
                for item in found:
                    value = (
                        item["unit_price"]
                        if item["unit_price"] is not None
                        else item["price"]
                    )
                    last[str(item["product_key"])] = (
                        float(value),
                        str(item["captured_at"]),
                    )

            inserted = 0
            for row in rows:
                key = str(row.get("product_key") or "")
                if not key:
                    continue
                try:
                    price = float(row.get("price") or 0)
                except (TypeError, ValueError):
                    continue
                if price <= 0:
                    continue
                unit_price = row.get("unit_price")
                try:
                    unit_price = float(unit_price) if unit_price is not None else None
                except (TypeError, ValueError):
                    unit_price = None
                old_price = row.get("old_price")
                try:
                    old_price = float(old_price) if old_price is not None else None
                except (TypeError, ValueError):
                    old_price = None
                value = unit_price if unit_price is not None else price
                previous = last.get(key)
                if (
                    previous is not None
                    and abs(previous[0] - value) < 0.005
                    and previous[1] >= cutoff
                ):
                    continue
                conn.execute(
                    self._sql(
                        """
                        INSERT INTO price_snapshots (
                            product_key, store, name, url, price, old_price,
                            unit_price, unit_label, captured_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """
                    ),
                    (
                        key,
                        str(row.get("store") or "")[:60],
                        str(row.get("name") or "")[:300],
                        str(row.get("url") or "")[:1000],
                        price,
                        old_price,
                        unit_price,
                        str(row.get("unit_label") or "")[:20],
                        stamp,
                    ),
                )
                last[key] = (value, stamp)
                inserted += 1
            return inserted

    def price_stats_many(
        self,
        keys: list[str],
        days: int = 90,
        *,
        max_points: int = 60,
    ) -> dict[str, dict]:
        """Агрегувати історію за списком товарів одним запитом."""
        unique = list(dict.fromkeys(str(key) for key in keys if key))[:500]
        if not unique:
            return {}
        cutoff = (utcnow() - timedelta(days=max(1, int(days)))).isoformat(
            timespec="seconds"
        )
        rows: list[dict] = []
        with self._connect() as conn:
            for chunk in chunks(unique, 300):
                placeholders = ", ".join("?" for _ in chunk)
                rows.extend(
                    self._rows(
                        conn.execute(
                            self._sql(
                                "SELECT product_key, price, old_price, unit_price, "
                                "unit_label, captured_at FROM price_snapshots "
                                f"WHERE product_key IN ({placeholders}) "
                                "AND captured_at >= ? "
                                "ORDER BY captured_at"
                            ),
                            (*chunk, cutoff),
                        )
                    )
                )

        grouped: dict[str, list[dict]] = {}
        for row in rows:
            grouped.setdefault(str(row["product_key"]), []).append(row)

        result: dict[str, dict] = {}
        for key, items in grouped.items():
            values: list[float] = []
            points: list[dict] = []
            for item in items:
                value = (
                    item["unit_price"]
                    if item["unit_price"] is not None
                    else item["price"]
                )
                try:
                    value = round(float(value), 2)
                except (TypeError, ValueError):
                    continue
                values.append(value)
                points.append({"at": item["captured_at"], "value": value})
            if not values:
                continue
            ordered = sorted(values)
            middle = len(ordered) // 2
            if len(ordered) % 2:
                median = ordered[middle]
            else:
                median = (ordered[middle - 1] + ordered[middle]) / 2
            first_at = str(items[0]["captured_at"])
            last_at = str(items[-1]["captured_at"])
            first_dt = parse_iso(first_at)
            last_dt = parse_iso(last_at)
            span_days = 0.0
            if first_dt and last_dt:
                span_days = round(
                    (last_dt - first_dt).total_seconds() / 86400, 1
                )
            if max_points > 1 and len(points) > max_points:
                step = (len(points) - 1) / (max_points - 1)
                points = [
                    points[min(len(points) - 1, int(round(index * step)))]
                    for index in range(max_points)
                ]
            result[key] = {
                "count": len(values),
                "min": round(min(values), 2),
                "max": round(max(values), 2),
                "avg": round(sum(values) / len(values), 2),
                "median": round(median, 2),
                "current": values[-1],
                "first_at": first_at,
                "last_at": last_at,
                "span_days": span_days,
                "distinct_values": len({f"{value:.2f}" for value in values}),
                "points": points,
            }
        return result

    def price_history_overview(self) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS snapshots, "
                "COUNT(DISTINCT product_key) AS products, "
                "MAX(captured_at) AS last_captured "
                "FROM price_snapshots"
            ).fetchone()
            if row is None:
                return {"snapshots": 0, "products": 0, "last_captured": ""}
            data = dict(row)
            return {
                "snapshots": int(data.get("snapshots") or 0),
                "products": int(data.get("products") or 0),
                "last_captured": str(data.get("last_captured") or ""),
            }

    def prune_price_snapshots(self, days: int = 400) -> int:
        """Видалити дуже старі знімки, щоб база не росла безмежно."""
        cutoff = (utcnow() - timedelta(days=max(30, int(days)))).isoformat(
            timespec="seconds"
        )
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                self._sql("DELETE FROM price_snapshots WHERE captured_at < ?"),
                (cutoff,),
            )
            return int(cursor.rowcount or 0)
