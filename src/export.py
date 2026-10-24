"""Helpers for writing lead data to spreadsheets safely."""

from __future__ import annotations

from typing import Any

# Excel, LibreOffice and Google Sheets run cells that start with one of these characters
# as formulas. Channel names and pitches come from the public internet, so they are untrusted.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def neutralize_formula(value: Any) -> Any:
    """Prefix text that a spreadsheet would run as a formula with an apostrophe."""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def safe_export_frame(frame: Any) -> Any:
    """Return a copy of a pandas DataFrame with every text cell neutralised."""
    return frame.apply(lambda column: column.map(neutralize_formula))
