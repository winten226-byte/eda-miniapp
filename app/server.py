from __future__ import annotations

"""Запуск HTTP-сервера та фоновий прогрів кешу."""
import argparse
import config
import random
import sys
import threading
import time
import webbrowser
from http.server import ThreadingHTTPServer

from price_finder import (
    STORES,
    find_products,
    normalize_query,
    resolve_location,
    search_cache_fresh,
)

from logging_config import get_logger

from .constants import DEFAULT_RESULT_LIMIT, HOST, PORT, WARMUP_QUERIES
from .routes import Handler
from .state import STORE, user_search_recent
from .utils import local_ip

LOG = get_logger(__name__)


def _prewarm_location() -> None:
    """Заздалегідь наповнює кеш відділень, щоб перший пошук був швидким.

    Холодне визначення локації тягне списки магазинів АТБ, Варусу, Новусу й
    Сільпо — разом це близько 10 секунд. Краще зробити це у фоні при старті,
    ніж змушувати першого користувача чекати.
    """
    try:
        resolve_location(None, None, "")
    except Exception as exc:  # noqa: BLE001 — прогрів не має ламати запуск сервера
        LOG.warning(f"[prewarm] Не вдалося прогріти геолокацію: {exc}")


def _warm_popular_searches() -> None:
    """Тихо прогріває кеш популярних запитів після старту.

    Спершу чекає 6–9 секунд, щоб сервер спокійно піднявся й встиг прогріти
    геолокацію. Далі послідовно по одному запиту з паузами 2–3 секунди;
    свіжі записи в денному кеші пропускаються.
    """
    time.sleep(random.uniform(6.0, 9.0))
    location: dict | None = None
    try:
        location = resolve_location(None, None, "")
    except Exception as exc:  # noqa: BLE001 — прогрів не має ламати запуск
        LOG.warning(f"[warmup] Не вдалося визначити локацію: {exc}")

    queries: list[str] = []
    try:
        queries.extend(
            str(row.get("query") or "")
            for row in STORE.top_search_queries(10)
        )
    except Exception as exc:  # noqa: BLE001
        LOG.warning(f"[warmup] Не вдалося прочитати топ запитів: {exc}")
    queries.extend(WARMUP_QUERIES)

    seen: set[str] = set()
    for raw in queries:
        normalized = normalize_query(raw)
        if not normalized or normalized in seen or len(normalized) < 2:
            continue
        seen.add(normalized)
        if search_cache_fresh(
            normalized,
            list(STORES),
            DEFAULT_RESULT_LIMIT,
            location=location,
        ):
            LOG.info(f"[warmup] {normalized!r}: свіжий кеш, пропускаю")
            continue
        # Якщо користувач щойно шукав — поступаємося йому мережевими слотами.
        waited = 0.0
        while user_search_recent() and waited < 30.0:
            time.sleep(3.0)
            waited += 3.0
        started = time.monotonic()
        try:
            found, _errors = find_products(
                normalized,
                list(STORES),
                DEFAULT_RESULT_LIMIT,
                location=location,
            )
            elapsed = time.monotonic() - started
            LOG.info(
                f"[warmup] {normalized!r}: {len(found)} товарів за {elapsed:.1f}s",
            )
        except Exception as exc:  # noqa: BLE001
            LOG.warning(f"[warmup] {normalized!r}: помилка {exc}")
        time.sleep(random.uniform(2.0, 3.0))


def main() -> None:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description="Сервер Mini App пошуку продуктів")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    raw_port = config.env_port()
    port = int(raw_port) if raw_port and raw_port.isdigit() else args.port
    on_render = bool(raw_port)

    server = ThreadingHTTPServer((args.host, port), Handler)
    url = f"http://localhost:{port}"
    LOG.info(f"Сервер запущено: {url}")
    threading.Thread(target=_prewarm_location, name="prewarm-location", daemon=True).start()
    threading.Thread(
        target=_warm_popular_searches, name="warmup-searches", daemon=True
    ).start()
    ip = local_ip()
    if ip and not on_render:
        LOG.info(f"Локальна IP-адреса: http://{ip}:{port}")
    if not args.no_browser and not on_render:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOG.info("\nЗупинено.")
    finally:
        server.server_close()
