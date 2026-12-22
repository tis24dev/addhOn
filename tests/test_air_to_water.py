# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Air-to-water heat pump (AW, #158): the readings, and nothing that writes.

The appliance is the reporter's HU102F20AHYA, through the real engine and the real
snapshot (`_aw`). Values of a second AW, seen on another unit, are quoted inline.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _aw  # noqa: E402
from tests.test_laundry_centre import (  # noqa: E402  (platform stubs and fakes)
    FakeEntry,
    RecordingHass,
    RefreshingCoordinator,
)

from custom_components.addhon import air_to_water  # noqa: E402
from custom_components.addhon.const import APPLIANCE_AW, DOMAIN, PLATFORMS  # noqa: E402

REPO = Path(__file__).resolve().parents[1]

SENSORS = {
    "zone1_water_temp": 26.0,
    "zone1_water_target": 65.0,
    "dhw_temp": 38.5,
    "dhw_target_temp": 50.0,
    "temp_outdoor": 1.3,
    "air_to_water_mode": "heat",
    "air_to_water_operation": "heat",
    "errors": "0",
}
MODES = ["auto", "auto_dhw", "cool", "cool_dhw", "dhw", "heat", "heat_dhw", "heat_pool",
         "pool"]
# key: (unit, device class, state class, options)
SENSOR_FORMS = {
    "zone1_water_temp": ("\u00b0C", "temperature", "measurement", None),
    "zone1_water_target": ("\u00b0C", "temperature", None, None),
    "dhw_temp": ("\u00b0C", "temperature", "measurement", None),
    "dhw_target_temp": ("\u00b0C", "temperature", None, None),
    "temp_outdoor": ("\u00b0C", "temperature", "measurement", None),
    "air_to_water_mode": (None, "enum", None, MODES),
    "air_to_water_operation": (None, "enum", None, ["cool", "heat", "stopped"]),
    "errors": (None, None, None, None),
}
BINARY_CLASSES = {
    "powered_on": None,
    "fast_dhw": None,
    "sterilization_running": "running",
    "eco_active": None,
    "turbo_active": None,
    "quiet_active": None,
    "vacation_active": None,
    "electric_heater_1": "running",
    "electric_heater_2": "running",
}
BINARIES = {
    "powered_on": True,
    "fast_dhw": False,
    "sterilization_running": False,
    "eco_active": False,
    "turbo_active": False,
    "quiet_active": False,
    "vacation_active": False,
    "electric_heater_1": False,
    "electric_heater_2": False,
}


class _Entry(FakeEntry):
    def async_on_unload(self, remove) -> None:
        """The water heater platform registers its boost watcher here."""


class _Coordinator(RefreshingCoordinator):
    def async_add_listener(self, update):
        return lambda: None


async def _build(platform_name: str, data: dict, options: dict | None) -> list:
    """What `async_setup_entry` of a platform creates for `data`, account entities out."""
    platform = importlib.import_module(f"custom_components.addhon.{platform_name}")
    coordinator = _Coordinator(data)
    hass = RecordingHass(
        {DOMAIN: {"entry-1": {"coordinator": coordinator, "client": object()}}}
    )
    added: list = []
    # The one part of any setup the harness cannot run (it needs voluptuous): the eco
    # service of the heat-pump water heater, which creates no entity.
    with mock.patch.object(platform, "_register_eco_schedule_service", create=True):
        await platform.async_setup_entry(hass, _Entry(options=options), added.extend)
    return [entity for entity in added if not getattr(entity, "_addhon_account", False)]


def _entities(platform: str, shadow: dict | None = None, options: dict | None = None) -> dict:
    """{unique_id suffix: entity} of one platform for the reporter's appliance."""
    app = _aw.appliance(shadow)
    data = _aw.snapshot(app)
    entities = asyncio.run(_build(platform, data, options))
    prefix = f"{app.unique_id}_"
    return {entity._attr_unique_id.removeprefix(prefix): entity for entity in entities}


