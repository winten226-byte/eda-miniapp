from __future__ import annotations

"""Користувачі та геолокація."""
from .core import iso_now

class UsersMixin:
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

    def get_user(self, user_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                self._sql("SELECT * FROM users WHERE user_id = ?"),
                (str(user_id),),
            ).fetchone()
        return dict(row) if row is not None else None
