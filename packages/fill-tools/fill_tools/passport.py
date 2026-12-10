"""Backwards-compatible shim. The record type now lives in :mod:`fill_tools.record`."""

from __future__ import annotations

from fill_tools.record import DROP, HISTORY, ROUTES, Passport, Record, compact  # noqa: F401
