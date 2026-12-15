from __future__ import annotations

"""Загальний шар Database: налаштування, підключення, схема й утиліти."""
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import config
from logging_config import get_logger

LOG = get_logger(__name__)

# ``Path(__file__).parent`` у старому root-модулі вказував на корінь проєкту.
HERE = config.PROJECT_ROOT
DEFAULT_SQLITE_PATH = HERE / "eda.db"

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


class CoreStorage:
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
