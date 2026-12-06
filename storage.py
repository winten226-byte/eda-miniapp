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
import os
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
        raw = (url if url is not None else os.getenv("DATABASE_URL", "")).strip()
        if raw.startswith("postgres://"):
            raw = "postgresql://" + raw[len("postgres://") :]
        self.url = raw
        self.is_postgres = raw.startswith(("postgresql://", "postgres://"))
        self.sqlite_path = Path(
            sqlite_path or os.getenv("SQLITE_PATH") or DEFAULT_SQLITE_PATH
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
            "CREATE INDEX IF NOT EXISTS idx_users_last_seen ON users(last_seen)",
            "CREATE INDEX IF NOT EXISTS idx_users_first_seen ON users(first_seen)",
            "CREATE INDEX IF NOT EXISTS idx_feedbacks_created ON feedbacks(created_at)",
            "CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at)",
            "CREATE INDEX IF NOT EXISTS idx_events_user ON events(user_id, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_snapshots_key_time ON price_snapshots(product_key, captured_at)",
            "CREATE INDEX IF NOT EXISTS idx_snapshots_captured ON price_snapshots(captured_at)",
        ]
        with self._lock, self._connect() as conn:
            for statement in statements:
                conn.execute(statement)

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

    # ---------- Міграція зі stats.json ----------

    def import_legacy(self, path: Path) -> None:
        """Імпортувати старий JSON один раз. Повторний запуск нічого не робить."""
        path = Path(path)
        if not path.exists():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            print(f"[db] Не вдалося прочитати {path}: {exc}", flush=True)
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
                print(
                    "[db] Імпортовано зі stats.json: "
                    f"{imported_users} користувачів, "
                    f"{imported_feedbacks} відгуків",
                    flush=True,
                )
