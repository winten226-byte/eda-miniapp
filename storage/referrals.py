from __future__ import annotations

"""Реферальні посилання."""
import json

from .core import iso_now

class ReferralsMixin:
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
