"""Compatibility import facade for the PostgreSQL repository.

Connection settings are validated at startup, not when importing tools or tests.
"""
USE_POSTGRES = True

from Database.supabasedb import *  # noqa: F403
