# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Readings of the air-to-water heat pump (type AW, the app's ATW; issue #158).

Read-only: no control is built on any of this. The codes are the hOn app's own
(2.30.7, apk2 decomp.txt). Zone 2 and the energy statistics are not read here.

Pure module: no Home Assistant import.
"""
from __future__ import annotations

import math

from .hpwh import code

# `AtwMachMode` (decomp.txt:599217-599226), what the user selected.
MODES: dict[str, str] = {
    "0": "auto",
    "1": "cool",
    "2": "heat",
    "3": "dhw",
    "4": "pool",
    "5": "heat_pool",
    "6": "auto_dhw",
    "7": "cool_dhw",
    "8": "heat_dhw",
}
# `AtwWorkingMode` (decomp.txt:599227-599231), what the unit is doing.
OPERATIONS: dict[str, str] = {"0": "stopped", "1": "cool", "2": "heat"}

# PROVISIONAL. A second AW (not the reporter's) publishes exactly -30.0 as the water
# temperature of both its zones. What that value means is NOT known, and the hOn app
# has no rule for it: it would show -30. The water readings are unknown there until a
# dump settles it; the raw value stays visible in the diagnostics file. The outdoor
# temperature has no such rule, since -30 is a temperature it can have.
_WATER_UNKNOWN_AT = -30.0


def mode_key(raw: object) -> str | None:
    """`machMode` as its `MODES` key, None for a code the app does not have."""
    return MODES.get(code(raw) or "")


def operation_key(raw: object) -> str | None:
    """`workingMode` as its `OPERATIONS` key, None for a code the app does not have."""
    return OPERATIONS.get(code(raw) or "")


def flag(raw: object) -> bool | None:
    """A 0/1 status; anything else is unknown, not off."""
    return {"0": False, "1": True}.get(code(raw) or "")


def error_code(raw: object) -> str | None:
    """The `errors` register as text; the app only tells '00' from anything else."""
    return code(raw) or None


def water_temperature(raw: object) -> float | None:
    """A water temperature in degrees Celsius, under the provisional rule above."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= _WATER_UNKNOWN_AT:
        return None
    return value
