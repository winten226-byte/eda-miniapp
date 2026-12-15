from __future__ import annotations

"""Структурні константи та локалізовані тексти Telegram-бота."""
from pathlib import Path

# Старий код брав корінь проєкту як ``Path(__file__).parent``. Після виносу
# у пакет шлях потрібно підняти на один рівень, щоб assets/start.png лишався
# за тією ж адресою.
HERE = Path(__file__).resolve().parent.parent

FEEDBACK_PAGE_SIZE = 10


START_IMAGE_URL = ""


START_IMAGE = HERE / "assets" / "start.png"


FEEDBACK_CATEGORIES = {
    "idea": "💡 Ідея",
    "bug": "🐛 Несправність",
    "other": "✍️ Інше",
}


START_CAPTION = (
    "🛒 Знаходьте найвигідніші продукти у Сільпо, АТБ, Варус, "
    "Новус, Траш і Велмарт.\n\n"
    "Натисни «Відкрити», щоб запустити Mini App 👇"
)


INFO_TEXT = (
    "ℹ️ Інформація\n\n"
    "Бот порівнює ціни в українських супермаркетах.\n"
    "Натисніть «📍 Шукати біля мене» у Mini App — "
    "тоді для Сільпо візьмемо асортимент трьох найближчих відділень, "
    "а для АТБ, Варуса й Новуса — ціни й наявність у найближчому магазині.\n\n"
    "У Mini App чотири вкладки знизу:\n"
    "🔍 Пошук — пошук товару за назвою;\n"
    "🏷️ Акції — товари зі знижкою, з вибором категорії "
    "і магазинів;\n"
    "⭐ Обране — товари, за якими стежить бот; натисніть ♡ на картці, "
    "щоб додати товар і налаштувати сповіщення про зниження ціни;\n"
    "💬 Відгук — надішліть ідею або повідомте про несправність.\n\n"
    "Є сортування за ціною, ціною за кг/л та розміром знижки."
)


BTN = {
    "uk": {
        "open": "🚀 Відкрити",
        "leave_feedback": "💬 Залишити відгук",
        "info": "ℹ️ Інформація",
        "feedback": "💬 Відгук",
        "location": "📍 Моє місце",
        "cancel": "❌ Скасувати",
    },
    "ru": {
        "open": "🚀 Открыть",
        "leave_feedback": "💬 Оставить отзыв",
        "info": "ℹ️ Информация",
        "feedback": "💬 Отзыв",
        "location": "📍 Моё место",
        "cancel": "❌ Отменить",
    },
    "en": {
        "open": "🚀 Open",
        "leave_feedback": "💬 Leave feedback",
        "info": "ℹ️ Information",
        "feedback": "💬 Feedback",
        "location": "📍 My location",
        "cancel": "❌ Cancel",
    },
}


ALERTS_I18N = {
    "uk": {
        "title": "⭐ <b>Обране та сповіщення</b>",
        "on": "Сповіщення: <b>увімкнено</b>",
        "off": "Сповіщення: <b>вимкнено</b>",
        "count": "Товарів: <b>{count}</b>",
        "shop": "магазин",
        "product": "Товар",
        "target": ", ціль {price:.2f} грн",
        "percent": ", від {percent:.0f}%",
        "more": "… і ще {count}",
        "manage": "Керування: <code>/alerts on</code>, <code>/alerts off</code>, <code>/alerts clear</code>.",
        "add_hint": "Додавайте товари сердечком у вкладці «Обране» Mini App.",
        "modes": {"any": "будь-яке зниження", "target": "цільова ціна", "percent": "мінімальна знижка"},
    },
    "ru": {
        "title": "⭐ <b>Избранное и уведомления</b>",
        "on": "Уведомления: <b>включены</b>",
        "off": "Уведомления: <b>выключены</b>",
        "count": "Товаров: <b>{count}</b>",
        "shop": "магазин",
        "product": "Товар",
        "target": ", цель {price:.2f} грн",
        "percent": ", от {percent:.0f}%",
        "more": "… и ещё {count}",
        "manage": "Управление: <code>/alerts on</code>, <code>/alerts off</code>, <code>/alerts clear</code>.",
        "add_hint": "Добавляйте товары сердечком во вкладке «Избранное» Mini App.",
        "modes": {"any": "любое снижение", "target": "целевая цена", "percent": "минимальная скидка"},
    },
    "en": {
        "title": "⭐ <b>Favorites and alerts</b>",
        "on": "Alerts: <b>enabled</b>",
        "off": "Alerts: <b>disabled</b>",
        "count": "Products: <b>{count}</b>",
        "shop": "store",
        "product": "Product",
        "target": ", target {price:.2f} UAH",
        "percent": ", from {percent:.0f}%",
        "more": "… and {count} more",
        "manage": "Manage: <code>/alerts on</code>, <code>/alerts off</code>, <code>/alerts clear</code>.",
        "add_hint": "Add products with the heart icon in the Favorites tab of the Mini App.",
        "modes": {"any": "any price drop", "target": "target price", "percent": "minimum discount"},
    },
}
