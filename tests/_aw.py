# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The air-to-water heat pump (AW) of issue #158, built through the real engine.

The fixture is that report's dump turned back into what the cloud sends: the shadow
as text and the command schema. Shared by the entity tests and the diagnostics ones.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from _golden import install_stubs

install_stubs()

FIXTURE = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "aw_hu102f20ahya" / "appliance.json")
    .read_text(encoding="utf-8")
)
MAC = "aa-bb-cc-dd-ee-ff"


def run(coro):
    return asyncio.run(coro)


class CloudApi:
    """The cloud as the fixture recorded it; a send would be an error."""

    def __init__(self, shadow: dict) -> None:
        self._shadow = shadow

    async def load_commands(self, appliance):
        return json.loads(json.dumps(FIXTURE["commands"]))

    async def load_favourites(self, appliance):
        return []

    async def load_command_history(self, appliance):
        return []

    async def load_attributes(self, appliance):
        return {
            "shadow": {
                "parameters": {
                    name: {"parNewVal": value, "lastUpdate": "2026-12-05T13:05:23Z"}
                    for name, value in self._shadow.items()
                }
            },
            "lastConnEvent": {"category": "CONNECTED"},
        }

    async def load_statistics(self, appliance):
        return {}

    async def load_maintenance(self, appliance):
        return {}


def appliance(shadow: dict | None = None, info: dict | None = None, *, zone: int = 0,
              repository=None):
    """A real AW appliance, its shadow the fixture's with `shadow` laid over it.

    A None in `shadow` drops that key.
    """
    from custom_components.addhon.client import factory

    values = {**FIXTURE["shadow"], **(shadow or {})}
    values = {name: value for name, value in values.items() if value is not None}
    app = factory.create_appliance(
        CloudApi(values),
        {
            "applianceTypeName": "AW",
            "applianceModelId": 16000,
            "macAddress": MAC,
            "modelName": FIXTURE["model"],
            "brand": "haier",
            **(info or {}),
        },
        zone=zone,
        catalog_repository=repository,
    )
    run(app.load_commands())
    run(app.load_attributes())
    return app


def snapshot(app) -> dict:
    """The coordinator's data for `app`, as the client builds it."""
    from custom_components.addhon.hon_client import HonClient

    return {app.unique_id: HonClient._build_appliance_entry(app)}
