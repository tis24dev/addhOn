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

from custom_components.addhon import number, select, switch  # noqa: E402
from custom_components.addhon.client.engine.appliance import HonAppliance  # noqa: E402
from custom_components.addhon.client.transport.api import HonApi  # noqa: E402
from custom_components.addhon.const import APPLIANCE_WC, DOMAIN  # noqa: E402
from custom_components.addhon.program_labels import (  # noqa: E402
    COORDINATOR_ATTR,
    ProgramLabels,
)
from custom_components.addhon.wine_cellar import (  # noqa: E402
    WINE_LAST_PROGRAM_STORE,
    WINE_ZONES,
    WineProgram,
    current_program,
    program_for_target,
    whole_degrees,
    zone_programs,
)
from homeassistant.exceptions import HomeAssistantError  # noqa: E402

_FIXTURE = REPO / "tests" / "fixtures" / "wc_testwc_demo" / "catalog.json"
DEMO = json.loads(_FIXTURE.read_text(encoding="utf-8"))


def _without_programs(*names: str) -> dict[str, Any]:
    """The test catalogue with the named `startProgram` programmes taken out."""
    commands = copy.deepcopy(DEMO["commands"])
    for name in names:
        del commands["startProgram"][name]
    return commands


def _without_start_program() -> dict[str, Any]:
    """The test catalogue as a cellar with no programme catalogue would serve it."""
    return {
        name: body for name, body in DEMO["commands"].items() if name != "startProgram"
    }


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
        self.refuse = False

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
        return _Response({"payload": {"resultCode": "1" if self.refuse else "0"}})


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


class WholeDegreesTest(unittest.IsolatedAsyncioTestCase):
    """Read, step and write a zone in whole degrees, as the app does (decision E)."""

    def test_rounding_is_javascript_math_round(self) -> None:
        # The HWS77 values of discussion #62 and hon-revived's report, and the half
        # case where Python's round-half-even and the app's Math.round disagree.
        cases = {"7.8": 8, "16.1": 16, "17.2": 17, "8.5": 9, "7.5": 8, "-7.5": -7,
                 "12": 12, 12.0: 12, "": None, None: None, "abc": None, "nan": None}
        self.assertEqual(cases, {raw: whole_degrees(raw) for raw in cases})

    async def test_the_zone_reads_in_whole_degrees(self) -> None:
        cellar = await _cellar({"tempSel": "7.8", "tempSelZ2": "16.1"})
        zone1 = await cellar.entity(number, "target_temp")
        zone2 = await cellar.entity(number, "target_temp_zone2")
        self.assertEqual((8.0, 16.0), (zone1.native_value, zone2.native_value))

    async def test_the_step_is_one_degree_within_the_settings_bounds(self) -> None:
        cellar = await _cellar({"tempSel": "12", "tempSelZ2": "12"})
        for key in ("target_temp", "target_temp_zone2"):
            entity = await cellar.entity(number, key)
            self.assertEqual(
                (5.0, 20.0, 1.0),
                (entity.native_min_value, entity.native_max_value, entity.native_step),
                key,
            )

    async def test_a_fraction_goes_out_as_a_whole_degree(self) -> None:
        # On a cellar with no programme catalogue, through `settings` as before.
        cellar = await _cellar(
            {"tempSel": "12", "tempSelZ2": "12"}, commands=_without_start_program()
        )
        zone1 = await cellar.entity(number, "target_temp")
        await zone1.async_set_native_value(12.6)
        body = cellar.connection.post_calls[-1]
        self.assertEqual("settings", body["commandName"])
        self.assertEqual("13", body["parameters"]["tempSel"])


def _program(code: str, pr_code: str, low: int, high: int, special: bool) -> WineProgram:
    return WineProgram(
        code=code,
        name=f"PROGRAMS.WC.{code.upper()}",
        pr_code=pr_code,
        minimum=low,
        maximum=high,
        default=high,
        special=special,
    )


