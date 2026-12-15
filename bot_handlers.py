# -*- coding: utf-8 -*-
"""Обробники Telegram-бота: команди, відгуки та адмінська статистика.

Запуск і читання токена знаходяться у ``bot.py``.
"""
from __future__ import annotations

import asyncio
import html
import json
from pathlib import Path
from typing import Callable

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    User,
    WebAppInfo,
)

from price_finder import STORES, find_products, resolve_location
from query_normalize import normalize_query
from price_history import PriceHistory
from favorites import ALERT_LABELS, FavoriteStore
from stats_store import StatsStore

HERE = Path(__file__).resolve().parent
FEEDBACK_PAGE_SIZE = 10

# Якщо потрібна картинка за посиланням — вставте URL сюди.
# Інакше використовується локальний файл assets/start.png.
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


class Feedback(StatesGroup):
    """Стан очікування тексту відгуку."""

    text = State()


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


def _btn(lang: str, key: str) -> str:
    return BTN.get(lang, BTN["uk"]).get(key) or BTN["uk"][key]


def _btn_texts(key: str) -> list[str]:
    return [v[key] for v in BTN.values() if key in v]


def build_inline_kb(url: str, lang: str = "uk") -> InlineKeyboardMarkup:
    """Інлайн-кнопки під повідомленням із картинкою."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=_btn(lang, "open"), web_app=WebAppInfo(url=url))],
            [InlineKeyboardButton(text=_btn(lang, "leave_feedback"), callback_data="feedback")],
        ]
    )


def build_reply_kb(url: str = "", lang: str = "uk") -> ReplyKeyboardMarkup:
    """Постійні кнопки під полем вводу."""
    rows: list[list[KeyboardButton]] = [
        [KeyboardButton(text=_btn(lang, "info")), KeyboardButton(text=_btn(lang, "feedback"))],
        [KeyboardButton(text=_btn(lang, "location"), request_location=True)],
    ]
    if url:
        rows.append([KeyboardButton(text=_btn(lang, "open"), web_app=WebAppInfo(url=url))])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def build_cancel_kb(lang: str = "uk") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=_btn(lang, "cancel"))]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def user_label(user: User) -> str:
    username = getattr(user, "username", None)
    name = getattr(user, "full_name", None) or getattr(user, "first_name", None) or "Невідомий"
    return f"{name} (@{username})" if username else str(name)


def feedbacks_keyboard(page: int, total: int) -> InlineKeyboardMarkup:
    """Кнопки листування відгуків: page=1 — найновіші."""
    buttons: list[InlineKeyboardButton] = []
    if page > 1:
        buttons.append(
            InlineKeyboardButton(
                text="⬅️ Новіші", callback_data=f"fbpage:{page - 1}"
            )
        )
    if page * FEEDBACK_PAGE_SIZE < total:
        buttons.append(
            InlineKeyboardButton(
                text="Старіші ➡️", callback_data=f"fbpage:{page + 1}"
            )
        )
    return InlineKeyboardMarkup(inline_keyboard=[buttons] if buttons else [])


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


def register_handlers(
    dp: Dispatcher,
    *,
    get_url: Callable[[], str],
    save_url: Callable[[str], None],
    reset_url: Callable[[], None],
    stats: StatsStore,
    history: PriceHistory,
    favorites: FavoriteStore,
    bot: Bot,
) -> None:
    """Реєструє всі обробники. Викликається з ``bot.py``."""

    @dp.message(CommandStart())
    async def cmd_start(message: Message, state: FSMContext) -> None:
        url = get_url()
        uid = str(message.from_user.id) if message.from_user else ""
        await state.clear()
        stats.touch(message.from_user, "start")

        # Реферальне посилання: /start ref_<id>
        raw = (message.text or "").strip()
        parts = raw.split(maxsplit=1)
        payload = parts[1].strip() if len(parts) > 1 else ""
        referrer_id = ""
        if payload.lower().startswith("ref_"):
            referrer_id = payload[4:].strip()
        elif payload.lower().startswith("ref"):
            referrer_id = payload[3:].strip()
        if referrer_id.isdigit() and message.from_user:
            own_id = str(message.from_user.id)
            if referrer_id != own_id:
                recorded = stats.record_referral(referrer_id, own_id)
                if recorded:
                    try:
                        await bot.send_message(
                            int(referrer_id),
                            _lt(
                                referrer_id,
                                "referral_joined",
                                count=stats.referral_count(referrer_id),
                            ),
                            parse_mode="HTML",
                        )
                    except Exception:
                        pass

        # Реплай-клавіатуру показуємо окремим повідомленням — вона з'явиться завжди.
        await message.answer(
            _lt(uid, "start_reply"),
            reply_markup=build_reply_kb(url, _lang(uid)),
        )

        if not url:
            await message.answer(
                _lt(uid, "start_no_url"),
                parse_mode="HTML",
            )
            return

        photo: object = START_IMAGE_URL or (
            FSInputFile(START_IMAGE) if START_IMAGE.exists() else None
        )
        try:
            if photo:
                await message.answer_photo(
                    photo=photo,  # type: ignore[arg-type]
                    caption=_lt(uid, "start_caption"),
                    reply_markup=build_inline_kb(url, _lang(uid)),
                )
            else:
                await message.answer(_lt(uid, "start_caption"), reply_markup=build_inline_kb(url, _lang(uid)))
        except Exception as exc:  # noqa: BLE001 — кнопки мають залишитися без фото
            LOG.warning(f"[start] Не вдалося надіслати фото: {exc}")
            await message.answer(
                _lt(uid, "start_caption") + "\n\n" + _lt(uid, "photo_unavailable"),
                reply_markup=build_inline_kb(url, _lang(uid)),
            )

    @dp.message(Command("info"))
    @dp.message(F.text.in_(_btn_texts("info")))
    async def cmd_info(message: Message) -> None:
        stats.touch(message.from_user, "info")
        await message.answer(
            _lt(message.from_user.id, "info_text"),
            reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
        )

    @dp.message(Command("app"))
    @dp.message(F.text.in_(_btn_texts("open")))
    async def cmd_app(message: Message) -> None:
        uid = str(message.from_user.id)
        url = get_url()
        if not url:
            await message.answer(
                _lt(uid, "app_no_url"),
                reply_markup=build_reply_kb(lang=_lang(message.from_user.id)),
            )
            return
        stats.touch(message.from_user, "app")
        await message.answer(_lt(uid, "app_launch"), reply_markup=build_inline_kb(url, _lang(uid)))

    @dp.message(F.location)
    async def cmd_location(message: Message) -> None:
        location = message.location
        lat, lon = float(location.latitude), float(location.longitude)
        stats.set_location(message.from_user, lat, lon)
        try:
            # Пошук магазинів робить кілька мережевих запитів — не блокуємо бота.
            location = await asyncio.to_thread(resolve_location, lat, lon)
        except Exception as exc:  # noqa: BLE001 — гео збережено навіть без API магазинів
            LOG.warning(f"[location] Не вдалося визначити магазини: {exc}")
            location = {}

        text = _lt(message.from_user.id, "location_saved")
        url = get_url()
        markup = (
            build_inline_kb(url, _lang(message.from_user.id))
            if url
            else build_reply_kb(lang=_lang(message.from_user.id))
        )
        await message.answer(text, parse_mode="HTML", reply_markup=markup)

    @dp.message(Command("seturl"))
    async def cmd_seturl(message: Message) -> None:
        if stats.admin_ids and message.from_user.id not in stats.admin_ids:
            await message.answer("Ця команда доступна лише адміністраторам.")
            return
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip().startswith("https://"):
            await message.answer(
                "Вкажіть коректне HTTPS-посилання:\n"
                "<code>/seturl https://example.lhr.life</code>",
                parse_mode="HTML",
                reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
            )
            return
        new_url = parts[1].strip().rstrip("/")
        save_url(new_url)
        await message.answer(
            f"Посилання оновлено: <code>{html.escape(new_url)}</code>\n\n"
            "/seturl зберігає HTTPS-адресу Mini App у <code>webapp_url.txt</code> "
            "і перевизначає <code>WEBAPP_URL</code>, доки не виконаєте /reseturl.\n"
            "На безплатному Render цей файл зникне після перезапуску — "
            "для постійної зміни оновіть <code>WEBAPP_URL</code> у налаштуваннях сервісу.",
            parse_mode="HTML",
            reply_markup=build_inline_kb(new_url, _lang(message.from_user.id)),
        )

    @dp.message(Command("reseturl"))
    async def cmd_reseturl(message: Message) -> None:
        if stats.admin_ids and message.from_user.id not in stats.admin_ids:
            await message.answer("Ця команда доступна лише адміністраторам.")
            return
        reset_url()
        await message.answer(
            "Перевизначення знято. Знову використовується WEBAPP_URL "
            "або tunnel_url.txt.",
            reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
        )

    @dp.message(Command("stats"))
    async def cmd_stats(message: Message) -> None:
        if not stats.admin_ids:
            await message.answer(
                "Адміністраторів не налаштовано. Додайте змінну "
                "<code>ADMIN_IDS</code> з вашим Telegram ID.",
                parse_mode="HTML",
            )
            return
        if message.from_user.id not in stats.admin_ids:
            await message.answer("Ця команда доступна лише адміністраторам.")
            return
        await message.answer(
            format_summary(stats.summary()),
            parse_mode="HTML",
            reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
        )

    @dp.message(Command("history"))
    async def cmd_history(message: Message) -> None:
        if not stats.admin_ids or message.from_user.id not in stats.admin_ids:
            await message.answer("Ця команда доступна лише адміністраторам.")
            return
        overview = history.overview()
        if not overview or not overview.get("snapshots"):
            await message.answer(
                "Історія цін ще не збиралася. Перевірте HISTORY_ENABLED "
                "у worker'і бота.",
                reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
            )
            return
        await message.answer(
            format_history(overview),
            parse_mode="HTML",
            reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
        )

    LANG_NAMES = {"uk": "Українська", "ru": "Русский", "en": "English"}
    LANG_TEXTS = {
        "uk": {
            "alerts_save_failed": 'Не вдалося зберегти налаштування. Спробуйте пізніше.',
            "alerts_on": '🔔 Сповіщення про зниження ціни увімкнено.',
            "alerts_off": '🔕 Сповіщення про зниження ціни вимкнено.',
            "alerts_cleared": '🧹 Прибрано з обраного: <b>{removed}</b>.',
            "alerts_empty": '⭐ У вас ще немає обраного.\n\nВідкрийте Mini App, знайдіть товар і натисніть ♡ на картці — тоді бот повідомить, коли ціна знизиться.\n\nКоманди: <code>/alerts on</code>, <code>/alerts off</code>, <code>/alerts clear</code>.',
            "photo_unavailable": '(фото тимчасово недоступне)',
            "location_saved": '📍 Геолокацію збережено. Найближчі магазини враховано в Mini App.',
            "fallback_open": 'Натисніть «Відкрити», щоб запустити Mini App:',
            "fallback_seturl": 'Введіть /start або задайте посилання через /seturl.',
            "unsupported_language": 'Ця мова не підтримується.',
            "choose": "🌐 Оберіть мову бота:",
            "saved": "✅ Мову збережено: <b>{name}</b>",
            "start_caption": "🛒 Знаходьте найвигідніші продукти у Сільпо, АТБ, Варус, Новус, Траш і Велмарт.\n\nНатисни «Відкрити», щоб запустити Mini App 👇",
            "start_reply": "Користуйтеся кнопками нижче 👇",
            "start_no_url": "HTTPS-посилання для Mini App поки не знайдено.\nЗапустіть <code>python tunnel.py</code> або надішліть:\n<code>/seturl https://ваш-домен.lhr.life</code>",
            "info_text": "ℹ️ Інформація\n\nБот порівнює ціни в українських супермаркетах.\nНатисніть «📍 Шукати біля мене» у Mini App — тоді для Сільпо візьмемо асортимент трьох найближчих відділень, а для АТБ, Варуса й Новуса — ціни й наявність у найближчому магазині.\n\nУ Mini App чотири вкладки знизу:\n🔍 Пошук — пошук товару за назвою;\n🏷️ Акції — товари зі знижкою, з вибором категорії і магазинів;\n⭐ Обране — товари, за якими стежить бот; натисніть ♡ на картці, щоб додати товар і налаштувати сповіщення про зниження ціни;\n💬 Відгук — надішліть ідею або повідомте про несправність.\n\nЄ сортування за ціною, ціною за кг/л та розміром знижки.",
            "app_no_url": "Посилання ще не задано. Використовуйте /seturl <https://...>",
            "app_launch": "Запускайте Mini App:",
            "feedback_prompt": "💬 Напишіть ідею або повідомте про несправність.\nПросто надішліть текст — він потрапить адміністратору.",
            "feedback_prompt_short": "💬 Напишіть ідею або повідомте про несправність.",
            "feedback_cancel": "Скасовано.",
            "feedback_thanks": "Дякуємо! Ваш відгук збережено і надіслано адміністратору 🙌",
            "feedback_too_short": "Напишіть трохи більше тексту, будь ласка.",
            "feedback_short_try": "Відгук занадто короткий — спробуйте ще раз.",
            "feedback_thanks_webapp": "Дякуємо за відгук! Ми його обов'язково розглянемо 🙌",
            "invite_title": "🤝 <b>Запросіть друга</b>",
            "invite_body": "Надішліть це посилання — друг одразу відкриє бота:",
            "invite_count": "Ви вже запросили: <b>{count}</b>",
            "invite_error": "Не вдалося створити посилання. Спробуйте пізніше.",
            "share_btn": "📤 Поділитися посиланням",
            "share_text": "🛒 Дивись, який зручний бот: порівнює ціни в Сільпо, АТБ, Варус, Новус, Траш і Велмарт. Показує, де дешевше купити продукти.",
            "referral_joined": "🎉 За вашим посиланням приєднався новий користувач!\nВсього запрошень: <b>{count}</b>",
            "inline_hint_title": "Введіть назву товару",
            "inline_hint_desc": "Наприклад: молоко, яйця, банани",
            "inline_hint_msg": "🛒 Напишіть @{bot} і назву товару, щоб знайти де дешевше.",
            "inline_price": "{price:.2f} грн",
            "inline_was": "Було: {price:.2f} грн",
            "inline_unit": "Ціна за одиницю: {unit}",
            "inline_open_product": "Відкрити товар",
            "inline_open_bot": "Відкрити бота",
            "inline_empty_title": "Нічого не знайдено",
            "inline_empty_desc": "Спробуйте інший запит: {query}",
            "inline_empty_msg": "🔎 Не вдалося швидко знайти «{query}». Спробуйте відкрити бота: {link}"
        },
        "ru": {
            "alerts_save_failed": 'Не удалось сохранить настройки. Попробуйте позже.',
            "alerts_on": '🔔 Уведомления о снижении цены включены.',
            "alerts_off": '🔕 Уведомления о снижении цены выключены.',
            "alerts_cleared": '🧹 Удалено из избранного: <b>{removed}</b>.',
            "alerts_empty": '⭐ У вас пока нет избранного.\n\nОткройте Mini App, найдите товар и нажмите ♡ на карточке — тогда бот сообщит, когда цена снизится.\n\nКоманды: <code>/alerts on</code>, <code>/alerts off</code>, <code>/alerts clear</code>.',
            "photo_unavailable": '(фото временно недоступно)',
            "location_saved": '📍 Геолокация сохранена. Ближайшие магазины учтены в Mini App.',
            "fallback_open": 'Нажмите «Открыть», чтобы запустить Mini App:',
            "fallback_seturl": 'Введите /start или задайте ссылку через /seturl.',
            "unsupported_language": 'Этот язык не поддерживается.',
            "choose": "🌐 Выберите язык бота:",
            "saved": "✅ Язык сохранён: <b>{name}</b>",
            "start_caption": "🛒 Находите самые выгодные продукты в Сильпо, АТБ, Варус, Новус, Траш и Велмарт.\n\nНажмите «Открыть», чтобы запустить Mini App 👇",
            "start_reply": "Пользуйтесь кнопками ниже 👇",
            "start_no_url": "HTTPS-ссылка для Mini App пока не найдена.\nЗапустите <code>python tunnel.py</code> или отправьте:\n<code>/seturl https://ваш-домен.lhr.life</code>",
            "info_text": "ℹ️ Информация\n\nБот сравнивает цены в украинских супермаркетах.\nНажмите «📍 Искать рядом со мной» в Mini App — тогда для Сильпо возьмём ассортимент трёх ближайших отделений, а для АТБ, Варуса и Новуса — цены и наличие в ближайшем магазине.\n\nВ Mini App четыре вкладки снизу:\n🔍 Поиск — поиск товара по названию;\n🏷️ Акции — товары со скидкой, с выбором категории и магазинов;\n⭐ Избранное — товары, за которыми следит бот; нажмите ♡ на карточке, чтобы добавить товар и настроить уведомления о снижении цены;\n💬 Отзыв — отправьте идею или сообщите о неисправности.\n\nЕсть сортировка по цене, цене за кг/л и размеру скидки.",
            "app_no_url": "Ссылка ещё не задана. Используйте /seturl <https://...>",
            "app_launch": "Запускайте Mini App:",
            "feedback_prompt": "💬 Напишите идею или сообщите о неисправности.\nПросто отправьте текст — он попадёт администратору.",
            "feedback_prompt_short": "💬 Напишите идею или сообщите о неисправности.",
            "feedback_cancel": "Отменено.",
            "feedback_thanks": "Спасибо! Ваш отзыв сохранён и отправлен администратору 🙌",
            "feedback_too_short": "Напишите немного больше текста, пожалуйста.",
            "feedback_short_try": "Отзыв слишком короткий — попробуйте ещё раз.",
            "feedback_thanks_webapp": "Спасибо за отзыв! Мы его обязательно рассмотрим 🙌",
            "invite_title": "🤝 <b>Пригласите друга</b>",
            "invite_body": "Отправьте эту ссылку — друг сразу откроет бота:",
            "invite_count": "Вы уже пригласили: <b>{count}</b>",
            "invite_error": "Не удалось создать ссылку. Попробуйте позже.",
            "share_btn": "📤 Поделиться ссылкой",
            "share_text": "🛒 Смотри, какой удобный бот: сравнивает цены в Сильпо, АТБ, Варус, Новус, Траш и Велмарт. Показывает, где дешевле купить продукты.",
            "referral_joined": "🎉 По вашей ссылке присоединился новый пользователь!\nВсего приглашений: <b>{count}</b>",
            "inline_hint_title": "Введите название товара",
            "inline_hint_desc": "Например: молоко, яйца, бананы",
            "inline_hint_msg": "🛒 Напишите @{bot} и название товара, чтобы найти, где дешевле.",
            "inline_price": "{price:.2f} грн",
            "inline_was": "Было: {price:.2f} грн",
            "inline_unit": "Цена за единицу: {unit}",
            "inline_open_product": "Открыть товар",
            "inline_open_bot": "Открыть бота",
            "inline_empty_title": "Ничего не найдено",
            "inline_empty_desc": "Попробуйте другой запрос: {query}",
            "inline_empty_msg": "🔎 Не удалось быстро найти «{query}». Попробуйте открыть бота: {link}"
        },
        "en": {
            "alerts_save_failed": 'Could not save the settings. Please try again later.',
            "alerts_on": '🔔 Price-drop alerts enabled.',
            "alerts_off": '🔕 Price-drop alerts disabled.',
            "alerts_cleared": '🧹 Removed from favorites: <b>{removed}</b>.',
            "alerts_empty": '⭐ You have no favorites yet.\n\nOpen the Mini App, find a product and tap ♡ on its card — the bot will then notify you when the price drops.\n\nCommands: <code>/alerts on</code>, <code>/alerts off</code>, <code>/alerts clear</code>.',
            "photo_unavailable": '(photo temporarily unavailable)',
            "location_saved": '📍 Location saved. The nearest stores are now used in the Mini App.',
            "fallback_open": 'Tap “Open” to launch the Mini App:',
            "fallback_seturl": 'Send /start or set the link with /seturl.',
            "unsupported_language": 'This language is not supported.',
            "choose": "🌐 Choose bot language:",
            "saved": "✅ Language saved: <b>{name}</b>",
            "start_caption": "🛒 Find the best-value groceries at Silpo, ATB, Varus, Novus, Thrash and Velmart.\n\nTap “Open” to launch the Mini App 👇",
            "start_reply": "Use the buttons below 👇",
            "start_no_url": "No HTTPS link for the Mini App yet.\nRun <code>python tunnel.py</code> or send:\n<code>/seturl https://your-domain.lhr.life</code>",
            "info_text": "ℹ️ Information\n\nThe bot compares prices in Ukrainian supermarkets.\nTap “📍 Search near me” in the Mini App — Silpo will use the three nearest branches, while ATB, Varus and Novus will use the nearest store.\n\nThe Mini App has four tabs at the bottom:\n🔍 Search — find a product by name;\n🏷️ Deals — discounted items with category and store filters;\n⭐ Favorites — products the bot tracks; tap ♡ on a card to add a product and set a price-drop alert;\n💬 Feedback — send an idea or report a bug.\n\nYou can sort by price, price per kg/l and discount size.",
            "app_no_url": "The link is not set yet. Use /seturl <https://...>",
            "app_launch": "Launching the Mini App:",
            "feedback_prompt": "💬 Write an idea or report a bug.\nJust send the text — it will reach the administrator.",
            "feedback_prompt_short": "💬 Write an idea or report a bug.",
            "feedback_cancel": "Cancelled.",
            "feedback_thanks": "Thank you! Your feedback has been saved and sent to the administrator 🙌",
            "feedback_too_short": "Please write a little more text.",
            "feedback_short_try": "The feedback is too short — please try again.",
            "feedback_thanks_webapp": "Thank you for your feedback! We will review it 🙌",
            "invite_title": "🤝 <b>Invite a friend</b>",
            "invite_body": "Send this link — your friend will open the bot right away:",
            "invite_count": "You have invited: <b>{count}</b>",
            "invite_error": "Could not create the link. Please try again later.",
            "share_btn": "📤 Share link",
            "share_text": "🛒 Check out this handy bot: it compares prices in Silpo, ATB, Varus, Novus, Thrash and Velmart. It shows where groceries are cheaper.",
            "referral_joined": "🎉 A new user joined via your link!\nTotal invites: <b>{count}</b>",
            "inline_hint_title": "Enter a product name",
            "inline_hint_desc": "For example: milk, eggs, bananas",
            "inline_hint_msg": "🛒 Type @{bot} and a product name to find where it is cheaper.",
            "inline_price": "{price:.2f} UAH",
            "inline_was": "Was: {price:.2f} UAH",
            "inline_unit": "Price per unit: {unit}",
            "inline_open_product": "Open product",
            "inline_open_bot": "Open the bot",
            "inline_empty_title": "Nothing found",
            "inline_empty_desc": "Try another query: {query}",
            "inline_empty_msg": "🔎 Could not find “{query}” quickly. Try opening the bot: {link}"
        },
    }

    def _lang(user_id: str | int | None) -> str:
        if not user_id:
            return "uk"
        return stats.get_user_settings(str(user_id)).get("language", "uk")

    def _lt(user_id: str | int | None, key: str, **kwargs) -> str:
        lang = _lang(user_id)
        text = LANG_TEXTS.get(lang, LANG_TEXTS["uk"]).get(key) or LANG_TEXTS["uk"].get(key) or key
        if kwargs:
            try:
                return text.format(**kwargs)
            except Exception:
                return text
        return text

    @dp.message(Command("language"))
    @dp.message(Command("lang"))
    async def cmd_language(message: Message) -> None:
        uid = str(message.from_user.id)
        stats.touch(message.from_user, "language")
        current = _lang(uid)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=("✅ " if current == "uk" else "") + "Українська",
                        callback_data="lang:uk",
                    ),
                    InlineKeyboardButton(
                        text=("✅ " if current == "ru" else "") + "Русский",
                        callback_data="lang:ru",
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text=("✅ " if current == "en" else "") + "English",
                        callback_data="lang:en",
                    )
                ],
            ]
        )
        await message.answer(_lt(uid, "choose"), parse_mode="HTML", reply_markup=kb)

    @dp.callback_query(F.data.startswith("lang:"))
    async def cb_language(callback: CallbackQuery) -> None:
        uid = str(callback.from_user.id)
        lang = (callback.data or "").split(":", 1)[1].strip().lower()
        if lang not in LANG_NAMES:
            await callback.answer(_lt(uid, "unsupported_language"), show_alert=True)
            return
        stats.set_user_settings(uid, language=lang)
        await callback.answer(LANG_NAMES[lang])
        if callback.message:
            await callback.message.edit_text(
                _lt(uid, "saved", name=LANG_NAMES[lang]),
                parse_mode="HTML",
            )

    @dp.message(Command("invite"))
    @dp.message(Command("share"))
    async def cmd_invite(message: Message) -> None:
        stats.touch(message.from_user, "invite")
        me = await message.bot.get_me()
        username = (getattr(me, "username", None) or "").strip()
        uid = str(message.from_user.id)
        if not username:
            await message.answer(
                _lt(uid, "invite_error"),
                reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
            )
            return
        link = f"https://t.me/{username}?start=ref_{uid}"
        count = stats.referral_count(uid)
        share_text = _lt(uid, "share_text")
        from urllib.parse import quote

        share_url = (
            "https://t.me/share/url?url="
            + quote(link, safe="")
            + "&text="
            + quote(share_text, safe="")
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=_lt(uid, "share_btn"), url=share_url)],
            ]
        )
        await message.answer(
            f"{_lt(uid, 'invite_title')}\n\n"
            f"{_lt(uid, 'invite_body')}\n"
            f"<code>{html.escape(link)}</code>\n\n"
            f"{_lt(uid, 'invite_count', count=count)}",
            parse_mode="HTML",
            reply_markup=kb,
        )

    @dp.message(Command("alerts"))
    async def cmd_alerts(message: Message) -> None:
        user_id = str(message.from_user.id)
        parts = (message.text or "").split(maxsplit=1)
        sub = parts[1].strip().lower() if len(parts) > 1 else ""
        if sub in ("on", "off"):
            saved = favorites.set_enabled(user_id, sub == "on")
            if not saved:
                await message.answer(
                    _lt(message.from_user.id, "alerts_save_failed"),
                    reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
                )
                return
            await message.answer(
                _lt(message.from_user.id, "alerts_on" if sub == "on" else "alerts_off"),
                reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
            )
            return
        if sub in ("clear", "reset"):
            removed = favorites.clear(user_id)
            await message.answer(
                _lt(message.from_user.id, "alerts_cleared", removed=removed),
                parse_mode="HTML",
                reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
            )
            return
        items = favorites.list(user_id)
        if not items:
            await message.answer(
                _lt(message.from_user.id, "alerts_empty"),
                parse_mode="HTML",
                reply_markup=build_inline_kb(get_url(), _lang(message.from_user.id))
                if get_url()
                else build_reply_kb(lang=_lang(message.from_user.id)),
            )
            return
        await message.answer(
            format_alerts(items, favorites.enabled(user_id), _lang(user_id)),
            parse_mode="HTML",
            reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
        )

    @dp.message(Command("feedbacks"))
    async def cmd_feedbacks(message: Message) -> None:
        if not stats.admin_ids or message.from_user.id not in stats.admin_ids:
            await message.answer("Ця команда доступна лише адміністраторам.")
            return
        parts = (message.text or "").split(maxsplit=1)
        page = 1
        if len(parts) > 1 and parts[1].strip().isdigit():
            page = max(1, int(parts[1].strip()))
        total = stats.feedback_total()
        if not total:
            await message.answer("Відгуків поки немає.")
            return
        items = stats.recent_feedbacks(FEEDBACK_PAGE_SIZE, page)
        if not items:
            await message.answer("Такої сторінки немає.")
            return
        await message.answer(
            format_feedbacks(items, page, total),
            parse_mode="HTML",
            reply_markup=feedbacks_keyboard(page, total),
        )

    @dp.callback_query(F.data.startswith("fbpage:"))
    async def feedbacks_page(callback: CallbackQuery) -> None:
        if not stats.admin_ids or callback.from_user.id not in stats.admin_ids:
            await callback.answer("Тільки для адміністраторів.", show_alert=True)
            return
        try:
            page = max(1, int((callback.data or "").split(":", 1)[1]))
        except (IndexError, ValueError):
            page = 1
        total = stats.feedback_total()
        items = stats.recent_feedbacks(FEEDBACK_PAGE_SIZE, page)
        if not items:
            await callback.answer("Такої сторінки немає.", show_alert=True)
            return
        await callback.answer()
        text = format_feedbacks(items, page, total)
        markup = feedbacks_keyboard(page, total)
        if callback.message:
            try:
                await callback.message.edit_text(
                    text, parse_mode="HTML", reply_markup=markup
                )
                return
            except Exception as exc:  # noqa: BLE001 — старі повідомлення не редагуються
                LOG.warning(f"[feedbacks] Не вдалося змінити повідомлення: {exc}")
            await callback.message.answer(text, parse_mode="HTML", reply_markup=markup)

    @dp.message(Command("feedback"))
    @dp.message(F.text.in_(_btn_texts("feedback")))
    async def feedback_start(message: Message, state: FSMContext) -> None:
        await state.set_state(Feedback.text)
        await message.answer(
            _lt(message.from_user.id, "feedback_prompt"),
            reply_markup=build_cancel_kb(_lang(message.from_user.id)),
        )

    @dp.callback_query(F.data == "feedback")
    async def feedback_callback(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.set_state(Feedback.text)
        if callback.message:
            await callback.message.answer(
                _lt(callback.from_user.id, "feedback_prompt_short"),
                reply_markup=build_cancel_kb(_lang(callback.from_user.id)),
            )

    @dp.message(Command("cancel"))
    @dp.message(F.text.in_(_btn_texts("cancel")))
    async def cmd_cancel(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer(
            _lt(message.from_user.id, "feedback_cancel"),
            reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
        )

    @dp.message(Feedback.text)
    async def process_feedback(message: Message, state: FSMContext) -> None:
        text = (message.text or "").strip()
        if len(text) < 3:
            await message.answer(_lt(message.from_user.id, "feedback_too_short"))
            return
        text = text[:2000]
        await save_feedback(message.from_user, "other", text, stats, bot)
        await state.clear()
        await message.answer(
            _lt(message.from_user.id, "feedback_thanks"),
            reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
        )

    @dp.message(F.web_app_data)
    async def handle_web_app_data(message: Message) -> None:
        raw = message.web_app_data.data
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}

        kind = payload.get("type")
        if kind == "open":
            stats.touch(message.from_user, "webapp")
            return
        if kind != "feedback":
            return

        text = str(payload.get("text") or "").strip()[:2000]
        if len(text) < 3:
            await message.answer(_lt(message.from_user.id, "feedback_short_try"))
            return
        category = str(payload.get("category") or "other")
        if category not in FEEDBACK_CATEGORIES:
            category = "other"
        # sendData доступний лише коли застосунок відкрито з бота —
        # тому це також підтвердження відкриття Mini App.
        stats.touch(message.from_user, "webapp")
        await save_feedback(message.from_user, category, text, stats, bot)
        await message.answer(
            _lt(message.from_user.id, "feedback_thanks_webapp"),
            reply_markup=build_reply_kb(get_url(), _lang(message.from_user.id)),
        )

    @dp.inline_query()
    async def inline_search(query: InlineQuery) -> None:
        text = (query.query or "").strip()
        uid = query.from_user.id
        me = await bot.get_me()
        bot_username = (getattr(me, "username", None) or "").strip()
        bot_link = f"https://t.me/{bot_username}" if bot_username else "https://t.me/"

        if len(text) < 2:
            await query.answer(
                [
                    InlineQueryResultArticle(
                        id="hint",
                        title=_lt(uid, "inline_hint_title"),
                        description=_lt(uid, "inline_hint_desc"),
                        input_message_content=InputTextMessageContent(
                            message_text=_lt(
                                uid,
                                "inline_hint_msg",
                                bot=bot_username or "bot",
                            )
                        ),
                    )
                ],
                cache_time=30,
                is_personal=True,
            )
            return

        try:
            found, _errors = await asyncio.wait_for(
                asyncio.to_thread(find_products, text, list(STORES), 5),
                timeout=7,
            )
        except Exception:
            found = []

        try:
            normalized = normalize_query(text)
            if normalized and len(normalized) >= 2:
                stats.record_search_query(normalized)
        except Exception:  # noqa: BLE001 — аналітика не блокує інлайн-пошук
            pass

        results: list[InlineQueryResultArticle] = []
        for index, product in enumerate(found[:10], start=1):
            p = product.to_dict()
            name = str(p.get("name") or "")
            store = str(p.get("store") or "")
            price = float(p.get("price") or 0)
            unit = str(p.get("unit_label") or "")
            old_price = p.get("old_price")
            url = str(p.get("url") or bot_link)
            image = str(p.get("image") or "")
            note = str(p.get("price_note") or "")

            price_label = _lt(uid, "inline_price", price=price)
            title = f"{name} — {price_label}" if name else price_label
            desc_parts = [store, unit] if store or unit else []
            if old_price:
                try:
                    desc_parts.append(
                        _lt(uid, "inline_was", price=float(old_price))
                    )
                except (TypeError, ValueError):
                    pass
            if note:
                desc_parts.append(note)
            description = " · ".join(part for part in desc_parts if part)

            lines = [
                f"🛒 <b>{html.escape(name)}</b>",
                f"🏪 {html.escape(store)}",
                f"💰 <b>{html.escape(price_label)}</b>",
            ]
            if old_price:
                try:
                    lines.append(
                        _lt(uid, "inline_was", price=float(old_price))
                    )
                except (TypeError, ValueError):
                    pass
            if unit:
                lines.append(
                    _lt(uid, "inline_unit", unit=html.escape(unit))
                )
            if note:
                lines.append(f"ℹ️ {html.escape(note)}")
            lines.append("")
            lines.append(
                f'<a href="{html.escape(url, quote=True)}">'
                f'{_lt(uid, "inline_open_product")}</a>'
            )
            if bot_username:
                lines.append(
                    f'<a href="https://t.me/{html.escape(bot_username)}?start=app">'
                    f'{_lt(uid, "inline_open_bot")}</a>'
                )

            article = dict(
                id=f"p{index}_{hash((store, url, name)) & 0xFFFFFF}",
                title=title,
                description=description[:120],
                input_message_content=InputTextMessageContent(
                    message_text="\n".join(lines),
                    parse_mode="HTML",
                    disable_web_page_preview=False,
                ),
            )
            if image:
                article["thumbnail_url"] = image
            results.append(InlineQueryResultArticle(**article))

        if not results:
            results.append(
                InlineQueryResultArticle(
                    id="empty",
                    title=_lt(uid, "inline_empty_title"),
                    description=_lt(uid, "inline_empty_desc", query=text),
                    input_message_content=InputTextMessageContent(
                        message_text=_lt(
                            uid,
                            "inline_empty_msg",
                            query=html.escape(text),
                            link=bot_link,
                        ),
                        parse_mode="HTML",
                    ),
                )
            )

        await query.answer(results, cache_time=45, is_personal=True)

    @dp.message(F.text)
    async def fallback_text(message: Message, state: FSMContext) -> None:
        # Коли користувач пише відгук, звичайна відповідь не потрібна.
        if await state.get_state() == Feedback.text.state:
            return
        stats.touch(message.from_user, "message")
        url = get_url()
        if url:
            await message.answer(
                _lt(message.from_user.id, "fallback_open"),
                reply_markup=build_inline_kb(url, _lang(message.from_user.id)),
            )
        else:
            await message.answer(
                _lt(message.from_user.id, "fallback_seturl"),
                reply_markup=build_reply_kb(lang=_lang(message.from_user.id)),
            )


async def save_feedback(
    user: User,
    category: str,
    text: str,
    stats: StatsStore,
    bot: Bot,
) -> None:
    """Зберегти відгук і сповістити адміністраторів."""
    entry_id = stats.add_feedback(user, category, text)
    label = FEEDBACK_CATEGORIES.get(category, "✍️ Інше")
    if entry_id:
        title = f"💬 <b>Новий відгук #{entry_id}</b> [{label}]"
    else:
        title = f"💬 <b>Новий відгук</b> [{label}] (не збережено в БД)"
    notification = (
        f"{title}\n"
        f"Від: {html.escape(user_label(user))}\n\n"
        f"{html.escape(text)}"
    )
    for admin_id in stats.admin_ids:
        try:
            await bot.send_message(admin_id, notification, parse_mode="HTML")
        except Exception as exc:  # noqa: BLE001 — один адмін не блокує інших
            LOG.warning(f"[feedback] Не вдалося повідомити {admin_id}: {exc}")

from logging_config import get_logger

LOG = get_logger(__name__)
