from __future__ import annotations

"""Відгуки користувачів."""
from .core import iso_now

class FeedbackMixin:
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
