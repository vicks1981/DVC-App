"""Shared date arithmetic helpers for DVC booking windows and availability."""

from __future__ import annotations

import calendar
from datetime import date


def add_months(source_date: date, months: int) -> date:
    """Add N months to a date, clamping to the last valid day of the target month."""
    month = source_date.month - 1 + months
    year = source_date.year + month // 12
    month = month % 12 + 1
    max_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(source_date.day, max_day))


def subtract_months(source_date: date, months: int) -> date:
    """Subtract N months from a date, clamping to the last valid day of the target month."""
    month = source_date.month - 1 - months
    year = source_date.year + month // 12
    month = month % 12 + 1
    max_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(source_date.day, max_day))
