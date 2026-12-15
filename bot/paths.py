from __future__ import annotations

"""Шляхи до локальних файлів налаштувань бота."""
import config

HERE = config.PROJECT_ROOT
OVERRIDE_URL_FILE = HERE / "webapp_url.txt"  # створюється командою /seturl
URL_FILE = HERE / "tunnel_url.txt"
TOKEN_FILE = HERE / "bot_token.txt"  # не комітиться в git
