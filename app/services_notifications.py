from __future__ import annotations

"""Фонова доставка відгуків адміністраторам."""
import threading
from urllib.parse import urlencode
import urllib.error
import urllib.request

import html as html_lib

from stats_store import parse_admin_ids

from logging_config import get_logger

from .auth import _bot_token
from .constants import FEEDBACK_CATEGORIES

LOG = get_logger(__name__)


def _deliver_admins(api_url: str, message: str, admins: set[int]) -> bool:
    delivered = False
    for admin_id in sorted(admins):
        body = urlencode(
            {
                "chat_id": admin_id,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            }
        ).encode("utf-8")
        request = urllib.request.Request(api_url, data=body, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=4) as response:
                if 200 <= response.status < 300:
                    delivered = True
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            LOG.warning(f"[feedback] Не вдалося повідомити {admin_id}: {exc}")
    if not delivered:
        LOG.info("[feedback] Повідомлення не доставлено жодному адміну")
    return delivered


def notify_admins(
    category: str,
    text: str,
    name: str,
    username: str,
    user_id: str,
    verified: bool = False,
) -> tuple[bool, str]:
    """Надіслати відгук адміністраторам через Telegram Bot API.

    Відправка йде у фоні, щоб HTTP-відповідь користувачу не блокувалася,
    якщо Telegram недоступний.
    """
    token = _bot_token()
    if not token:
        return False, "no_token"
    admins = parse_admin_ids()
    if not admins:
        return False, "no_admins"

    label = FEEDBACK_CATEGORIES.get(category, FEEDBACK_CATEGORIES["other"])
    who = name or "Невідомий"
    if username:
        who += f" (@{username})"
    if user_id:
        who += f" · id {user_id}"
    if verified:
        who += " · ✅ Telegram"
    message = (
        f"💬 <b>Новий відгук з Mini App</b> [{label}]\n"
        f"Від: {html_lib.escape(who)}\n\n"
        f"{html_lib.escape(text)}"
    )
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    threading.Thread(
        target=_deliver_admins,
        args=(api_url, message, admins),
        daemon=True,
        name="feedback-notify",
    ).start()
    return True, ""
