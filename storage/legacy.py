from __future__ import annotations

"""Одноразовий імпорт застарілого ``stats.json``."""
import json
from pathlib import Path

from .core import LOG, iso_now

class LegacyMixin:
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
