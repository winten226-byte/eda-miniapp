# -*- coding: utf-8 -*-
"""Єдине сховище даних бота та Mini App.

За замовчуванням використовується SQLite (``eda.db``) — цього достатньо для
локальної розробки. У production задайте ``DATABASE_URL`` (PostgreSQL), щоб
web-сервіс і worker бачили одні й ті самі користувачів, відгуки та події.

Старий ``stats.json`` імпортується автоматично один раз. Після успішного
імпорту файл не видаляється — він залишається як резервна копія.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

HERE = Path(__file__).resolve().parent
DEFAULT_SQLITE_PATH = HERE / "eda.db"

# Лічильники в профілі користувача.
USER_COUNTERS = (
    "starts",
    "opens",
    "infos",
    "feedbacks",
    "locations",
    "messages",
)

def _num(value: Any) -> float | None:
    """Перетворити значення на додатне число або ``None``."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


# Подія -> лічильник у профілі користувача.
EVENT_COUNTERS = {
    "start": "starts",
    "app": "opens",
    "webapp": "opens",
    "info": "infos",
    "feedback": "feedbacks",
    "location": "locations",
    "message": "messages",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utcnow().isoformat(timespec="seconds")


def parse_iso(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def chunks(items: list, size: int):
    """Ділити список на частини для запитів ``IN (...)``."""
    for index in range(0, len(items), size):
        yield items[index : index + size]


class Database:
    """Мінімальний шар над SQLite/PostgreSQL без ORM.

    SQL пише з ``?``-плейсхолдерами; для PostgreSQL вони замінюються на ``%s``.
    Це дозволяє тримати одну схему та один набір запитів для обох рушіїв.
    """

    def __init__(self, url: str | None = None, sqlite_path: Path | None = None):
        raw = config.env_database_url() if url is None else str(url).strip()
        if raw.startswith("postgres://"):
            raw = "postgresql://" + raw[len("postgres://") :]
        self.url = raw
        self.is_postgres = raw.startswith(("postgresql://", "postgres://"))
        self.sqlite_path = Path(
            sqlite_path or config.env_sqlite_path() or DEFAULT_SQLITE_PATH
        )
        self._lock = threading.RLock()
        self._migrate()

    # ---------- Підключення ----------

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        if self.is_postgres:
            import psycopg
            from psycopg.rows import dict_row

            conn = psycopg.connect(
                self.url, row_factory=dict_row, connect_timeout=10
            )
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
            return

        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.sqlite_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.is_postgres else sql

    @staticmethod
    def _rows(cursor: Any) -> list[dict]:
        return [dict(row) for row in cursor.fetchall()]

    def _scalar(self, conn: Any, sql: str, params: tuple = ()) -> int:
        row = conn.execute(self._sql(sql), params).fetchone()
        if row is None:
            return 0
        if isinstance(row, dict):
            return int(next(iter(row.values())) or 0)
        return int(row[0] or 0)

    # ---------- Схема ----------

    def _migrate(self) -> None:
        id_type = (
            "BIGSERIAL PRIMARY KEY"
            if self.is_postgres
            else "INTEGER PRIMARY KEY AUTOINCREMENT"
        )
        statements = [
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                username TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL DEFAULT '',
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                events INTEGER NOT NULL DEFAULT 0,
                starts INTEGER NOT NULL DEFAULT 0,
                opens INTEGER NOT NULL DEFAULT 0,
                infos INTEGER NOT NULL DEFAULT 0,
                feedbacks INTEGER NOT NULL DEFAULT 0,
                locations INTEGER NOT NULL DEFAULT 0,
                messages INTEGER NOT NULL DEFAULT 0,
                lat REAL,
                lon REAL,
                address TEXT NOT NULL DEFAULT ''
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS feedbacks (
                id {id_type},
                user_id TEXT,
                username TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'other',
                text TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'bot',
                verified INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS events (
                id {id_type},
                user_id TEXT,
                event TEXT NOT NULL,
                meta TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS price_snapshots (
                id {id_type},
                product_key TEXT NOT NULL,
                store TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                price REAL NOT NULL,
                old_price REAL,
                unit_price REAL,
                unit_label TEXT NOT NULL DEFAULT '',
                captured_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS favorites (
                id {id_type},
                user_id TEXT NOT NULL,
                product_key TEXT NOT NULL,
                store TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                price REAL NOT NULL DEFAULT 0,
                old_price REAL,
                unit_price REAL,
                unit_label TEXT NOT NULL DEFAULT '',
                image TEXT NOT NULL DEFAULT '',
                weight TEXT NOT NULL DEFAULT '',
                price_unit TEXT NOT NULL DEFAULT 'шт',
                sale_type TEXT NOT NULL DEFAULT 'packed',
                form TEXT NOT NULL DEFAULT 'свіжий',
                on_sale INTEGER NOT NULL DEFAULT 0,
                discount_percent REAL NOT NULL DEFAULT 0,
                alert_mode TEXT NOT NULL DEFAULT 'any',
                target_price REAL,
                alert_percent REAL NOT NULL DEFAULT 0,
                last_notified_price REAL,
                last_notified_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (user_id, product_key)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id TEXT PRIMARY KEY,
                alerts_enabled INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL,
                language TEXT NOT NULL DEFAULT 'uk',
                preferred_stores TEXT NOT NULL DEFAULT '',
                preferred_category TEXT NOT NULL DEFAULT ''
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS referrals (
                id {id_type},
                referrer_id TEXT NOT NULL,
                referred_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (referred_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS search_cache (
                cache_key TEXT PRIMARY KEY,
                kyiv_date TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS search_queries (
                query TEXT PRIMARY KEY,
                hits INTEGER NOT NULL DEFAULT 0,
                last_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_users_last_seen ON users(last_seen)",
            "CREATE INDEX IF NOT EXISTS idx_users_first_seen ON users(first_seen)",
            "CREATE INDEX IF NOT EXISTS idx_feedbacks_created ON feedbacks(created_at)",
            "CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at)",
            "CREATE INDEX IF NOT EXISTS idx_events_user ON events(user_id, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_snapshots_key_time ON price_snapshots(product_key, captured_at)",
            "CREATE INDEX IF NOT EXISTS idx_snapshots_captured ON price_snapshots(captured_at)",
            "CREATE INDEX IF NOT EXISTS idx_favorites_user ON favorites(user_id, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_favorites_key ON favorites(product_key)",
            "CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referrals(referrer_id, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_search_cache_date ON search_cache(kyiv_date)",
            "CREATE INDEX IF NOT EXISTS idx_search_queries_hits ON search_queries(hits, last_at)",
        ]
        alter_statements = [
            "ALTER TABLE user_settings ADD COLUMN language TEXT NOT NULL DEFAULT 'uk'",
            "ALTER TABLE user_settings ADD COLUMN preferred_stores TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE user_settings ADD COLUMN preferred_category TEXT NOT NULL DEFAULT ''",
        ]
        with self._lock, self._connect() as conn:
            for statement in statements:
                conn.execute(statement)
            for statement in alter_statements:
                try:
                    if self.is_postgres:
                        stmt = statement.replace(" ADD COLUMN ", " ADD COLUMN IF NOT EXISTS ", 1)
                    else:
                        stmt = statement
                    conn.execute(stmt)
                except Exception as exc:
                    # Міграція має бути ідемпотентною лише для вже існуючої колонки.
                    msg = str(exc).lower()
                    if "duplicate column" in msg or "already exists" in msg:
                        continue
                    raise

    # ---------- Користувачі та події ----------

    def _touch_conn(
        self,
        conn: Any,
        user_id: str,
        username: str,
        name: str,
        event: str,
        now: str,
        meta: str = "",
    ) -> None:
        counter = EVENT_COUNTERS.get(event)
        flags = [1 if counter == column else 0 for column in USER_COUNTERS]
        placeholders = ", ".join("?" for _ in USER_COUNTERS)
        updates = ", ".join(
            f"{column} = users.{column} + excluded.{column}"
            for column in USER_COUNTERS
        )
        sql = f"""
            INSERT INTO users (
                user_id, username, name, first_seen, last_seen, events,
                {", ".join(USER_COUNTERS)}
            )
            VALUES (?, ?, ?, ?, ?, 1, {placeholders})
            ON CONFLICT (user_id) DO UPDATE SET
                username = excluded.username,
                name = excluded.name,
                last_seen = excluded.last_seen,
                events = users.events + 1,
                {updates}
        """
        conn.execute(
            self._sql(sql),
            (user_id, username, name, now, now, *flags),
        )
        conn.execute(
            self._sql(
                "INSERT INTO events (user_id, event, meta, created_at) "
                "VALUES (?, ?, ?, ?)"
            ),
            (user_id, event, meta[:500], now),
        )

    def touch_user(
        self,
        user_id: str,
        username: str = "",
        name: str = "",
        event: str = "message",
        meta: str = "",
    ) -> None:
        now = iso_now()
        with self._lock, self._connect() as conn:
            self._touch_conn(conn, user_id, username, name, event, now, meta)

    def set_location(
        self,
        user_id: str,
        username: str,
        name: str,
        lat: float,
        lon: float,
        address: str = "",
    ) -> None:
        now = iso_now()
        with self._lock, self._connect() as conn:
            self._touch_conn(conn, user_id, username, name, "location", now)
            conn.execute(
                self._sql(
                    "UPDATE users SET lat = ?, lon = ?, address = ? "
                    "WHERE user_id = ?"
                ),
                (float(lat), float(lon), str(address or "")[:200], user_id),
            )

    # ---------- Відгуки ----------

    def add_feedback(
        self,
        *,
        user_id: str | None,
        username: str,
        name: str,
        category: str,
        text: str,
        source: str = "bot",
        verified: bool = False,
    ) -> int:
        now = iso_now()
        values = (
            user_id or None,
            str(username or "")[:120],
            str(name or "")[:120],
            str(category or "other")[:40],
            str(text or "")[:2000],
            str(source or "bot")[:20],
            1 if verified else 0,
            now,
        )
        columns = (
            "user_id, username, name, category, text, source, verified, created_at"
        )
        placeholders = ", ".join("?" for _ in values)
        with self._lock, self._connect() as conn:
            if user_id:
                self._touch_conn(
                    conn,
                    str(user_id),
                    str(username or ""),
                    str(name or ""),
                    "feedback",
                    now,
                )
            if self.is_postgres:
                row = conn.execute(
                    self._sql(
                        f"INSERT INTO feedbacks ({columns}) "
                        f"VALUES ({placeholders}) RETURNING id"
                    ),
                    values,
                ).fetchone()
                return int(row["id"])
            cursor = conn.execute(
                self._sql(
                    f"INSERT INTO feedbacks ({columns}) VALUES ({placeholders})"
                ),
                values,
            )
            return int(cursor.lastrowid or 0)

    def feedback_total(self) -> int:
        with self._connect() as conn:
            return self._scalar(conn, "SELECT COUNT(*) AS count FROM feedbacks")

    def recent_feedbacks(self, limit: int = 10, page: int = 1) -> list[dict]:
        page = max(1, int(page or 1))
        limit = max(1, min(int(limit or 10), 100))
        offset = (page - 1) * limit
        with self._connect() as conn:
            return self._rows(
                conn.execute(
                    self._sql(
                        "SELECT * FROM feedbacks ORDER BY id DESC "
                        "LIMIT ? OFFSET ?"
                    ),
                    (limit, offset),
                )
            )

    # ---------- Аналітика ----------

    def get_user(self, user_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                self._sql("SELECT * FROM users WHERE user_id = ?"),
                (str(user_id),),
            ).fetchone()
        return dict(row) if row is not None else None

    def summary(self) -> dict:
        now = utcnow()
        day_ago = (now - timedelta(days=1)).isoformat(timespec="seconds")
        week_ago = (now - timedelta(days=7)).isoformat(timespec="seconds")
        with self._connect() as conn:
            total_users = self._scalar(
                conn, "SELECT COUNT(*) AS count FROM users"
            )
            new_24h = self._scalar(
                conn,
                "SELECT COUNT(*) AS count FROM users WHERE first_seen >= ?",
                (day_ago,),
            )
            new_7d = self._scalar(
                conn,
                "SELECT COUNT(*) AS count FROM users WHERE first_seen >= ?",
                (week_ago,),
            )
            active_24h = self._scalar(
                conn,
                "SELECT COUNT(*) AS count FROM users WHERE last_seen >= ?",
                (day_ago,),
            )
            starts = self._scalar(
                conn, "SELECT COALESCE(SUM(starts), 0) AS count FROM users"
            )
            opens = self._scalar(
                conn, "SELECT COALESCE(SUM(opens), 0) AS count FROM users"
            )
            feedbacks = self._scalar(
                conn, "SELECT COALESCE(SUM(feedbacks), 0) AS count FROM users"
            )
            saved_feedbacks = self._scalar(
                conn, "SELECT COUNT(*) AS count FROM feedbacks"
            )
            recent = self._rows(
                conn.execute(
                    self._sql(
                        "SELECT * FROM users ORDER BY last_seen DESC LIMIT 5"
                    )
                )
            )
        return {
            "total_users": total_users,
            "new_24h": new_24h,
            "new_7d": new_7d,
            "active_24h": active_24h,
            "starts": starts,
            "opens": opens,
            "feedbacks": feedbacks,
            "saved_feedbacks": saved_feedbacks,
            "recent_users": [(row["user_id"], row) for row in recent],
        }

    # ---------- Історія цін ----------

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

    # ---------- Обране та сповіщення ----------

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

    def get_user_settings(self, user_id: str) -> dict:
        """Налаштування користувача (мова, магазини, категорія)."""
        uid = str(user_id or "").strip()
        defaults = {
            "user_id": uid,
            "language": "uk",
            "preferred_stores": [],
            "preferred_category": "dairy",
            "alerts_enabled": True,
        }
        if not uid:
            return defaults
        with self._connect() as conn:
            rows = self._rows(
                conn.execute(
                    self._sql(
                        """
                        SELECT language, preferred_stores, preferred_category, alerts_enabled
                        FROM user_settings WHERE user_id = ?
                        """
                    ),
                    (uid,),
                )
            )
        if not rows:
            return defaults
        row = rows[0]
        lang = str(row.get("language") or "uk").strip().lower()
        if lang not in ("uk", "ru", "en"):
            lang = "uk"
        stores_raw = str(row.get("preferred_stores") or "").strip()
        stores = [s.strip() for s in stores_raw.split(",") if s.strip()]
        category = str(row.get("preferred_category") or "dairy").strip() or "dairy"
        return {
            "user_id": uid,
            "language": lang,
            "preferred_stores": stores,
            "preferred_category": category,
            "alerts_enabled": bool(row.get("alerts_enabled", 1)),
        }

    def set_user_settings(
        self,
        user_id: str,
        *,
        language: str | None = None,
        preferred_stores: list[str] | None = None,
        preferred_category: str | None = None,
        alerts_enabled: bool | None = None,
    ) -> dict:
        """Оновити налаштування користувача."""
        uid = str(user_id or "").strip()
        if not uid:
            return self.get_user_settings("")
        current = self.get_user_settings(uid)
        lang = current["language"] if language is None else str(language).strip().lower()
        if lang not in ("uk", "ru", "en"):
            lang = "uk"
        stores = current["preferred_stores"] if preferred_stores is None else [
            str(s).strip().lower() for s in preferred_stores if str(s).strip()
        ]
        category = (
            current["preferred_category"]
            if preferred_category is None
            else str(preferred_category).strip() or "dairy"
        )
        enabled = current["alerts_enabled"] if alerts_enabled is None else bool(alerts_enabled)
        now = iso_now()
        stores_value = ",".join(dict.fromkeys(stores))
        with self._lock, self._connect() as conn:
            conn.execute(
                self._sql(
                    """
                    INSERT INTO user_settings (user_id, alerts_enabled, updated_at, language, preferred_stores, preferred_category)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (user_id) DO UPDATE SET
                        alerts_enabled = excluded.alerts_enabled,
                        updated_at = excluded.updated_at,
                        language = excluded.language,
                        preferred_stores = excluded.preferred_stores,
                        preferred_category = excluded.preferred_category
                    """
                ),
                (uid, 1 if enabled else 0, now, lang, stores_value, category),
            )
        return self.get_user_settings(uid)

    def favorite_names(self, limit: int = 40) -> list[str]:
        """Назви товарів з обраного — щоб підібрати для збору історії цін."""
        with self._connect() as conn:
            rows = self._rows(
                conn.execute(
                    self._sql(
                        "SELECT DISTINCT name FROM favorites WHERE name <> '' "
                        "ORDER BY name LIMIT ?"
                    ),
                    (max(1, min(int(limit), 100)),),
                )
            )
        return [str(row["name"]).strip() for row in rows if str(row["name"]).strip()]

    # ---------- Реферали / запрошення ----------

    def record_referral(self, referrer_id: str, referred_id: str) -> bool:
        """Зберегти, хто запросив користувача (лише перший раз)."""
        referrer = str(referrer_id or "").strip()
        referred = str(referred_id or "").strip()
        if not referrer or not referred or referrer == referred:
            return False
        now = iso_now()
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                self._sql(
                    """
                    INSERT INTO referrals (referrer_id, referred_id, created_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT (referred_id) DO NOTHING
                    """
                ),
                (referrer, referred, now),
            )
            if int(cursor.rowcount or 0) <= 0:
                return False
            conn.execute(
                self._sql(
                    """
                    INSERT INTO events (user_id, event, meta, created_at)
                    VALUES (?, ?, ?, ?)
                    """
                ),
                (
                    referred,
                    "referral",
                    json.dumps({"referrer_id": referrer}, ensure_ascii=False),
                    now,
                ),
            )
        return True

    def referral_count(self, referrer_id: str) -> int:
        """Скільки користувачів прийшли за реферальним посиланням."""
        referrer = str(referrer_id or "").strip()
        if not referrer:
            return 0
        with self._connect() as conn:
            return self._scalar(
                conn,
                "SELECT COUNT(*) AS count FROM referrals WHERE referrer_id = ?",
                (referrer,),
            )

    # ---------- Кеш пошуку та історія запитів ----------

    def get_search_cache(self, cache_key: str) -> dict | None:
        """Повернути збережений результат пошуку або ``None``."""
        key = str(cache_key or "")
        if not key:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                self._sql(
                    "SELECT cache_key, kyiv_date, payload, created_at, updated_at "
                    "FROM search_cache WHERE cache_key = ?"
                ),
                (key,),
            ).fetchone()
        return dict(row) if row is not None else None

    def set_search_cache(
        self, cache_key: str, kyiv_date: str, payload: str
    ) -> None:
        """Зберегти/оновити стиснений результат пошуку на київську добу."""
        key = str(cache_key or "")
        if not key:
            return
        now = iso_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                self._sql(
                    """
                    INSERT INTO search_cache (
                        cache_key, kyiv_date, payload, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT (cache_key) DO UPDATE SET
                        kyiv_date = excluded.kyiv_date,
                        payload = excluded.payload,
                        updated_at = excluded.updated_at
                    """
                ),
                (key, str(kyiv_date or ""), str(payload or ""), now, now),
            )

    def delete_search_cache_before(self, kyiv_date: str) -> int:
        """Прибрати записи, старші за вказану київську добу."""
        day = str(kyiv_date or "")
        if not day:
            return 0
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                self._sql("DELETE FROM search_cache WHERE kyiv_date < ?"),
                (day,),
            )
            return int(cursor.rowcount or 0)

    def record_search_query(self, query: str) -> None:
        """Зарахувати реальний пошуковий запит для фонового прогріву."""
        text = str(query or "").strip()[:200]
        if not text:
            return
        now = iso_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                self._sql(
                    """
                    INSERT INTO search_queries (query, hits, last_at)
                    VALUES (?, 1, ?)
                    ON CONFLICT (query) DO UPDATE SET
                        hits = search_queries.hits + 1,
                        last_at = excluded.last_at
                    """
                ),
                (text, now),
            )

    def top_search_queries(self, limit: int = 10) -> list[dict]:
        """Найпопулярніші запити (для стартового прогріву кешу)."""
        try:
            count = max(1, min(int(limit), 100))
        except (TypeError, ValueError):
            count = 10
        with self._lock, self._connect() as conn:
            return self._rows(
                conn.execute(
                    self._sql(
                        "SELECT query, hits, last_at FROM search_queries "
                        "ORDER BY hits DESC, last_at DESC LIMIT ?"
                    ),
                    (count,),
                )
            )

    # ---------- Міграція зі stats.json ----------

    def import_legacy(self, path: Path) -> None:
        """Імпортувати старий JSON один раз. Повторний запуск нічого не робить."""
        path = Path(path)
        if not path.exists():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            LOG.warning(f"[db] Не вдалося прочитати {path}: {exc}")
            return
        if not isinstance(raw, dict):
            return

        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                self._sql(
                    "INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT (key) DO NOTHING"
                ),
                ("legacy_imported", "1"),
            )
            if cursor.rowcount == 0:
                return

            users = raw.get("users")
            users = users if isinstance(users, dict) else {}
            feedbacks = raw.get("feedbacks")
            feedbacks = feedbacks if isinstance(feedbacks, list) else []
            now = iso_now()
            imported_users = 0
            imported_feedbacks = 0

            for uid, record in users.items():
                if not isinstance(record, dict):
                    continue
                conn.execute(
                    self._sql(
                        """
                        INSERT INTO users (
                            user_id, username, name, first_seen, last_seen,
                            events, starts, opens, infos, feedbacks,
                            locations, messages, lat, lon, address
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (user_id) DO NOTHING
                        """
                    ),
                    (
                        str(uid),
                        str(record.get("username") or "")[:120],
                        str(record.get("name") or "")[:120],
                        str(record.get("first_seen") or now),
                        str(record.get("last_seen") or now),
                        int(record.get("events") or 0),
                        int(record.get("starts") or 0),
                        int(record.get("opens") or 0),
                        int(record.get("infos") or 0),
                        int(record.get("feedbacks") or 0),
                        int(record.get("locations") or 0),
                        int(record.get("messages") or 0),
                        record.get("lat"),
                        record.get("lon"),
                        str(record.get("address") or "")[:200],
                    ),
                )
                imported_users += 1

            for item in feedbacks:
                if not isinstance(item, dict):
                    continue
                text = str(item.get("text") or "")[:2000]
                if not text:
                    continue
                conn.execute(
                    self._sql(
                        """
                        INSERT INTO feedbacks (
                            user_id, username, name, category, text,
                            source, verified, created_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """
                    ),
                    (
                        str(item.get("user_id") or "") or None,
                        str(item.get("username") or "")[:120],
                        str(item.get("name") or "")[:120],
                        str(item.get("category") or "other")[:40],
                        text,
                        "legacy",
                        0,
                        str(item.get("created_at") or now),
                    ),
                )
                imported_feedbacks += 1

            if imported_users or imported_feedbacks:
                LOG.info(
                    "[db] Імпортовано зі stats.json: "
                    f"{imported_users} користувачів, "
                    f"{imported_feedbacks} відгуків",
                )

import config
from logging_config import get_logger

LOG = get_logger(__name__)
