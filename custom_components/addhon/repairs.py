# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Repairs fix flows.

One today: the notice raised when the account's appliances change
(`__init__._start_inventory_watch`) reloads the entry from the Repairs page after a
confirmation (owner's decision of 2026-12-01, C2-2). Until then the user had to find
the Reload menu of the integration. A reload costs the setup's requests and the
choices parked in memory, so it stays the user's call: the flow only asks.
"""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, INVENTORY_ISSUE_PREFIX


class InventoryReloadFlow(RepairsFlow):
    """Confirm, then reload the entry whose account's appliances changed."""

    def __init__(self, entry_id: str) -> None:
        self._entry_id = entry_id

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            # Scheduled, not awaited: the flow ends now, the reload deletes the notice
            # again at setup (and Home Assistant deletes a fixed one itself).
            if self.hass.config_entries.async_get_entry(self._entry_id) is not None:
                self.hass.config_entries.async_schedule_reload(self._entry_id)
            return self.async_create_entry(data={})
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id)
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            # The counts the notice carries, for the same text as on the card.
            description_placeholders=issue.translation_placeholders if issue else None,
        )


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """The flow of a fixable notice of this integration."""
    if issue_id.startswith(INVENTORY_ISSUE_PREFIX):
        entry_id = (data or {}).get("entry_id") or issue_id.removeprefix(
            INVENTORY_ISSUE_PREFIX
        )
        return InventoryReloadFlow(str(entry_id))
    return ConfirmRepairFlow()
