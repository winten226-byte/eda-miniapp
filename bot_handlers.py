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
    "Є сортування за ціною, ціною за кг/л та розміром знижки.\n"
    "Бейдж «знижка онлайн» означає ціну з каталогу: офлайн-акції "
    "у магазині можуть відрізнятися."
)


class Feedback(StatesGroup):
    """Стан очікування тексту відгуку."""

    text = State()


def build_inline_kb(url: str) -> InlineKeyboardMarkup:
    """Інлайн-кнопки під повідомленням із картинкою."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚀 Відкрити", web_app=WebAppInfo(url=url))],
            [InlineKeyboardButton(text="💬 Залишити відгук", callback_data="feedback")],
        ]
    )


def build_reply_kb(url: str = "") -> ReplyKeyboardMarkup:
    """Постійні кнопки під полем вводу."""
    rows: list[list[KeyboardButton]] = [
        [KeyboardButton(text="ℹ️ Інформація"), KeyboardButton(text="💬 Відгук")],
        [KeyboardButton(text="📍 Моє місце", request_location=True)],
    ]
    if url:
        rows.append([KeyboardButton(text="🚀 Відкрити", web_app=WebAppInfo(url=url))])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def build_cancel_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ Скасувати")]],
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


def format_alerts(items: list[dict], enabled: bool = True) -> str:
    """Список обраного для користувацької команди /alerts."""
    lines = [
        "⭐ <b>Обране та сповіщення</b>",
        "",
        f"Сповіщення: <b>{'увімкнено' if enabled else 'вимкнено'}</b>",
        f"Товарів: <b>{len(items)}</b>",
        "",
    ]
    for item in items[:20]:
        name = html.escape(str(item.get("name") or "Товар"))
        store = html.escape(str(item.get("store") or ""))
        price = float(item.get("price") or 0)
        mode_key = str(item.get("alert_mode") or "any")
        mode = ALERT_LABELS.get(mode_key, "будь-яке зниження")
        detail = ""
        if mode_key == "target" and item.get("target_price"):
            detail = f", ціль {float(item['target_price']):.2f} грн"
        elif mode_key == "percent" and item.get("alert_percent"):
            detail = f", від {float(item['alert_percent']):.0f}%"
        lines.append(f"• <b>{name}</b> — {store or 'магазин'}")
        lines.append(f"  {price:.2f} грн · {mode}{detail}")
    if len(items) > 20:
        lines.append(f"… і ще {len(items) - 20}")
    lines += [
        "",
        "Керування: <code>/alerts on</code>, <code>/alerts off</code>, "
        "<code>/alerts clear</code>.",
        "Додавайте товари сердечком у вкладці «Обране» Mini App.",
    ]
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
        await state.clear()
        stats.touch(message.from_user, "start")

        # ?????????? ?????????: /start ref_<id>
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
                            f"?? ?? ????? ?????????? ?????????? ????? ??????????!\n"
                            f"?????? ?????????: <b>{stats.referral_count(referrer_id)}</b>",
                            parse_mode="HTML",
                        )
                    except Exception:
                        pass

        # Реплай-клавіатуру показуємо окремим повідомленням — вона з'явиться завжди.
        await message.answer(
            "Користуйтеся кнопками нижче 👇",
            reply_markup=build_reply_kb(url),
        )

        if not url:
            await message.answer(
                "HTTPS-посилання для Mini App поки не знайдено.\n"
                "Запустіть <code>python tunnel.py</code> або надішліть:\n"
                "<code>/seturl https://ваш-домен.lhr.life</code>",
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
                    caption=START_CAPTION,
                    reply_markup=build_inline_kb(url),
                )
            else:
                await message.answer(START_CAPTION, reply_markup=build_inline_kb(url))
        except Exception as exc:  # noqa: BLE001 — кнопки мають залишитися без фото
            print(f"[start] Не вдалося надіслати фото: {exc}", flush=True)
            await message.answer(
                START_CAPTION + "\n\n(фото тимчасово недоступне)",
                reply_markup=build_inline_kb(url),
            )

    @dp.message(Command("info"))
    @dp.message(F.text == "ℹ️ Інформація")
    async def cmd_info(message: Message) -> None:
        stats.touch(message.from_user, "info")
        await message.answer(INFO_TEXT, reply_markup=build_reply_kb(get_url()))

    @dp.message(Command("app"))
    @dp.message(F.text == "🚀 Відкрити")
    async def cmd_app(message: Message) -> None:
        url = get_url()
        if not url:
            await message.answer(
                "Посилання ще не задано. Використовуйте /seturl <https://...>",
                reply_markup=build_reply_kb(),
            )
            return
        stats.touch(message.from_user, "app")
        await message.answer("Запускайте Mini App:", reply_markup=build_inline_kb(url))

    @dp.message(F.location)
    async def cmd_location(message: Message) -> None:
        location = message.location
        lat, lon = float(location.latitude), float(location.longitude)
        stats.set_location(message.from_user, lat, lon)
        try:
            # Пошук магазинів робить кілька мережевих запитів — не блокуємо бота.
            location = await asyncio.to_thread(resolve_location, lat, lon)
        except Exception as exc:  # noqa: BLE001 — гео збережено навіть без API магазинів
            print(f"[location] Не вдалося визначити магазини: {exc}", flush=True)
            location = {}

        def label(item: dict) -> str:
            parts = [
                str(item.get(key) or "")
                for key in ("name", "city", "address")
                if item.get(key)
            ]
            where = parts[0] if parts else ""
            for part in parts[1:]:
                if part not in where:
                    where = " ".join(filter(None, (where, part)))
            distance = item.get("distance_km")
            dist = f" · ~{distance} км" if distance is not None else ""
            return f"• <b>{html.escape(where or 'найближчий магазин')}</b>{dist}"

        lines: list[str] = []
        branches = location.get("branches") or []
        if not branches and location.get("branch"):
            branches = [location["branch"]]
        if branches:
            lines.append("<b>Сільпо:</b>")
            lines.extend(label(branch) for branch in branches)
        for key, title in (("atb", "АТБ"), ("varus", "Варус"), ("novus", "Новус")):
            shop = location.get(key)
            if shop:
                lines.append(f"<b>{title}:</b>")
                lines.append(label(shop))

        if lines:
            text = (
                "📍 Геолокацію збережено. Обрано найближчі магазини:\n"
                + "\n".join(lines)
                + "\n\nЦіни й асортимент беремо саме з цих магазинів.\n"
            )
        else:
            text = (
                "📍 Геолокацію збережено, але список найближчих магазинів "
                "тимчасово недоступний.\n\n"
            )
        text += (
            "Для Траш і Велмарт — ціни сайту без прив'язки до магазину.\n"
            "Знижки в боті — з онлайн-каталогів; офлайн-акції можуть відрізнятися."
        )
        url = get_url()
        markup = build_inline_kb(url) if url else build_reply_kb()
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
                reply_markup=build_reply_kb(get_url()),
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
            reply_markup=build_inline_kb(new_url),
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
            reply_markup=build_reply_kb(get_url()),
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
            reply_markup=build_reply_kb(get_url()),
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
                reply_markup=build_reply_kb(get_url()),
            )
            return
        await message.answer(
            format_history(overview),
            parse_mode="HTML",
            reply_markup=build_reply_kb(get_url()),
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
                "?? ??????? ???????? ?????????. ????????? ???????.",
                reply_markup=build_reply_kb(get_url()),
            )
            return
        link = f"https://t.me/{username}?start=ref_{uid}"
        count = stats.referral_count(uid)
        share_text = (
            "?? ??????, ???? ??????? ???: ???????? ???? ? ??????, ???, ?????, "
            "?????, ???? ? ???????. ???????, ?? ??????? ?????? ????????."
        )
        share_url = (
            "https://t.me/share/url?url="
            + html.escape(link, quote=True)
            + "&text="
            + html.escape(share_text, quote=True)
        )
        # Telegram share URL needs URL-encoding; build safely
        from urllib.parse import quote
        share_url = "https://t.me/share/url?url=" + quote(link, safe="") + "&text=" + quote(share_text, safe="")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="?? ?????????? ??????????", url=share_url)],
            ]
        )
        await message.answer(
            "?? <b>????????? ?????</b>\n\n"
            "????????? ?? ????????? ? ???? ?????? ??????? ????:\n"
            f"<code>{html.escape(link)}</code>\n\n"
            f"?? ??? ?????????: <b>{count}</b>",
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
                    "Не вдалося зберегти налаштування. Спробуйте пізніше.",
                    reply_markup=build_reply_kb(get_url()),
                )
                return
            await message.answer(
                "🔔 Сповіщення про зниження ціни увімкнено."
                if sub == "on"
                else "🔕 Сповіщення про зниження ціни вимкнено.",
                reply_markup=build_reply_kb(get_url()),
            )
            return
        if sub in ("clear", "reset"):
            removed = favorites.clear(user_id)
            await message.answer(
                f"Прибрано з обраного: <b>{removed}</b>.",
                parse_mode="HTML",
                reply_markup=build_reply_kb(get_url()),
            )
            return
        items = favorites.list(user_id)
        if not items:
            await message.answer(
                "⭐ У вас ще немає обраного.\n\n"
                "Відкрийте Mini App, знайдіть товар і натисніть ♡ на картці — "
                "тоді бот повідомить, коли ціна знизиться.\n\n"
                "Команди: <code>/alerts on</code>, <code>/alerts off</code>, "
                "<code>/alerts clear</code>.",
                parse_mode="HTML",
                reply_markup=build_inline_kb(get_url())
                if get_url()
                else build_reply_kb(),
            )
            return
        await message.answer(
            format_alerts(items, favorites.enabled(user_id)),
            parse_mode="HTML",
            reply_markup=build_reply_kb(get_url()),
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
                print(f"[feedbacks] Не вдалося змінити повідомлення: {exc}", flush=True)
            await callback.message.answer(text, parse_mode="HTML", reply_markup=markup)

    @dp.message(Command("feedback"))
    @dp.message(F.text == "💬 Відгук")
    async def feedback_start(message: Message, state: FSMContext) -> None:
        await state.set_state(Feedback.text)
        await message.answer(
            "💬 Напишіть ідею або повідомте про несправність.\n"
            "Просто надішліть текст — він потрапить адміністратору.",
            reply_markup=build_cancel_kb(),
        )

    @dp.callback_query(F.data == "feedback")
    async def feedback_callback(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.set_state(Feedback.text)
        if callback.message:
            await callback.message.answer(
                "💬 Напишіть ідею або повідомте про несправність.",
                reply_markup=build_cancel_kb(),
            )

    @dp.message(Command("cancel"))
    @dp.message(F.text == "❌ Скасувати")
    async def cmd_cancel(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("Скасовано.", reply_markup=build_reply_kb(get_url()))

    @dp.message(Feedback.text)
    async def process_feedback(message: Message, state: FSMContext) -> None:
        text = (message.text or "").strip()
        if len(text) < 3:
            await message.answer("Напишіть трохи більше тексту, будь ласка.")
            return
        text = text[:2000]
        await save_feedback(message.from_user, "other", text, stats, bot)
        await state.clear()
        await message.answer(
            "Дякуємо! Ваш відгук збережено і надіслано адміністратору 🙌",
            reply_markup=build_reply_kb(get_url()),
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
            await message.answer("Відгук занадто короткий — спробуйте ще раз.")
            return
        category = str(payload.get("category") or "other")
        if category not in FEEDBACK_CATEGORIES:
            category = "other"
        # sendData доступний лише коли застосунок відкрито з бота —
        # тому це також підтвердження відкриття Mini App.
        stats.touch(message.from_user, "webapp")
        await save_feedback(message.from_user, category, text, stats, bot)
        await message.answer(
            "Дякуємо за відгук! Ми його обов'язково розглянемо 🙌",
            reply_markup=build_reply_kb(get_url()),
        )

    @dp.inline_query()
    async def inline_search(query: InlineQuery) -> None:
        text = (query.query or "").strip()
        me = await bot.get_me()
        bot_username = (getattr(me, "username", None) or "").strip()
        bot_link = f"https://t.me/{bot_username}" if bot_username else "https://t.me/"

        if len(text) < 2:
            await query.answer(
                [
                    InlineQueryResultArticle(
                        id="hint",
                        title="??????? ????? ??????",
                        description="?????????: ??????, ????, ??????",
                        input_message_content=InputTextMessageContent(
                            message_text=(
                                "?? ???????? @"
                                + (bot_username or "bot")
                                + " ? ????? ??????, ??? ?????? ?? ???????."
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
                asyncio.to_thread(find_products, text, list(STORES), 5, None),
                timeout=7,
            )
        except Exception:
            found = []

        results: list[InlineQueryResultArticle] = []
        for index, product in enumerate(found[:10], start=1):
            p = product.to_dict()
            name = str(p.get("name") or "?????")
            store = str(p.get("store") or "")
            price = float(p.get("price") or 0)
            unit = str(p.get("unit_label") or "")
            old_price = p.get("old_price")
            url = str(p.get("url") or bot_link)
            image = str(p.get("image") or "")

            title = f"{name} ? {price:.2f} ???"
            desc_parts = [store]
            if unit:
                desc_parts.append(f"{price:.2f} ???/{unit}" if False else unit)
            if old_price:
                desc_parts.append(f"???? {float(old_price):.2f} ???")
            description = " ? ".join(part for part in desc_parts if part)

            lines = [
                f"?? <b>{html.escape(name)}</b>",
                f"?? {html.escape(store)}",
                f"?? <b>{price:.2f} ???</b>",
            ]
            if old_price:
                try:
                    lines.append(f"????: {float(old_price):.2f} ???")
                except (TypeError, ValueError):
                    pass
            if unit:
                lines.append(f"???? ?? ???????: {html.escape(str(unit))}")
            lines.append("")
            lines.append(f"<a href=\"{html.escape(url, quote=True)}\">???????? ?????</a>")
            if bot_username:
                lines.append(
                    f"<a href=\"https://t.me/{html.escape(bot_username)}?start=app\">???????? ????</a>"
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
                    title="?????? ?? ????????",
                    description=f"????????? ????? ?????: {text}",
                    input_message_content=InputTextMessageContent(
                        message_text=(
                            f"?? ?? ??????? ?????? ?????? ?{html.escape(text)}?. "
                            f"????????? ???????? ????: {bot_link}"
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
                "Натисніть «Відкрити», щоб запустити Mini App:",
                reply_markup=build_inline_kb(url),
            )
        else:
            await message.answer(
                "Введіть /start або задайте посилання через /seturl.",
                reply_markup=build_reply_kb(),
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
            print(f"[feedback] Не вдалося повідомити {admin_id}: {exc}", flush=True)
