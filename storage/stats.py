from __future__ import annotations

"""Зведена статистика."""
from datetime import timedelta

from .core import utcnow

class StatsMixin:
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
