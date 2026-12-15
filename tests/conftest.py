"""Спільні фікстури для тестів без мережі та без реальної БД проєкту."""
from __future__ import annotations

from pathlib import Path

import pytest

from storage import Database


@pytest.fixture
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Відключити PostgreSQL і спрямувати всі шляхи у тимчасову папку."""
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "eda.db"))
    monkeypatch.setenv("STATS_FILE", str(tmp_path / "missing-stats.json"))
    return tmp_path


@pytest.fixture
def temp_db(isolated_env: Path) -> Database:
    """Свіжа SQLite-база зі схемою проєкту в ``tmp_path``."""
    return Database(sqlite_path=isolated_env / "test.db")