class ZoneProgramsTest(unittest.IsolatedAsyncioTestCase):
    """The programme model the app's `getWcPrograms` reads (decision B)."""

    async def test_the_demo_catalogue_reads_as_the_app_reads_it(self) -> None:
        cellar = await _cellar()
        for zone in WINE_ZONES[:2]:
            programs = zone_programs(cellar.appliance, zone)
            self.assertEqual(
                [
                    ("sparkling", "3", 5, 8, 8, False),
                    ("white", "2", 9, 12, 12, False),
                    ("red", "1", 13, 20, 16, False),
                    ("iot_whisky", "1", 17, 17, 17, True),
                    ("iot_rose", "3", 6, 6, 6, True),
                ],
                [
                    (p.code, p.pr_code, p.minimum, p.maximum, p.default, p.special)
                    for p in programs
                ],
                zone,
            )
        # The demo cellar has two zones: no programme declares a third pair.
        self.assertEqual([], zone_programs(cellar.appliance, WINE_ZONES[2]))

    def test_a_shared_code_names_the_standard_programme(self) -> None:
        # RED and WHISKY both run under prCode 1: the shadow cannot tell them
        # apart, and the app's own fallback names RED.
        whisky = _program("iot_whisky", "1", 17, 17, True)
        red = _program("red", "1", 13, 20, False)
        self.assertIs(red, current_program([whisky, red], "1"))
        self.assertIs(red, current_program([whisky, red], 1.0))
        self.assertIs(whisky, current_program([whisky], "1"))
        self.assertIsNone(current_program([whisky, red], "4"))
        self.assertIsNone(current_program([whisky, red], None))

    def test_a_preset_is_never_picked_for_a_target(self) -> None:
        whisky = _program("iot_whisky", "1", 17, 17, True)
        red = _program("red", "1", 13, 20, False)
        sparkling = _program("sparkling", "3", 5, 8, False)
        self.assertIs(red, program_for_target([whisky, red], sparkling, 17))
        self.assertIs(sparkling, program_for_target([whisky, red, sparkling], sparkling, 6))
        self.assertIs(whisky, program_for_target([whisky, red], whisky, 17))
        self.assertIsNone(program_for_target([whisky, sparkling], None, 17))


class ZoneSetpointTest(unittest.IsolatedAsyncioTestCase):
    """A zone setpoint starts a programme for the zone, as the app's body does."""

    async def test_a_target_inside_the_running_programme_keeps_it(self) -> None:
        cellar = await _cellar({"prCode": "2", "tempSel": "12", "prCodeZ2": "1"})
        zone1 = await cellar.entity(number, "target_temp")
        await zone1.async_set_native_value(10.0)
        body = cellar.connection.post_calls[-1]
        self.assertEqual("startProgram", body["commandName"])
        self.assertEqual("PROGRAMS.WC.WHITE", body["programName"])
        self.assertEqual({"prCode": "2", "tempSel": "10"}, body["parameters"])
        self.assertEqual({"programFamily": "[dashboard]"}, body["ancillaryParameters"])
        self.assertEqual("WC", body["applianceType"])

    async def test_a_target_outside_it_moves_to_the_first_standard_that_holds_it(
        self,
    ) -> None:
        cellar = await _cellar({"prCode": "2", "prCodeZ2": "3", "tempSelZ2": "8"})
        zone2 = await cellar.entity(number, "target_temp_zone2")
        await zone2.async_set_native_value(16.0)
        body = cellar.connection.post_calls[-1]
        self.assertEqual("PROGRAMS.WC.RED", body["programName"])
        # The zone's own pair and nothing of the other zone's.
        self.assertEqual({"prCodeZ2": "1", "tempSelZ2": "16"}, body["parameters"])
        self.assertEqual("PROGRAMS.WC.RED", cellar.appliance.commands["startProgram"].category)

    async def test_a_preset_sharing_the_code_does_not_take_the_target(self) -> None:
        # prCode 1 is RED and WHISKY; 17 is WHISKY's fixed value, and still it is
        # RED that carries it.
        cellar = await _cellar({"prCode": "1", "tempSel": "16"})
        zone1 = await cellar.entity(number, "target_temp")
        await zone1.async_set_native_value(17.0)
        body = cellar.connection.post_calls[-1]
        self.assertEqual("PROGRAMS.WC.RED", body["programName"])
        self.assertEqual({"prCode": "1", "tempSel": "17"}, body["parameters"])

    async def test_no_running_programme_picks_the_first_that_holds_it(self) -> None:
        cellar = await _cellar({"tempSel": "12"})
        zone1 = await cellar.entity(number, "target_temp")
        await zone1.async_set_native_value(6.4)
        body = cellar.connection.post_calls[-1]
        self.assertEqual("PROGRAMS.WC.SPARKLING", body["programName"])
        self.assertEqual({"prCode": "3", "tempSel": "6"}, body["parameters"])

    async def test_a_target_no_programme_accepts_is_refused_before_sending(self) -> None:
        # Without WHITE, 9..12 belongs to no programme of this zone.
        cellar = await _cellar(
            {"prCode": "3", "tempSel": "8"},
            commands=_without_programs("PROGRAMS.WC.WHITE"),
        )
        zone1 = await cellar.entity(number, "target_temp")
        with self.assertRaises(HomeAssistantError) as raised:
            await zone1.async_set_native_value(10.0)
        self.assertEqual("wine_temperature_no_program", raised.exception.translation_key)
        self.assertEqual(
            {"value": "10", "allowed": "5-8, 13-20"},
            raised.exception.translation_placeholders,
        )
        self.assertEqual([], cellar.connection.post_calls)

    async def test_a_cloud_refusal_is_reported_and_keeps_the_running_programme(
        self,
    ) -> None:
        cellar = await _cellar({"prCode": "3", "tempSel": "8"})
        before = cellar.appliance.commands["startProgram"].category
        cellar.connection.refuse = True
        zone1 = await cellar.entity(number, "target_temp")
        with self.assertRaises(HomeAssistantError) as raised:
            await zone1.async_set_native_value(16.0)
        self.assertEqual("command_rejected", raised.exception.translation_key)
        self.assertEqual(before, cellar.appliance.commands["startProgram"].category)

    async def test_a_cellar_without_programmes_keeps_the_settings_write(self) -> None:
        cellar = await _cellar(
            {"tempSel": "12", "tempSelZ2": "12"}, commands=_without_start_program()
        )
        zone2 = await cellar.entity(number, "target_temp_zone2")
        with self.assertLogs("custom_components.addhon.number", "DEBUG") as logs:
            await zone2.async_set_native_value(16.0)
        body = cellar.connection.post_calls[-1]
        self.assertEqual("settings", body["commandName"])
        self.assertEqual("16", body["parameters"]["tempSelZ2"])
        self.assertTrue(
            any("no startProgram programme for zone 2" in line for line in logs.output)
        )


