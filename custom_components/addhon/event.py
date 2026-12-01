# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Cycle events of washers and washer-dryers (laundry_events.py holds the rules).

One event entity per WM/WD. A reading that makes an event schedules it; the event
fires 10 s later only if the appliance still reads the same state then, and an
appliance that goes unavailable drops what is pending (owner's decisions of
2026-11-27 and 2026-12-01). The data: programme, phase, reason (program_finished
only) and the minutes since Home Assistant saw the cycle start.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .base_entity import HonBaseEntity, coordinator_data_map
from .const import APPLIANCE_WD, APPLIANCE_WM, DOMAIN, WM_ATTR_PROGRAM_PHASE, WM_ATTR_STATUS
from .laundry_events import EVENT_TYPES, CycleTracker, state_code

CONFIRM_SECONDS = 10


class _Pending:
    """One confirmation waiting: the reading that scheduled it and its cancel."""

    __slots__ = ("reading", "cancel")

    def __init__(self, reading: tuple[str, str]) -> None:
        self.reading = reading
        self.cancel: Callable[[], None] = lambda: None


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """One cycle event entity per washer and washer-dryer."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    coordinator = entry_data["coordinator"]
    client = entry_data.get("client")
    async_add_entities(
        HonLaundryCycleEvent(coordinator, appliance_id, client)
        for appliance_id, data in coordinator_data_map(coordinator).items()
        if isinstance(data, Mapping) and data.get("type") in (APPLIANCE_WM, APPLIANCE_WD)
    )


class HonLaundryCycleEvent(HonBaseEntity, EventEntity):
    """End of programme, care phase and end of cycle of one washer."""

    _attr_event_types = EVENT_TYPES
    _attr_translation_key = "laundry_cycle"
    _attr_icon = "mdi:washing-machine"

    def __init__(self, coordinator, appliance_id: str, client=None) -> None:
        super().__init__(coordinator, appliance_id, client)
        self._attr_unique_id = f"{appliance_id}_laundry_cycle"
        self._tracker = CycleTracker()
        # The confirmations waiting, each with the reading that scheduled it.
        self._pending: list[_Pending] = []

    def _reading(self) -> tuple[str, str]:
        return (
            state_code(self._get_attr(WM_ATTR_STATUS)),
            state_code(self._get_attr(WM_ATTR_PROGRAM_PHASE)),
        )

    def _handle_coordinator_update(self) -> None:
        if not self.available:
            self._drop_pending()
        else:
            reading = self._reading()
            # A new reading cancels what an earlier one scheduled: an event fires after
            # 10 s on the reading that made it, never on a later return to that reading.
            self._drop_pending(keep=reading)
            for name, data in self._tracker.observe(*reading, time.monotonic()):
                self._schedule(name, {**data, "program": self._get_attr("programName")}, reading)
        super()._handle_coordinator_update()

    def _schedule(self, name: str, data: dict, reading: tuple[str, str]) -> None:
        pending = _Pending(reading)

        async def _confirm(_now) -> None:
            # A coroutine: async_call_later runs it on the event loop. Gone from the
            # list, it was dropped after its timer went off: it fires nothing.
            if pending not in self._pending:
                return
            self._pending.remove(pending)
            if self.available and self._reading() == reading:
                self._trigger_event(name, data)
                self.async_write_ha_state()

        pending.cancel = async_call_later(self.hass, CONFIRM_SECONDS, _confirm)
        self._pending.append(pending)

    def _drop_pending(self, keep: tuple[str, str] | None = None) -> None:
        """Cancel the confirmations waiting, but those scheduled by the reading `keep`."""
        kept = []
        for pending in self._pending:
            if pending.reading == keep:
                kept.append(pending)
            else:
                pending.cancel()
        self._pending = kept

    async def async_will_remove_from_hass(self) -> None:
        self._drop_pending()
        await super().async_will_remove_from_hass()