class InventoryTest(unittest.TestCase):
    def test_the_whole_inventory_is_sensors_and_binary_sensors(self) -> None:
        # Every platform of the integration, the experimental option on and off: an AW
        # declares setpoints, modes and switches in its schema, and none may surface.
        for options in ({}, {"enable_experimental": True}):
            with self.subTest(options=options):
                built = {p: set(_entities(p, options=options)) for p in PLATFORMS}
                self.assertEqual(set(SENSORS), built.pop("sensor"))
                self.assertEqual(
                    set(BINARIES) | {"connectivity"}, built.pop("binary_sensor")
                )
                self.assertEqual({}, {p: ids for p, ids in built.items() if ids})

    def test_the_fixture_offers_what_a_control_would_be_built_on(self) -> None:
        # Anti-vacuity for the test above: the schema does declare the writes.
        app = _aw.appliance()
        self.assertEqual({"settings", "startProgram", "stopProgram"}, set(app.commands))
        self.assertLessEqual(
            {"tempSelZ1", "tempSelDhw", "machMode", "onOffStatus", "turboMode"},
            set(app.commands["settings"].parameters),
        )

    def test_a_key_absent_from_the_shadow_creates_no_entity(self) -> None:
        cases = (
            ("sensor", "tempDhw", "dhw_temp"),
            ("sensor", "tempOutdoor", "temp_outdoor"),
            ("sensor", "workingMode", "air_to_water_operation"),
            ("sensor", "errors", "errors"),
            ("binary_sensor", "fastDhwStatus", "fast_dhw"),
            ("binary_sensor", "iduElectricHeaterActState2", "electric_heater_2"),
        )
        for platform, attribute, key in cases:
            with self.subTest(attribute=attribute):
                self.assertNotIn(key, _entities(platform, {attribute: None}))

    def test_a_second_zone_creates_nothing(self) -> None:
        shadow = {"tempZ2": "35.0", "tempSelZ2": "30.0"}
        self.assertEqual(set(SENSORS), set(_entities("sensor", shadow)))


class ReadingsTest(unittest.TestCase):
    def test_the_reporters_values(self) -> None:
        self.assertEqual(
            SENSORS, {k: e.native_value for k, e in _entities("sensor").items()}
        )
        binaries = _entities("binary_sensor")
        self.assertEqual(BINARIES, {k: binaries[k].is_on for k in BINARIES})

    def test_every_sensor_declares_what_it_measures(self) -> None:
        found = {}
        for key, entity in _entities("sensor").items():
            row = entity.entity_description
            found[key] = (row.native_unit_of_measurement, row.device_class,
                          row.state_class, row.options)
        self.assertEqual(SENSOR_FORMS, found)

    def test_every_mode_the_reader_gives_is_among_the_options(self) -> None:
        # Home Assistant refuses the state of an enum sensor that is not one of them.
        self.assertEqual(MODES, sorted(air_to_water.MODES.values()))

    def test_every_binary_declares_its_class(self) -> None:
        entities = _entities("binary_sensor")
        self.assertEqual(
            BINARY_CLASSES,
            {k: entities[k].entity_description.device_class for k in BINARY_CLASSES},
        )

    def test_every_binary_follows_its_own_flag(self) -> None:
        flags = {
            "powered_on": "onOffStatus",
            "fast_dhw": "fastDhwStatus",
            "sterilization_running": "sterilizationModeStatus",
            "eco_active": "ecoModeStatus",
            "turbo_active": "turboModeStatus",
            "quiet_active": "quietModeStatus",
            "vacation_active": "holidayActState",
            "electric_heater_1": "iduElectricHeaterActState1",
            "electric_heater_2": "iduElectricHeaterActState2",
        }
        self.assertEqual(set(BINARIES), set(flags))
        off = {attribute: "0" for attribute in flags.values()}
        for key, attribute in flags.items():
            with self.subTest(key=key):
                entities = _entities("binary_sensor", {**off, attribute: "1"})
                self.assertEqual(
                    {key}, {k for k in BINARIES if entities[k].is_on is True}
                )

    def test_only_the_two_heaters_start_disabled(self) -> None:
        for platform in ("sensor", "binary_sensor"):
            for key, entity in _entities(platform).items():
                with self.subTest(key=key):
                    self.assertEqual(
                        key not in ("electric_heater_1", "electric_heater_2"),
                        entity.entity_description.entity_registry_enabled_default,
                    )

    def test_only_the_errors_are_diagnostic(self) -> None:
        for key, entity in _entities("sensor").items():
            with self.subTest(key=key):
                self.assertEqual(
                    "diagnostic" if key == "errors" else None,
                    entity.entity_description.entity_category,
                )

    def test_a_null_from_the_cloud_reads_as_unknown(self) -> None:
        # The engine hands a null over as "", which is neither off nor a temperature.
        shadow = dict.fromkeys(_aw.FIXTURE["shadow"], "")
        for key, entity in _entities("sensor", shadow).items():
            with self.subTest(key=key):
                self.assertIsNone(entity.native_value)
        for key, entity in _entities("binary_sensor", shadow).items():
            if key != "connectivity":
                with self.subTest(key=key):
                    self.assertIsNone(entity.is_on)


