# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Wine cellar (WC) controls, end to end on a catalogue with the hOn app's demo values.

No wine cellar of ours has ever been dumped with a `startProgram` catalogue, so the
catalogue here (`tests/fixtures/wc_testwc_demo`) is a minimal one written for these
tests, with the values of the hOn app's demo cellar (model `testWC`, apk2
decomp.txt:3235732): not a real appliance. It goes through
the real transport parser and the real engine loader, and every send through the real
senders down to the HTTP body, so each payload assertion reads what the cloud would
receive.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import copy
import json
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _golden import REPO, install_stubs  # noqa: E402

install_stubs()

from custom_components.addhon import switch  # noqa: E402
from custom_components.addhon.client.engine.appliance import HonAppliance  # noqa: E402
from custom_components.addhon.client.transport.api import HonApi  # noqa: E402
from custom_components.addhon.const import APPLIANCE_WC, DOMAIN  # noqa: E402

_FIXTURE = REPO / "tests" / "fixtures" / "wc_testwc_demo" / "catalog.json"
DEMO = json.loads(_FIXTURE.read_text(encoding="utf-8"))


class _Response:
    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body
        self.status = 200

    async def json(self, content_type: Any = None) -> dict[str, Any]:
        return copy.deepcopy(self._body)

    async def __aenter__(self) -> "_Response":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False


class _Connection:
    """The cloud boundary: only network I/O is a double, parsing stays real."""

    class _Device:
        @staticmethod
        def payload(mobile: bool = False) -> dict[str, Any]:
            return {"mobileOs": "android", "mobileId": "test"}

    def __init__(self, commands: dict[str, Any] | None = None) -> None:
        commands = copy.deepcopy(DEMO["commands"] if commands is None else commands)
        self._catalog = {"payload": {**commands, "resultCode": "0"}}
        self.post_calls: list[dict[str, Any]] = []
        self.device = self._Device()

    def get(self, url: str, **kwargs: Any) -> _Response:
        if url.endswith("/commands/v1/retrieve"):
            return _Response(self._catalog)
        if url.endswith("/history"):
            return _Response({"payload": {"history": []}})
        if url.endswith("/favourite"):
            return _Response({"payload": {"favourites": []}})
        raise AssertionError(f"Unexpected GET endpoint: {url}")

    def post(self, url: str, **kwargs: Any) -> _Response:
        self.post_calls.append(copy.deepcopy(kwargs["json"]))
        return _Response({"payload": {"resultCode": "0"}})


class _Coordinator:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.hass = None
        self.last_update_success = True
        self.last_exception = None

    async def async_refresh(self) -> None:
        pass

    async def async_request_refresh(self) -> None:
        pass


class _Hass:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    async def async_add_executor_job(self, func, *args):
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(func, *args).result(timeout=5)


class _Client:
    """The client's dedicated-loop bridge, both entry points real."""

    def run_command_sync(self, coroutine):
        return asyncio.run(coroutine)

    def dispatch_patch_sync(self, appliance, patch) -> bool:
        from custom_components.addhon.command_dispatch import CommandDispatcher

        return asyncio.run(CommandDispatcher().dispatch(appliance, patch))


class _Entry:
    entry_id = "wc-demo"
    options: dict[str, Any] = {}


class _Cellar:
    """One demo cellar, loaded as the integration loads it, with its platforms."""

    def __init__(self, connection: _Connection, appliance, coordinator, hass) -> None:
        self.connection = connection
        self.appliance = appliance
        self.coordinator = coordinator
        self.hass = hass

    @property
    def appliance_id(self) -> str:
        return self.appliance.unique_id

    @property
    def shadow(self) -> dict[str, Any]:
        return self.coordinator.data[self.appliance_id]["attributes"]

    async def entities(self, platform) -> list[Any]:
        added: list[Any] = []
        await platform.async_setup_entry(self.hass, _Entry(), added.extend)
        for entity in added:
            entity.hass = self.hass
        return [e for e in added if not getattr(e, "_addhon_account", False)]

    async def entity(self, platform, key: str):
        uid = f"{self.appliance_id}_{key}"
        return next(e for e in await self.entities(platform) if e._attr_unique_id == uid)


async def _cellar(
    attributes: dict[str, Any] | None = None,
    commands: dict[str, Any] | None = None,
) -> _Cellar:
    connection = _Connection(commands)
    appliance = HonAppliance(
        HonApi(connection),
        {
            "applianceTypeName": APPLIANCE_WC,
            "applianceModelId": "138",
            "macAddress": "AA:BB:CC:DD:EE:0C",
            "code": "34002558",
            "modelName": "testWC",
            "brand": "Haier",
        },
    )
    await appliance.load_commands()
    coordinator = _Coordinator(
        {
            appliance.unique_id: {
                "type": APPLIANCE_WC,
                "name": "Wine cellar",
                "model": "testWC",
                "attributes": {"available": True, **(attributes or {})},
                "appliance": appliance,
                "settings": {},
                "statistics": {},
            }
        }
    )
    hass = _Hass({DOMAIN: {_Entry.entry_id: {"coordinator": coordinator, "client": _Client()}}})
    coordinator.hass = hass
    return _Cellar(connection, appliance, coordinator, hass)


class DemoFixtureTest(unittest.TestCase):
    def test_the_fixture_is_the_shape_it_claims(self) -> None:
        # Anti-vacuity: every test below rests on two zones, three STANDARD programs
        # with disjoint ranges and IOT presets that share their prCode.
        start = DEMO["commands"]["startProgram"]
        self.assertEqual(
            [
                "PROGRAMS.WC.SPARKLING",
                "PROGRAMS.WC.WHITE",
                "PROGRAMS.WC.RED",
                "PROGRAMS.WC.IOT_WHISKY",
                "PROGRAMS.WC.IOT_ROSE",
            ],
            list(start),
        )
        settings = DEMO["commands"]["settings"]["setParameters"]["parameters"]
        self.assertEqual("0.1", settings["tempSel"]["incrementValue"])
        self.assertEqual("0.1", settings["tempSelZ2"]["incrementValue"])
        self.assertIn("NOT a real appliance", DEMO["_comment"])
        self.assertIn("decomp.txt line 3235732", DEMO["_comment"])


class WineCellarLightTest(unittest.IsolatedAsyncioTestCase):
    """The light sends `lightStatus` alone, on `settings`, as the app's body does."""

    async def test_a_light_toggle_carries_light_status_alone(self) -> None:
        cellar = await _cellar({"lightStatus": "0", "tempSel": "12", "tempSelZ2": "16"})
        light = await cellar.entity(switch, "light")
        await light.async_turn_on()
        body = cellar.connection.post_calls[-1]
        self.assertEqual("settings", body["commandName"])
        self.assertEqual({"lightStatus": "1"}, body["parameters"])
        self.assertNotIn("programName", body)
        self.assertEqual({}, body["ancillaryParameters"])

    async def test_the_full_group_would_have_restated_both_setpoints(self) -> None:
        # Anti-vacuity: the settings command the light lives in carries both zone
        # setpoints, which is what the whole-group send used to put back on the wire.
        cellar = await _cellar()
        settings = cellar.appliance.commands["settings"].parameters
        for name in ("tempSel", "tempSelZ2"):
            self.assertIn(name, settings, name)


if __name__ == "__main__":
    unittest.main()
