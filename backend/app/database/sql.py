"""Helpers for building SQL safely.

All queries go through SQLAlchemy Core/ORM expressions, so user input is always sent to PostgreSQL as a
bound parameter (asyncpg prepared statements), never spliced into SQL text. ``text()`` is only used with
constant strings; ``tests/test_sql_safety.py`` enforces this. Identifiers chosen by users (such as a sort
field) must be mapped through a whitelist of columns.
"""

from __future__ import annotations

LIKE_ESCAPE = "\\"


def escape_like(term: str) -> str:
    """Escape LIKE/ILIKE wildcards so user text matches literally (use with ``escape=LIKE_ESCAPE``)."""
    return term.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2).replace("%", LIKE_ESCAPE + "%").replace("_", LIKE_ESCAPE + "_")


def contains_pattern(term: str) -> str:
    """A LIKE pattern matching ``term`` anywhere, with wildcards in ``term`` taken literally."""
    return f"%{escape_like(term.strip())}%"
