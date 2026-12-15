from __future__ import annotations

"""Налаштування користувачів Mini App."""
from .core import iso_now

class SettingsMixin:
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
