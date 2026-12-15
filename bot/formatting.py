from __future__ import annotations

"""Форматування відповідей бота (без зміни тексту повідомлень)."""
import html

from .constants import ALERTS_I18N, FEEDBACK_CATEGORIES

def user_label(user: User) -> str:
    username = getattr(user, "username", None)
    name = getattr(user, "full_name", None) or getattr(user, "first_name", None) or "Невідомий"
    return f"{name} (@{username})" if username else str(name)


def format_feedbacks(items: list[dict], page: int, total: int) -> str:
    lines = [
        f"💬 <b>Відгуки</b> · сторінка {page} · усього {total}",
        "",
    ]
    for item in items:
        label = FEEDBACK_CATEGORIES.get(item.get("category", ""), "✍️ Інше")
        who = html.escape(item.get("name") or "Невідомий")
        if item.get("username"):
            who += f" (@{html.escape(item['username'])})"
        if item.get("verified"):
            who += " ✅"
        text = html.escape(str(item.get("text", ""))[:300])
        lines.append(
            f"#{item.get('id')} [{label}] від {who}\n{text}\n"
            f"<i>{html.escape(str(item.get('created_at', ''))[:16])}</i>\n"
        )
    return "\n".join(lines)


def format_summary(summary: dict) -> str:
    """Форматувати статистику для адмінської команди /stats."""
    lines = [
        "📊 <b>Статистика бота</b>",
        "",
        f"👥 Користувачів всього: <b>{summary['total_users']}</b>",
        f"🆕 Нових за 24 год: <b>{summary['new_24h']}</b> · за 7 днів: <b>{summary['new_7d']}</b>",
        f"🟢 Активних за 24 год: <b>{summary['active_24h']}</b>",
        "",
        f"▶️ Запусків /start: <b>{summary['starts']}</b>",
        f"🚀 Відкриттів Mini App: <b>{summary['opens']}</b>",
        f"💬 Відгуків: <b>{summary['saved_feedbacks']}</b>",
    ]
    recent = summary["recent_users"]
    if recent:
        lines += ["", "Останні користувачі:"]
        for _uid, record in recent:
            name = html.escape(record.get("name") or "Невідомий")
            username = record.get("username") or ""
            who = f"{name} (@{html.escape(username)})" if username else name
            lines.append(
                f"• {who} — {record.get('events', 0)} дій, "
                f"останній раз {html.escape(str(record.get('last_seen', ''))[:16])}"
            )
    lines += [
        "",
        "Дані зберігаються у спільній базі (PostgreSQL або SQLite).",
        "Останні відгуки — командою /feedbacks.",
    ]
    return "\n".join(lines)


def format_history(overview: dict) -> str:
    """Огляд зібраної історії цін для адмінської команди /history."""
    snapshots = int(overview.get("snapshots") or 0)
    products = int(overview.get("products") or 0)
    stamp = str(overview.get("last_captured") or "").replace("T", " ")[:16]
    return "\n".join(
        [
            "📈 <b>Історія цін</b>",
            "",
            f"🧾 Знімків: <b>{snapshots}</b>",
            f"🛍️ Товарів: <b>{products}</b>",
            f"🕒 Останній збір: <b>{html.escape(stamp or '—')}</b>",
            "",
            "Фоновий збір запускає worker бота (HISTORY_ENABLED=1).",
            "Підказки «купувати зараз / зачекати» показуються у Mini App.",
        ]
    )


def format_alerts(items: list[dict], enabled: bool = True, lang: str = "uk") -> str:
    """Список обраного для користувацької команди /alerts."""
    t = ALERTS_I18N.get(lang, ALERTS_I18N["uk"])
    lines = [
        t["title"],
        "",
        t["on"] if enabled else t["off"],
        t["count"].format(count=len(items)),
        "",
    ]
    for item in items[:20]:
        name = html.escape(str(item.get("name") or t["product"]))
        store = html.escape(str(item.get("store") or ""))
        price = float(item.get("price") or 0)
        mode_key = str(item.get("alert_mode") or "any")
        mode = t["modes"].get(mode_key, t["modes"]["any"])
        detail = ""
        if mode_key == "target" and item.get("target_price"):
            detail = t["target"].format(price=float(item["target_price"]))
        elif mode_key == "percent" and item.get("alert_percent"):
            detail = t["percent"].format(percent=float(item["alert_percent"]))
        currency = "UAH" if lang == "en" else "грн"
        lines.append(f"• <b>{name}</b> — {store or t['shop']}")
        lines.append(f"  {price:.2f} {currency} · {mode}{detail}")
    if len(items) > 20:
        lines.append(t["more"].format(count=len(items) - 20))
    lines += ["", t["manage"], t["add_hint"]]
    return "\n".join(lines)
