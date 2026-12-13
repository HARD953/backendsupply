"""Garde-fou des commandes de démo : elles ne tournent que sur une base locale, jamais en production."""
from django.conf import settings
from django.db import connection


def is_local_database():
    """SQLite avec DEBUG, ou base temporaire des tests de Django (« test_… », SQLite ou PostgreSQL)."""
    db = connection.settings_dict
    if str(db["NAME"]).startswith("test_"):
        return True
    return settings.DEBUG and "sqlite" in db["ENGINE"]
