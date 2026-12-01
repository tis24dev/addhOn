# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The remote-control gate on a program START.

The appliance publishes `remoteCtrValid`: "1" while the user allows remote control on
its panel, "0" while they do not. The official app disables its start button when the
value is set and is not "1" (`isDisabledButton`, apk2 decomp.txt:1378806-1378850, fed
by ProgramCycleDetailsView @4279616-4279625) and leaves it enabled when the attribute
is absent. Here only an explicit "0" blocks, and only the start: options, pause, stop
and the hob power limit stay free.

The app's `isRcOn` (decomp.txt:1379118-1379244) also reports remote control off for a
dryer in its END_MODE phase, for a dishwasher at the end of a cycle with
`endOfCycleLock`, and when the attribute is absent. All three would WIDEN the block,
so they are not followed. Its unit prefix is followed: a Laundry Centre reads
`WMremoteCtrValid` / `TDremoteCtrValid`, one flag per unit.
"""
from __future__ import annotations

from collections.abc import Callable

from homeassistant.exceptions import HomeAssistantError

from .const import (
    APPLIANCE_DW,
    APPLIANCE_LC,
    APPLIANCE_OV,
    APPLIANCE_TD,
    APPLIANCE_WD,
    APPLIANCE_WM,
    DOMAIN,
)
from .hpwh import code

REMOTE_CONTROL_KEY = "remoteCtrValid"
# The microwave has no constant of its own: no entity is built for it yet.
_APPLIANCE_MW = "MW"

# The types whose program start honours the flag (user decision, 2026-12-01).
START_GATED_TYPES: frozenset[str] = frozenset(
    {
        APPLIANCE_WM,
        APPLIANCE_WD,
        APPLIANCE_TD,
        APPLIANCE_DW,
        APPLIANCE_OV,
        _APPLIANCE_MW,
        APPLIANCE_LC,
    }
)


def remote_control_key(unit: str | None = None) -> str:
    """The shadow key of the flag: unprefixed, or `<unit>remoteCtrValid` on an LC unit."""
    return f"{unit or ''}{REMOTE_CONTROL_KEY}"


def start_blocked(
    appliance_type: object,
    get: Callable[[str], object],
    unit: str | None = None,
) -> bool:
    """True when a program start must be refused: a gated type with the flag at "0".

    Absent, empty or any other value leaves the start free.
    """
    if appliance_type not in START_GATED_TYPES:
        return False
    return code(get(remote_control_key(unit))) == "0"


def raise_if_start_blocked(
    appliance_type: object,
    get: Callable[[str], object],
    unit: str | None = None,
) -> None:
    """Raise the localized refusal when `start_blocked` says so; nothing is sent."""
    if start_blocked(appliance_type, get, unit):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="remote_control_off"
        )
