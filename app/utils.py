from __future__ import annotations

"""Чисті helper-функції Mini App."""
import socket

from price_finder import resolve_location

from logging_config import get_logger

LOG = get_logger(__name__)


def local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return ""
    finally:
        sock.close()


def esc(text) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def location_controls(location: dict | None) -> str:
    """Кнопка «Шукати біля мене» та приховані координати.

    Поля вводу адреси немає — єдина дія для вибору місця це геолокація.
    """
    loc = location or {}
    source = loc.get("source")
    active = source == "geo"
    # Координати передаємо далі лише тоді, коли вони справді від користувача.
    lat_value = loc.get("lat") if source in ("geo", "address") else ""
    lon_value = loc.get("lon") if source in ("geo", "address") else ""
    address_value = (loc.get("address") or "") if source == "address" else ""
    button_class = "near-btn is-active" if active else "near-btn"
    label = "Шукаємо біля вас" if active else "Шукати біля мене"
    label_key = "near_active" if active else "near_idle"
    icon = "🟢" if active else "📍"
    return f"""
      <div class="near-row">
        <button class="{button_class}" type="button" id="near-btn">
          <span class="near-ico">{icon}</span>
          <span class="near-text" data-i18n="{label_key}">{label}</span>
          <span class="near-spinner" aria-hidden="true"></span>
        </button>
        <input type="hidden" name="address" value="{esc(address_value)}">
        <input type="hidden" class="loc-lat" name="lat" value="{esc(lat_value)}">
        <input type="hidden" class="loc-lon" name="lon" value="{esc(lon_value)}">
      </div>
      <div class="location-status" role="status"></div>
    """


def read_location(params: dict) -> dict:
    """Безпечно визначити координати й найближче відділення."""
    lat = (params.get("lat") or [""])[0].strip()
    lon = (params.get("lon") or [""])[0].strip()
    address = (params.get("address") or [""])[0].strip()
    try:
        return resolve_location(lat, lon, address)
    except Exception as exc:  # noqa: BLE001 — пошук має працювати і без API відділень
        LOG.warning(f"[location] Не вдалося визначити відділення: {exc}")
        return {
            "lat": "",
            "lon": "",
            "address": address,
            "source": "center",
            "branch": None,
            "branches": [],
        }


def price_text(product: dict) -> str:
    if product.get("price_unit") == "кг":
        return f"{product['price']:.2f} <small data-i18n='cur_kg'>грн/кг</small>"
    return f"{product['price']:.2f} <small data-i18n='cur'>грн</small>"


def sparkline(points: list[dict] | None, width: float = 66, height: float = 22) -> str:
    """Компактний SVG-графік історії ціни без JavaScript."""
    values: list[float] = []
    for point in points or []:
        try:
            values.append(float(point.get("value")))
        except (TypeError, ValueError):
            continue
    if len(values) < 2:
        return ""
    pad = 2.5
    low, high = min(values), max(values)
    span = high - low
    step = (width - 2 * pad) / (len(values) - 1)
    coords: list[str] = []
    for index, value in enumerate(values):
        x = pad + index * step
        if span <= 0:
            y = height / 2
        else:
            y = height - pad - (height - 2 * pad) * ((value - low) / span)
        coords.append(f"{x:.1f},{y:.1f}")
    label = f"Динаміка ціни: від {low:.2f} до {high:.2f} грн"
    return (
        f"<svg class='spark' viewBox='0 0 {width:g} {height:g}' role='img' "
        f"aria-label='{esc(label)}'>"
        f"<polyline points='{' '.join(coords)}'/></svg>"
    )