_DEMO_CODES = [
    "sparkling",
    "white",
    "red",
    "iot_whisky",
    "iot_rose",
]


class ZoneProgramSelectTest(unittest.IsolatedAsyncioTestCase):
    """One programme select per zone, STANDARD and IOT together (decision 5)."""

    async def test_the_demo_cellar_gets_one_select_per_zone(self) -> None:
        cellar = await _cellar()
        selects = await cellar.entities(select)
        self.assertEqual(
            [f"{cellar.appliance_id}_wine_program", f"{cellar.appliance_id}_wine_program_zone2"],
            [e._attr_unique_id for e in selects],
        )
        for entity in selects:
            self.assertEqual(_DEMO_CODES, entity.options)

    async def test_a_cellar_without_programmes_gets_none(self) -> None:
        cellar = await _cellar(commands=_without_start_program())
        self.assertEqual([], await cellar.entities(select))

    async def test_the_state_is_the_zone_programme_from_the_shadow(self) -> None:
        cellar = await _cellar({"prCode": "2", "prCodeZ2": "1"})
        zone1 = await cellar.entity(select, "wine_program")
        zone2 = await cellar.entity(select, "wine_program_zone2")
        self.assertEqual(("white", "red"), (zone1.current_option, zone2.current_option))
        cellar.shadow.pop("prCode")
        self.assertIsNone(zone1.current_option)

    async def test_a_standard_programme_starts_at_its_default(self) -> None:
        cellar = await _cellar({"prCode": "3"})
        zone1 = await cellar.entity(select, "wine_program")
        await zone1.async_select_option("white")
        body = cellar.connection.post_calls[-1]
        self.assertEqual("startProgram", body["commandName"])
        self.assertEqual("PROGRAMS.WC.WHITE", body["programName"])
        self.assertEqual({"prCode": "2", "tempSel": "12"}, body["parameters"])
        self.assertEqual({"programFamily": "[dashboard]"}, body["ancillaryParameters"])

    async def test_a_preset_starts_at_its_fixed_temperature_on_its_zone_only(self) -> None:
        cellar = await _cellar({"prCodeZ2": "3"})
        zone2 = await cellar.entity(select, "wine_program_zone2")
        await zone2.async_select_option("iot_whisky")
        body = cellar.connection.post_calls[-1]
        self.assertEqual("PROGRAMS.WC.IOT_WHISKY", body["programName"])
        self.assertEqual({"prCodeZ2": "1", "tempSelZ2": "17"}, body["parameters"])
        self.assertEqual({"programFamily": "[download]"}, body["ancillaryParameters"])

    async def test_an_unknown_option_sends_nothing(self) -> None:
        cellar = await _cellar()
        zone1 = await cellar.entity(select, "wine_program")
        with self.assertRaises(HomeAssistantError) as raised:
            await zone1.async_select_option("rosso")
        self.assertEqual("program_not_found", raised.exception.translation_key)
        self.assertEqual([], cellar.connection.post_calls)

    async def test_options_carry_the_catalogue_names(self) -> None:
        # Named as the program select names programmes (`program_labels`, namespace
        # WC); a code the catalogue does not name keeps its code.
        cellar = await _cellar({"prCode": "1"})
        setattr(
            cellar.coordinator,
            COORDINATOR_ATTR,
            ProgramLabels({"WC": {"RED": "Red wines", "IOT_WHISKY": "Whisky"}}),
        )
        zone1 = await cellar.entity(select, "wine_program")
        self.assertEqual("Red wines", zone1.options[2])
        self.assertEqual("Whisky", zone1.options[3])
        self.assertEqual("sparkling", zone1.options[0])
        self.assertEqual("Red wines", zone1.current_option)
        await zone1.async_select_option("Whisky")
        body = cellar.connection.post_calls[-1]
        self.assertEqual("PROGRAMS.WC.IOT_WHISKY", body["programName"])



