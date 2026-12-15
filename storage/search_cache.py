from __future__ import annotations

"""Per-запитний кеш пошуку в спільній базі."""
from .core import iso_now

class SearchCacheMixin:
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