class CoverageTest(unittest.TestCase):
    """What the diagnostics file says addhOn does with an AW."""

    def _block(self) -> dict:
        from custom_components.addhon import diagnostics

        app = _aw.appliance()
        return diagnostics._appliance_block("id-1", _aw.snapshot(app)[app.unique_id])

    def test_only_what_no_entity_reads_is_unmapped(self) -> None:
        coverage = self._block()["coverage"]
        self.assertNotIn("registries_unavailable", coverage)
        self.assertEqual(
            ["enableMaintanceParameters", "sgType"], coverage["attributes_unmapped"]
        )
        # The universal remote-control reading, which this unit does not report.
        self.assertEqual(["remoteCtrValid"], coverage["attributes_expected_absent"])

    def test_the_settings_stay_unmapped_as_controls(self) -> None:
        # Read-only: the setpoints are read, and no entity writes them.
        coverage = self._block()["coverage"]
        self.assertLessEqual(
            {"tempSelZ1", "tempSelDhw", "machMode"},
            set(coverage["command_params_unmapped"]),
        )


class ReadersTest(unittest.TestCase):
    def test_modes_as_the_app_numbers_them(self) -> None:
        self.assertEqual(
            ["auto", "cool", "heat", "dhw", "pool", "heat_pool", "auto_dhw", "cool_dhw",
             "heat_dhw"],
            [air_to_water.mode_key(str(code)) for code in range(9)],
        )
        self.assertEqual(
            ["stopped", "cool", "heat"],
            [air_to_water.operation_key(str(code)) for code in range(3)],
        )

    def test_one_code_in_every_spelling(self) -> None:
        for raw in (2, 2.0, "2", " 2 "):
            with self.subTest(raw=raw):
                self.assertEqual("heat", air_to_water.mode_key(raw))
                self.assertEqual("heat", air_to_water.operation_key(raw))

    def test_a_code_outside_the_table_is_unknown(self) -> None:
        for raw in (None, "", "9", -1, 2.5, "heat", True):
            with self.subTest(raw=raw):
                self.assertIsNone(air_to_water.mode_key(raw))
                self.assertIsNone(air_to_water.flag(raw))
        self.assertIsNone(air_to_water.operation_key("3"))
        self.assertIsNone(air_to_water.flag("2"))

    def test_flags(self) -> None:
        for raw in (1, 1.0, "1"):
            self.assertIs(True, air_to_water.flag(raw))
        for raw in (0, 0.0, "0"):
            self.assertIs(False, air_to_water.flag(raw))

    def test_water_at_minus_thirty_or_below_is_unknown_for_now(self) -> None:
        # -30.0 is what a second AW reports for the water of both its zones.
        for raw in (-30, -30.0, "-30.0", -31.5):
            with self.subTest(raw=raw):
                self.assertIsNone(air_to_water.water_temperature(raw))
        self.assertEqual(-29.5, air_to_water.water_temperature(-29.5))
        self.assertEqual(0.0, air_to_water.water_temperature(0))
        self.assertEqual(83.0, air_to_water.water_temperature("83.0"))

    def test_a_water_reading_that_is_no_number_is_unknown(self) -> None:
        for raw in (None, "", "abc", "nan", "inf", True):
            with self.subTest(raw=raw):
                self.assertIsNone(air_to_water.water_temperature(raw))

    def test_the_rule_covers_the_four_water_readings_and_not_the_outdoor_one(self) -> None:
        names = ("tempZ1", "tempSelZ1", "tempDhw", "tempSelDhw", "tempOutdoor")
        entities = _entities("sensor", dict.fromkeys(names, "-30.0"))
        for key in ("zone1_water_temp", "zone1_water_target", "dhw_temp", "dhw_target_temp"):
            with self.subTest(key=key):
                self.assertIsNone(entities[key].native_value)
        self.assertEqual(-30.0, entities["temp_outdoor"].native_value)


class NamesTest(unittest.TestCase):
    def test_the_zone_readings_say_water(self) -> None:
        water = {
            "en": "water", "it": "acqua", "fr": "eau", "es": "agua", "pt": "água",
            "pt-BR": "água", "de": "wasser", "nl": "water", "pl": "wody",
        }
        for lang, word in water.items():
            path = REPO / f"custom_components/addhon/translations/{lang}.json"
            names = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]
            for key in ("zone1_water_temp", "zone1_water_target"):
                with self.subTest(lang=lang, key=key):
                    self.assertIn(word, names[key]["name"].lower())

    def test_the_type_code(self) -> None:
        self.assertEqual("AW", APPLIANCE_AW)


if __name__ == "__main__":
    unittest.main()