class LastSentProgramTest(unittest.IsolatedAsyncioTestCase):
    """The select shows the last programme sent from HA while the shadow keeps its code.

    As the app's `lastPrograms` (apk2 decomp.txt:2085310). `cellar.shadow` stands for
    the coordinator's view after each refresh; the test sets it the way the cloud
    would report the zone.
    """

    async def _whisky_on_zone2(self):
        cellar = await _cellar({"prCode": "2", "prCodeZ2": "3"})
        zone2 = await cellar.entity(select, "wine_program_zone2")
        await zone2.async_select_option("iot_whisky")
        return cellar, zone2

    async def test_a_preset_sent_from_ha_reads_as_that_preset(self) -> None:
        cellar, zone2 = await self._whisky_on_zone2()
        # The shadow has not caught up yet: the code's standard programme, and the
        # record waits.
        self.assertEqual("sparkling", zone2.current_option)
        cellar.shadow["prCodeZ2"] = "1"
        self.assertEqual("iot_whisky", zone2.current_option)
        self.assertEqual("iot_whisky", zone2.current_option)  # stable on re-read

    async def test_a_change_from_the_panel_goes_back_to_the_standard(self) -> None:
        cellar, zone2 = await self._whisky_on_zone2()
        cellar.shadow["prCodeZ2"] = "1"
        self.assertEqual("iot_whisky", zone2.current_option)
        cellar.shadow["prCodeZ2"] = "2"
        self.assertEqual("white", zone2.current_option)
        # Back to code 1 from the panel: the record is gone, so RED, not WHISKY.
        cellar.shadow["prCodeZ2"] = "1"
        self.assertEqual("red", zone2.current_option)

    async def test_the_record_is_per_zone(self) -> None:
        cellar, zone2 = await self._whisky_on_zone2()
        cellar.shadow["prCode"] = "1"
        cellar.shadow["prCodeZ2"] = "1"
        zone1 = await cellar.entity(select, "wine_program")
        self.assertEqual("red", zone1.current_option)
        self.assertEqual("iot_whisky", zone2.current_option)

    async def test_a_temperature_set_from_ha_is_recorded_too(self) -> None:
        cellar, zone2 = await self._whisky_on_zone2()
        cellar.shadow["prCodeZ2"] = "1"
        number_zone2 = await cellar.entity(number, "target_temp_zone2")
        await number_zone2.async_set_native_value(15.0)
        self.assertEqual("PROGRAMS.WC.RED", cellar.connection.post_calls[-1]["programName"])
        self.assertEqual("red", zone2.current_option)

    async def test_the_setpoint_keeps_the_preset_the_zone_shows(self) -> None:
        # WHISKY sent from HA and shown by the select: 17, its fixed value, goes out
        # with WHISKY, as the app's lastPrograms does, not with RED of the same code.
        cellar, zone2 = await self._whisky_on_zone2()
        cellar.shadow["prCodeZ2"] = "1"
        number_zone2 = await cellar.entity(number, "target_temp_zone2")
        await number_zone2.async_set_native_value(17.0)
        body = cellar.connection.post_calls[-1]
        self.assertEqual("PROGRAMS.WC.IOT_WHISKY", body["programName"])
        self.assertEqual({"prCodeZ2": "1", "tempSelZ2": "17"}, body["parameters"])
        self.assertEqual("iot_whisky", zone2.current_option)

    async def test_a_refused_send_is_not_recorded(self) -> None:
        cellar = await _cellar({"prCodeZ2": "1"})
        zone2 = await cellar.entity(select, "wine_program_zone2")
        cellar.connection.refuse = True
        with self.assertRaises(HomeAssistantError):
            await zone2.async_select_option("iot_whisky")
        self.assertEqual("red", zone2.current_option)

    async def test_a_restart_starts_from_the_shadow_alone(self) -> None:
        cellar, zone2 = await self._whisky_on_zone2()
        cellar.shadow["prCodeZ2"] = "1"
        self.assertEqual("iot_whisky", zone2.current_option)
        setattr(cellar.coordinator, WINE_LAST_PROGRAM_STORE, {})  # memory only
        self.assertEqual("red", zone2.current_option)


if __name__ == "__main__":
    unittest.main()
