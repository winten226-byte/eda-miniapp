from __future__ import annotations

"""Композиція ``Database`` з доменних міксінців.

Публічний API та SQL повністю збігаються зі старим ``storage.Database``.
"""
from .core import CoreStorage
from .favorites import FavoritesMixin
from .feedback import FeedbackMixin
from .history import HistoryMixin
from .legacy import LegacyMixin
from .referrals import ReferralsMixin
from .search_cache import SearchCacheMixin
from .settings import SettingsMixin
from .stats import StatsMixin
from .users import UsersMixin


class Database(
    CoreStorage,
    UsersMixin,
    StatsMixin,
    FeedbackMixin,
    HistoryMixin,
    FavoritesMixin,
    SettingsMixin,
    ReferralsMixin,
    SearchCacheMixin,
    LegacyMixin,
):
    """Єдине сховище даних бота та Mini App (SQLite/PostgreSQL)."""
