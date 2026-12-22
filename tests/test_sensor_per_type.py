# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the per-appliance-type sensor refactor.

Covers the per-type SENSORS description table (AC/WM/WD/TD). TD gets
state/remaining/program/phase/dry_level/loading/delay/errors plus cycles (from
programsCounter, still no water/energy); WM/WD add program/phase/spin/temp/soil/
load/delay/errors on top of the consumption set (WD also dry_level); AC adds the
air-quality sensors (PM2.5/CO2/CH2O). Also covers the legacy registry cleanup of
the washer-only sensors that used to land on dryers.

Stdlib unittest with inline Home Assistant stubs (incl. a real dataclass
SensorEntityDescription so HonSensorEntityDescription can subclass it).
No real Home Assistant install required.
"""
from __future__ import annotations

import dataclasses
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _mod(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = types.ModuleType(name)
        sys.modules[name] = module
    return module


def _install_homeassistant_stubs() -> None:
    ha = _mod("homeassistant")

    config_entries = _mod("homeassistant.config_entries")
    config_entries.ConfigEntry = getattr(config_entries, "ConfigEntry", type("ConfigEntry", (), {}))

    core = _mod("homeassistant.core")
    core.HomeAssistant = getattr(core, "HomeAssistant", type("HomeAssistant", (), {}))

    exceptions = _mod("homeassistant.exceptions")
    base_err = getattr(exceptions, "HomeAssistantError", type("HomeAssistantError", (Exception,), {}))
    exceptions.HomeAssistantError = base_err
    exceptions.ConfigEntryNotReady = getattr(exceptions, "ConfigEntryNotReady", type("ConfigEntryNotReady", (base_err,), {}))
    exceptions.ConfigEntryAuthFailed = getattr(exceptions, "ConfigEntryAuthFailed", type("ConfigEntryAuthFailed", (base_err,), {}))

    helpers = _mod("homeassistant.helpers")
    entity = _mod("homeassistant.helpers.entity")
    entity.DeviceInfo = getattr(entity, "DeviceInfo", dict)
    device_registry = _mod("homeassistant.helpers.device_registry")
    device_registry.DeviceEntryType = getattr(
        device_registry, "DeviceEntryType", type("DeviceEntryType", (), {"SERVICE": "service"})
    )
    entity_platform = _mod("homeassistant.helpers.entity_platform")
    entity_platform.AddEntitiesCallback = getattr(entity_platform, "AddEntitiesCallback", object)

    update_coordinator = _mod("homeassistant.helpers.update_coordinator")

    class CoordinatorEntity:
        def __init__(self, coordinator) -> None:
            self.coordinator = coordinator
            self.hass = getattr(coordinator, "hass", None)

        @property
        def available(self) -> bool:
            return getattr(self.coordinator, "last_update_success", True)

        def async_write_ha_state(self) -> None:
            self.state_writes = getattr(self, "state_writes", 0) + 1

    update_coordinator.CoordinatorEntity = getattr(update_coordinator, "CoordinatorEntity", CoordinatorEntity)
    update_coordinator.DataUpdateCoordinator = getattr(update_coordinator, "DataUpdateCoordinator", type("DataUpdateCoordinator", (), {}))
    update_coordinator.UpdateFailed = getattr(update_coordinator, "UpdateFailed", type("UpdateFailed", (Exception,), {}))

    entity_registry = _mod("homeassistant.helpers.entity_registry")
    entity_registry.async_get = getattr(entity_registry, "async_get", lambda hass: None)
    entity_registry.async_entries_for_config_entry = getattr(
        entity_registry, "async_entries_for_config_entry", lambda registry, entry_id: []
    )

    # homeassistant.components.sensor: SensorEntityDescription must be a frozen
    # kw_only dataclass so HonSensorEntityDescription can extend it.
    components = _mod("homeassistant.components")
    sensor_mod = _mod("homeassistant.components.sensor")

    @dataclasses.dataclass(frozen=True, kw_only=True)
    class SensorEntityDescription:
        key: str
        name: str | None = None
        translation_key: str | None = None
        icon: str | None = None
        native_unit_of_measurement: str | None = None
        device_class: object | None = None
        state_class: object | None = None
        options: object | None = None

    class SensorEntity:
        pass

    class SensorDeviceClass:
        TEMPERATURE = "temperature"
        HUMIDITY = "humidity"
        ENERGY = "energy"
        WATER = "water"
        DURATION = "duration"
        PM25 = "pm25"
        PM10 = "pm10"
        CO2 = "carbon_dioxide"
        CO = "carbon_monoxide"
        AQI = "aqi"
        VOLATILE_ORGANIC_COMPOUNDS_PARTS = "volatile_organic_compounds_parts"
        WEIGHT = "weight"
        BATTERY = "battery"
        POWER = "power"
        ENUM = "enum"
        TIMESTAMP = "timestamp"

    class SensorStateClass:
        MEASUREMENT = "measurement"
        TOTAL = "total"
        TOTAL_INCREASING = "total_increasing"

    sensor_mod.SensorEntityDescription = getattr(sensor_mod, "SensorEntityDescription", SensorEntityDescription)
    sensor_mod.SensorEntity = getattr(sensor_mod, "SensorEntity", SensorEntity)
    sensor_mod.SensorDeviceClass = getattr(sensor_mod, "SensorDeviceClass", SensorDeviceClass)
    sensor_mod.SensorStateClass = getattr(sensor_mod, "SensorStateClass", SensorStateClass)

    const = _mod("homeassistant.const")

    class UnitOfEnergy:
        KILO_WATT_HOUR = "kWh"

    class UnitOfVolume:
        LITERS = "L"

    class UnitOfTime:
        MINUTES = "min"
        SECONDS = "s"

    class UnitOfTemperature:
        CELSIUS = "°C"

    class UnitOfMass:
        GRAMS = "g"
        KILOGRAMS = "kg"

    const.UnitOfEnergy = getattr(const, "UnitOfEnergy", UnitOfEnergy)
    const.UnitOfVolume = getattr(const, "UnitOfVolume", UnitOfVolume)
    const.UnitOfTime = getattr(const, "UnitOfTime", UnitOfTime)
    const.UnitOfTemperature = getattr(const, "UnitOfTemperature", UnitOfTemperature)
    const.UnitOfMass = getattr(const, "UnitOfMass", UnitOfMass)
    const.EntityCategory = getattr(
        const, "EntityCategory", type("EntityCategory", (), {"CONFIG": "config", "DIAGNOSTIC": "diagnostic"})
    )

    ha.config_entries = config_entries
    ha.core = core
    ha.exceptions = exceptions
    ha.helpers = helpers
    ha.components = components
    helpers.entity = entity
    helpers.entity_platform = entity_platform
    helpers.update_coordinator = update_coordinator
    helpers.entity_registry = entity_registry
    helpers.device_registry = device_registry
    components.sensor = sensor_mod


_install_homeassistant_stubs()


class FakeCoordinator:
    def __init__(self, data: dict) -> None:
        self.data = data
        self.hass = None
        self.last_update_success = True


class FakeHass:
    def __init__(self, data: dict | None = None) -> None:
        self.data = data or {}


class FakeEntry:
    def __init__(self, entry_id: str = "entry-1", options: dict | None = None) -> None:
        self.entry_id = entry_id
        # A real ConfigEntry always exposes options; the platforms read the
        # experimental gate off it.
        self.options = dict(options or {})


class PerTypeTableTest(unittest.TestCase):
    def _keys(self, app_type: str) -> list[str]:
        from custom_components.addhon.sensor import SENSORS

        return [d.key for d in SENSORS.get(app_type, ())]

    def test_ac_keys(self) -> None:
        self.assertEqual(
            self._keys("AC"),
            ["temp_indoor", "temp_outdoor", "humidity_indoor", "compressor_freq",
             "total_energy", "power", "pm25", "co2", "ch2o", "pm10", "voc", "co",
             "air_quality"],
        )

    def test_wm_keys(self) -> None:
        self.assertEqual(
            self._keys("WM"),
            ["state", "remaining_time", "program_name", "program_phase", "spin_speed",
             "wash_temperature", "dirty_level", "stain_type", "loading_percentage",
             "delay_time", "errors", "total_washes", "total_water", "total_energy",
             "current_energy", "current_water", "current_wash_cycle",
             "remaining_rinses", "detergent_level", "detergent_weight",
             "softener_weight", "liquid_detergent_dose", "powder_detergent_dose",
             "estimated_weight"],
        )

    def test_wd_is_wm_plus_dry_level(self) -> None:
        self.assertEqual(
            self._keys("WD"),
            ["state", "remaining_time", "program_name", "program_phase", "spin_speed",
             "wash_temperature", "dirty_level", "stain_type", "dry_level",
             "loading_percentage", "delay_time", "errors", "total_washes", "total_water",
             "total_energy", "current_energy", "current_water", "current_wash_cycle",
             "remaining_rinses", "detergent_level", "detergent_weight",
             "softener_weight", "liquid_detergent_dose", "powder_detergent_dose",
             "estimated_weight"],
        )

    def test_td_keys(self) -> None:
        self.assertEqual(
            self._keys("TD"),
            ["state", "remaining_time", "program_name", "program_phase", "dry_level",
             "delay_time", "errors", "temp_level", "total_washes"],
        )

    def test_td_has_no_water_or_energy(self) -> None:
        keys = set(self._keys("TD"))
        self.assertNotIn("total_water", keys)
        self.assertNotIn("current_water", keys)
        self.assertNotIn("total_energy", keys)
        self.assertNotIn("current_energy", keys)

    def test_td_cycles_read_programscounter(self) -> None:
        from custom_components.addhon.sensor import SENSORS

        td = {d.key: d for d in SENSORS["TD"]}
        self.assertEqual(td["total_washes"].attr_key, "programsCounter")

    def test_wm_cycles_read_totalwashcycle(self) -> None:
        from custom_components.addhon.sensor import SENSORS

        wm = {d.key: d for d in SENSORS["WM"]}
        self.assertEqual(wm["total_washes"].attr_key, "totalWashCycle")


class SensorBuildTest(unittest.IsolatedAsyncioTestCase):
    async def test_td_builds_only_expected_entities(self) -> None:
        from custom_components.addhon import sensor
        from custom_components.addhon.const import DOMAIN

        data = {
            "td-1": {
                "type": "TD",
                "name": "Dryer",
                "attributes": {"machMode": "1", "remainingTimeMM": 220, "programsCounter": 42},
                "settings": {},
            }
        }
        coordinator = FakeCoordinator(data)
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator, "client": None}}})
        added: list = []

        await sensor.async_setup_entry(hass, FakeEntry(), added.extend)
        # Ignore the account-level diagnostic sensors added once per entry.
        added = [e for e in added if not getattr(e, "_addhon_account", False)]

        self.assertEqual(
            {e._attr_unique_id for e in added},
            {"td-1_state", "td-1_remaining_time", "td-1_program_name",
             "td-1_program_phase", "td-1_dry_level",
             "td-1_delay_time", "td-1_errors", "td-1_temp_level", "td-1_total_washes"},
        )
        cycles = next(e for e in added if e._attr_unique_id == "td-1_total_washes")
        self.assertEqual(cycles.native_value, 42.0)  # reads programsCounter
        state = next(e for e in added if e._attr_unique_id == "td-1_state")
        self.assertEqual(state.native_value, "selection")  # WM_STATE_MAP["1"]

    async def test_td_cycles_can_read_programscounter_from_statistics(self) -> None:
        from custom_components.addhon import sensor
        from custom_components.addhon.const import DOMAIN

        data = {
            "td-1": {
                "type": "TD",
                "name": "Dryer",
                "attributes": {"machMode": "1", "remainingTimeMM": 220},
                "statistics": {"programsCounter": 27},
                "settings": {},
            }
        }
        coordinator = FakeCoordinator(data)
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator, "client": None}}})
        added: list = []

        await sensor.async_setup_entry(hass, FakeEntry(), added.extend)

        cycles = next(e for e in added if e._attr_unique_id == "td-1_total_washes")
        self.assertEqual(cycles.native_value, 27.0)

    async def test_wm_keeps_water_and_energy(self) -> None:
        from custom_components.addhon import sensor
        from custom_components.addhon.const import DOMAIN

        data = {
            "wm-1": {
                "type": "WM",
                "name": "Washer",
                "attributes": {"totalWaterUsed": 67751, "totalElectricityUsed": 687.44},
                "settings": {},
            }
        }
        coordinator = FakeCoordinator(data)
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator}}})
        added: list = []

        await sensor.async_setup_entry(hass, FakeEntry(), added.extend)

        uids = {e._attr_unique_id for e in added}
        self.assertIn("wm-1_total_water", uids)
        self.assertIn("wm-1_current_water", uids)
        water = next(e for e in added if e._attr_unique_id == "wm-1_total_water")
        self.assertEqual(water.native_value, 67751.0)


class TdLegacyCleanupTest(unittest.TestCase):
    def test_removes_only_td_washeronly_sensors(self) -> None:
        from homeassistant.helpers import entity_registry as er
        from custom_components.addhon import _remove_legacy_entities
        from custom_components.addhon.const import DOMAIN

        class RegEntry:
            def __init__(self, entity_id, unique_id):
                self.entity_id = entity_id
                self.unique_id = unique_id

        class FakeRegistry:
            def __init__(self, entries):
                self._entries = list(entries)
                self.removed: list = []

            def async_remove(self, entity_id):
                self.removed.append(entity_id)

        registry = FakeRegistry([
            RegEntry("sensor.dryer_total_water", "td-1_total_water"),       # remove
            RegEntry("sensor.dryer_total_energy", "td-1_total_energy"),     # remove
            RegEntry("sensor.dryer_current_energy", "td-1_current_energy"), # remove
            RegEntry("sensor.dryer_current_water", "td-1_current_water"),   # remove
            RegEntry("sensor.dryer_load", "td-1_loading_percentage"),       # remove (TD has no loading)
            RegEntry("sensor.dryer_cycles", "td-1_total_washes"),           # KEEP (dryer)
            RegEntry("sensor.dryer_state", "td-1_state"),                   # KEEP
            RegEntry("sensor.washer_total_water", "wm-1_total_water"),      # KEEP (WM, not TD)
            RegEntry("sensor.washer_load", "wm-1_loading_percentage"),      # KEEP (WM keeps loading)
            RegEntry("switch.washer_power", "wm-1_power"),                  # remove (legacy power)
        ])
        self.addCleanup(setattr, er, "async_get", er.async_get)
        self.addCleanup(setattr, er, "async_entries_for_config_entry", er.async_entries_for_config_entry)
        er.async_get = lambda hass: registry
        er.async_entries_for_config_entry = lambda reg, entry_id: list(reg._entries)

        coordinator = FakeCoordinator({
            "td-1": {"type": "TD", "name": "Dryer"},
            "wm-1": {"type": "WM", "name": "Washer"},
        })
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator}}})

        _remove_legacy_entities(hass, FakeEntry())

        self.assertEqual(
            sorted(registry.removed),
            sorted([
                "sensor.dryer_total_water",
                "sensor.dryer_total_energy",
                "sensor.dryer_current_energy",
                "sensor.dryer_current_water",
                "sensor.dryer_load",
                "switch.washer_power",
            ]),
        )
        # The dryer cycles/state and the washer's real water/loading sensors survive.
        self.assertNotIn("sensor.dryer_cycles", registry.removed)
        self.assertNotIn("sensor.dryer_state", registry.removed)
        self.assertNotIn("sensor.washer_total_water", registry.removed)
        self.assertNotIn("sensor.washer_load", registry.removed)


class LoadingPercentageValueFnTest(unittest.TestCase):
    """A-001: loadingPercentage is a history list, not a scalar."""

    def _fn(self):
        from custom_components.addhon.sensor import _loading_pct

        return _loading_pct

    def test_none_returns_none(self) -> None:
        self.assertIsNone(self._fn()(None))

    def test_empty_list_returns_none(self) -> None:
        self.assertIsNone(self._fn()([]))

    def test_app_mock_fixture_matches_app_average(self) -> None:
        # The official app's own loadingPercentage mock (decomp.txt:3560687); the
        # app KPI = mean of the clamped ratios = mean(90, 71.4, 60, 60) = 70.4.
        raw = [
            {"current": 0.9, "max": 1, "date": "2026-06-20"},
            {"current": 5, "max": 7, "date": "2026-06-19"},
            {"current": 0.6, "max": 1, "date": "2026-06-18"},
            {"current": 0.6, "max": 1, "date": "2026-06-17"},
        ]
        self.assertEqual(self._fn()(raw), 70.4)

    def test_average_of_records(self) -> None:
        raw = [
            {"current": 4, "max": 8, "date": "2026-06-10"},
            {"current": 6, "max": 8, "date": "2026-06-20"},
        ]
        self.assertEqual(self._fn()(raw), 62.5)  # mean(50.0, 75.0)

    def test_max_zero_backfilled_from_fleet(self) -> None:
        # The max==0 record borrows the largest max (6); mean(50.0, 16.7) = 33.3.
        raw = [
            {"current": 3, "max": 6, "date": "2026-06-10"},
            {"current": 1, "max": 0, "date": "2026-06-20"},
        ]
        self.assertEqual(self._fn()(raw), 33.3)

    def test_all_max_zero_returns_none(self) -> None:
        # The exact offline-shadow HW80 payload: no usable normalizer anywhere.
        raw = [
            {"current": 1, "max": 0, "date": "2026-06-20"},
            {"current": 2, "max": 0, "date": "2026-06-19"},
        ]
        self.assertIsNone(self._fn()(raw))

    def test_clamp_keeps_result_within_100(self) -> None:
        # current > max must be clamped (Math.min in the app), never exceed 100%.
        self.assertEqual(self._fn()([{"current": 9, "max": 5}]), 100.0)
        # Cross-scale fleet fallback would overflow without the clamp.
        raw = [
            {"current": 0.6, "max": 1, "date": "2026-06-10"},
            {"current": 9, "max": 0, "date": "2026-06-20"},
        ]
        # mean(60.0, clamp(9->1)/1*100=100.0) = 80.0; never 9/1*100 = 900.
        self.assertEqual(self._fn()(raw), 80.0)

    def test_averages_all_records(self) -> None:
        # No date windowing: every valid record contributes to the mean.
        raw = [{"current": 8, "max": 8}] * 3 + [{"current": 0, "max": 8}] * 3
        self.assertEqual(self._fn()(raw), 50.0)  # mean(100, 100, 100, 0, 0, 0)

    def test_order_independent(self) -> None:
        raw = [
            {"current": 2, "max": 8, "date": "a"},
            {"current": 6, "max": 8, "date": "b"},
            {"current": 8, "max": 8, "date": "c"},
        ]
        self.assertEqual(self._fn()(raw), self._fn()(list(reversed(raw))))

    def test_full_drum(self) -> None:
        self.assertEqual(self._fn()([{"current": 8, "max": 8}]), 100.0)

    def test_current_zero_preserved(self) -> None:
        self.assertEqual(self._fn()([{"current": 0, "max": 8}]), 0.0)

    def test_non_dict_entries_ignored(self) -> None:
        self.assertEqual(self._fn()(["garbage", 3, {"current": 4, "max": 8}]), 50.0)

    def test_missing_or_non_numeric_keys_return_none(self) -> None:
        self.assertIsNone(self._fn()([{"max": 8}]))
        self.assertIsNone(self._fn()([{"current": "abc", "max": 8}]))

    def test_scalar_passthrough(self) -> None:
        self.assertEqual(self._fn()(55), 55.0)
        self.assertEqual(self._fn()("55"), 55.0)

    def test_non_numeric_scalar_returns_none(self) -> None:
        self.assertIsNone(self._fn()("abc"))

    def test_non_finite_scalar_returns_none(self) -> None:
        self.assertIsNone(self._fn()(float("nan")))
        self.assertIsNone(self._fn()(float("inf")))

    def test_non_finite_max_is_unusable(self) -> None:
        # inf/nan max must not act as a denominator (would inject a bogus 0.0).
        self.assertIsNone(self._fn()([{"current": 4, "max": float("inf")}]))
        self.assertIsNone(self._fn()([{"current": 4, "max": float("nan")}]))
        # With a sibling that has a real max, the bad-max record borrows it (8).
        raw = [{"current": 8, "max": 8}, {"current": 4, "max": float("inf")}]
        self.assertEqual(self._fn()(raw), 75.0)  # mean(100.0, clamp(4/8)=50.0)


class LoadingPercentageBuildTest(unittest.IsolatedAsyncioTestCase):
    """End-to-end: the value_fn is wired through native_value for WM/WD/TD."""

    async def _native_value(self, app_type: str, loading) -> object:
        from custom_components.addhon import sensor
        from custom_components.addhon.const import DOMAIN

        uid = f"{app_type.lower()}-1"
        data = {
            uid: {
                "type": app_type,
                "name": app_type,
                "attributes": {"loadingPercentage": loading},
                "settings": {},
            }
        }
        coordinator = FakeCoordinator(data)
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator}}})
        added: list = []
        await sensor.async_setup_entry(hass, FakeEntry(), added.extend)
        entity = next(
            e for e in added if e._attr_unique_id == f"{uid}_loading_percentage"
        )
        return entity.native_value

    async def test_wm_list_does_not_crash_and_computes_pct(self) -> None:
        value = await self._native_value(
            "WM", [{"current": 6, "max": 8, "date": "2026-06-20"}]
        )
        self.assertEqual(value, 75.0)

    async def test_wm_offline_shadow_payload_is_none(self) -> None:
        value = await self._native_value("WM", [{"current": 1, "max": 0, "date": "x"}])
        self.assertIsNone(value)

    async def test_wd_uses_same_value_fn(self) -> None:
        value = await self._native_value(
            "WD", [{"current": 4, "max": 8, "date": "2026-06-20"}]
        )
        self.assertEqual(value, 50.0)

    async def test_td_has_no_loading_sensor(self) -> None:
        # The app gates loadingPercentage to WM/WD only; TD must not build it.
        from custom_components.addhon import sensor
        from custom_components.addhon.const import DOMAIN

        data = {
            "td-1": {
                "type": "TD",
                "name": "TD",
                "attributes": {"loadingPercentage": [{"current": 8, "max": 8}]},
                "settings": {},
            }
        }
        coordinator = FakeCoordinator(data)
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator}}})
        added: list = []
        await sensor.async_setup_entry(hass, FakeEntry(), added.extend)
        self.assertNotIn(
            "td-1_loading_percentage", {e._attr_unique_id for e in added}
        )


class ZeroPlaceholderFallbackTest(unittest.IsolatedAsyncioTestCase):
    """#10: a zero/empty primary value is a placeholder MISS, so the attr_fallbacks
    chain keeps looking (actualWeight=0 -> weight; temp=0 -> temperature)."""

    async def _value(self, app_type: str, key: str, attributes: dict) -> object:
        from custom_components.addhon import sensor
        from custom_components.addhon.const import DOMAIN

        uid = f"{app_type.lower()}-1"
        data = {uid: {"type": app_type, "name": app_type, "attributes": attributes, "settings": {}}}
        coordinator = FakeCoordinator(data)
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator}}})
        added: list = []
        await sensor.async_setup_entry(hass, FakeEntry(), added.extend)
        entity = next(e for e in added if e._attr_unique_id == f"{uid}_{key}")
        return entity.native_value

    async def test_zero_actual_weight_falls_back_to_weight(self) -> None:
        # device-WM.json shape: actualWeight=0, weight=3 -> must read 3, not 0.
        value = await self._value("WM", "estimated_weight", {"actualWeight": 0, "weight": 3})
        self.assertEqual(value, 3.0)

    async def test_zero_actual_weight_as_string_falls_back(self) -> None:
        value = await self._value("WM", "estimated_weight", {"actualWeight": "0", "weight": "3"})
        self.assertEqual(value, 3.0)

    async def test_real_actual_weight_wins(self) -> None:
        value = await self._value("WM", "estimated_weight", {"actualWeight": 5, "weight": 3})
        self.assertEqual(value, 5.0)

    async def test_both_zero_stays_zero(self) -> None:
        # Genuinely zero (no better source) -> 0.0, not None.
        value = await self._value("WM", "estimated_weight", {"actualWeight": 0, "weight": 0})
        self.assertEqual(value, 0.0)

    async def test_only_fallback_present(self) -> None:
        value = await self._value("WM", "estimated_weight", {"weight": 4})
        self.assertEqual(value, 4.0)

    async def test_dishwasher_zero_temp_falls_back_to_temperature(self) -> None:
        value = await self._value("DW", "wash_temperature", {"temp": 0, "temperature": 55})
        self.assertEqual(value, 55.0)

    async def test_dishwasher_real_temp_wins(self) -> None:
        value = await self._value("DW", "wash_temperature", {"temp": 40, "temperature": 55})
        self.assertEqual(value, 40.0)

    async def test_float_zero_string_primary_falls_back(self) -> None:
        # A "0.0" numeric STRING is also a placeholder zero -> fall back to weight.
        value = await self._value("WM", "estimated_weight", {"actualWeight": "0.0", "weight": 3})
        self.assertEqual(value, 3.0)

    async def test_float_zero_primary_falls_back(self) -> None:
        # A float 0.0 primary is a placeholder zero -> fall back to weight.
        value = await self._value("WM", "estimated_weight", {"actualWeight": 0.0, "weight": 3})
        self.assertEqual(value, 3.0)


class IsZeroishTest(unittest.TestCase):
    """#10 helper contract: _is_zeroish flags placeholder zero/empty values across
    ints, floats, numeric strings and the empty string, but NOT real values, non-numeric
    strings or None. Direct unit test: _get_attr collapses "" -> None before the entity
    path, so the empty-string branch is otherwise unreachable from native_value."""

    def test_empty_string_is_zeroish(self) -> None:
        from custom_components.addhon.sensor import _is_zeroish

        self.assertTrue(_is_zeroish(""))

    def test_numeric_zero_values_are_zeroish(self) -> None:
        from custom_components.addhon.sensor import _is_zeroish

        for value in (0, 0.0, "0", "0.0", "00", " 0 "):
            self.assertTrue(_is_zeroish(value), value)

    def test_nonzero_values_are_not_zeroish(self) -> None:
        from custom_components.addhon.sensor import _is_zeroish

        for value in (1, 3.5, "3", "0.1", -0.0001):
            self.assertFalse(_is_zeroish(value), value)

    def test_negative_zero_is_zeroish(self) -> None:
        from custom_components.addhon.sensor import _is_zeroish

        self.assertTrue(_is_zeroish(-0.0))

    def test_non_numeric_and_none_are_not_zeroish(self) -> None:
        # Non-numeric / unconvertible inputs hit the except branch -> False (not a miss).
        from custom_components.addhon.sensor import _is_zeroish

        for value in ("abc", None, [], {}, object()):
            self.assertFalse(_is_zeroish(value), value)

class WashPhaseTest(unittest.IsolatedAsyncioTestCase):
    """#112: the washer phase follows the app's `getAppliancePhaseFromParameters`.

    On the HQD platform the app reads `prPhaseToWashingPhaseSuperDrum` (apk2
    decomp.txt:1003829-1003905, chosen by `isPlatformHqd` @1361186), elsewhere
    `prPhaseToWashingPhase`; and a SKIP_PHASE entry shows the phase of the previous
    number (@1361214-1361228). Lajahome's HQD washer reported 3, 17 and 18.
    """

    async def _phase(self, app_type: str, prphase, platform: str | None):
        from custom_components.addhon import sensor
        from custom_components.addhon.const import DOMAIN

        model = {"platform": platform} if platform else {}
        data = {
            "x-1": {
                "type": app_type,
                "name": "Washer",
                "appliance": types.SimpleNamespace(model_attributes=model),
                "attributes": {"prPhase": prphase},
                "settings": {},
            }
        }
        coordinator = FakeCoordinator(data)
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator, "client": None}}})
        added: list = []
        await sensor.async_setup_entry(hass, FakeEntry(), added.extend)
        entity = next(e for e in added if e._attr_unique_id == "x-1_program_phase")
        return entity, entity.native_value

    async def test_hqd_washer_reads_the_hqd_table(self) -> None:
        for raw, expected in (
            (3, "spinning"), (13, "weighing"), (17, "rinsing"), (18, "rinsing"),
            (19, "scheduled"), (20, "tumbling"), (25, "washing"), (26, "heating"),
            (27, "washing"), (4, "rinsing"),
        ):
            with self.subTest(raw=raw):
                _, value = await self._phase("WM", raw, "HQD")
                self.assertEqual(expected, value)

    async def test_hqd_washer_dryer_reads_the_hqd_table_too(self) -> None:
        _, value = await self._phase("WD", 17, "HQD")
        self.assertEqual("rinsing", value)

    async def test_other_platforms_keep_the_standard_table(self) -> None:
        for raw, expected in ((20, "rotation_start"), (24, "refresh"), (17, None)):
            with self.subTest(raw=raw):
                _, value = await self._phase("WM", raw, None)
                self.assertEqual(expected, value)

    async def test_the_phases_added_by_app_2_33_5(self) -> None:
        # 29 (TUMBLING_START) is in both washer tables, 30 (WEIGHTING) only in the HQD
        # one (apk3 decomp.txt `prPhaseToWashingPhase` and `...SuperDrum`).
        for app_type, platform, raw, expected in (
            ("WM", None, 29, "rotation_start"), ("WD", None, 29, "rotation_start"),
            ("WM", "HQD", 29, "rotation_start"), ("WM", "HQD", 30, "weighing"),
            ("WD", "HQD", 30, "weighing"), ("WM", None, 30, None),
        ):
            with self.subTest(app_type=app_type, platform=platform, raw=raw):
                _, value = await self._phase(app_type, raw, platform)
                self.assertEqual(expected, value)

    async def test_dryer_phases_14_and_15_are_drying(self) -> None:
        # HEAT_STROKE in app 2.30.7, DRYING in 2.33.5; only 1 is still heating.
        for raw, expected in ((1, "heating"), (14, "drying"), (15, "drying")):
            with self.subTest(raw=raw):
                _, value = await self._phase("TD", str(raw), None)
                self.assertEqual(expected, value)

    async def test_a_skipped_phase_shows_the_previous_one(self) -> None:
        for platform, raw, expected in ((None, 3, "washing"), (None, 8, "drying"), ("HQD", 8, "drying")):
            with self.subTest(platform=platform, raw=raw):
                _, value = await self._phase("WM", raw, platform)
                self.assertEqual(expected, value)

    async def test_options_cover_both_tables_without_phase_skip(self) -> None:
        entity, _ = await self._phase("WM", 0, "HQD")
        options = set(entity.entity_description.options)
        self.assertLessEqual({"scheduled", "tumbling", "heating", "rotation_start"}, options)
        self.assertNotIn("phase_skip", options)


class WashDelayTest(unittest.IsolatedAsyncioTestCase):
    """#131: the start delay of a washer that counts `delayTime` to the end.

    infy1995's HW80-B14959TU1-S (HQD, `delayType: end`): the shadow has no `delayTime`,
    and while the phase is scheduled and `delayStatus` 1 its `remainingTimeMM` runs to the
    end of the cycle. The app's dashboard puts the start at the end minus the programme
    (`HQDSchedule`, apk2 decomp.txt:2586120); the programme of the reporter's start
    lasts 108 minutes (tests/fixtures/wm_hqd_duration).
    """

    @staticmethod
    def _model() -> dict:
        import json
        from pathlib import Path

        fixture = Path(__file__).resolve().parent / "fixtures" / "wm_hqd_duration" / "cases.json"
        return json.loads(fixture.read_text(encoding="utf-8"))["models"]["HW80-B14959TU1-S"]

    async def _delay(self, attributes: dict, *, app_type="WM", model_overrides=None,
                     history=True, brand="Haier"):
        from custom_components.addhon import sensor
        from custom_components.addhon.const import DOMAIN

        model = self._model()
        start = model["starts"][0]
        node = model["categories"][start["programName"]]
        category = types.SimpleNamespace(
            ancillary_group=node["ancillaryParameters"], remaining_times=node["remainingTimes"]
        )
        row = {"command": {"commandName": "startProgram", "programName": start["programName"],
                           "parameters": start["parameters"],
                           "ancillaryParameters": start["ancillaryParameters"]}}
        model_attributes = dict(model["model_attributes"], **(model_overrides or {}))
        appliance = types.SimpleNamespace(
            appliance_type=app_type,
            model_attributes=model_attributes,
            brand=brand,
            command_history=[row] if history else [],
            commands={"startProgram": types.SimpleNamespace(
                categories={"iot_wash_dark": category})},
        )
        data = {
            "x-1": {
                "type": app_type,
                "name": "Washer",
                "appliance": appliance,
                "attributes": attributes,
                "settings": {},
            }
        }
        coordinator = FakeCoordinator(data)
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator, "client": None}}})
        added: list = []
        await sensor.async_setup_entry(hass, FakeEntry(), added.extend)
        entity = next(e for e in added if e._attr_unique_id == "x-1_delay_time")
        return entity.native_value

    WAITING = {"prPhase": "19", "delayStatus": "1", "remainingTimeMM": "556", "prCode": "116"}

    async def test_waiting_shows_the_minutes_to_the_start(self) -> None:
        # The reporter's dump at 21:48 UTC: 556 to the end, 448 to the start.
        self.assertEqual(448, await self._delay(dict(self.WAITING)))

    async def test_a_washer_dryer_too(self) -> None:
        self.assertEqual(448, await self._delay(dict(self.WAITING), app_type="WD"))

    async def test_nothing_waiting_is_zero(self) -> None:
        for attributes in (
            dict(self.WAITING, prPhase="2"),  # washing
            dict(self.WAITING, delayStatus="0"),
            {"prPhase": "0", "remainingTimeMM": "0", "prCode": "116"},
            {},
        ):
            with self.subTest(**attributes):
                self.assertEqual(0, await self._delay(attributes))

    async def test_never_below_zero(self) -> None:
        self.assertEqual(0, await self._delay(dict(self.WAITING, remainingTimeMM="100")))

    async def test_whole_minutes_rounded_half_up(self) -> None:
        self.assertEqual(448, await self._delay(dict(self.WAITING, remainingTimeMM="555.5")))

    async def test_unknown_without_the_start_in_the_history(self) -> None:
        # Started from the panel: /history has no row, or one of another programme.
        self.assertIsNone(await self._delay(dict(self.WAITING), history=False))
        self.assertIsNone(await self._delay(dict(self.WAITING, prCode="115")))

    async def test_unknown_without_remaining_time(self) -> None:
        attributes = dict(self.WAITING)
        del attributes["remainingTimeMM"]
        self.assertIsNone(await self._delay(attributes))

    async def test_the_other_models_read_delay_time_as_before(self) -> None:
        for kwargs in (
            dict(model_overrides={"delayType": "start"}),
            dict(brand="Hoover"),
            dict(model_overrides={"platform": "CHG"}),
        ):
            with self.subTest(**kwargs):
                attributes = dict(self.WAITING, delayTime="150")
                self.assertEqual(150.0, await self._delay(attributes, **kwargs))


class AcEnergyAndPowerTest(unittest.IsolatedAsyncioTestCase):
    """The AC energy counter is in Wh, and `acInput` is the power drawn (#147).

    Measured on an AS35SBBHRA-MB: seven 16-minute steps of `totalElectricityUsed`
    worth 289-660 W as Wh, with `acInput` reading 682 in the same dump.
    """

    def _ac(self, key: str):
        from custom_components.addhon.sensor import SENSORS

        return next(d for d in SENSORS["AC"] if d.key == key)

    async def _build(self, attributes: dict) -> dict:
        from custom_components.addhon import sensor
        from custom_components.addhon.const import DOMAIN

        data = {"ac-1": {"type": "AC", "name": "AC", "attributes": attributes, "settings": {}}}
        coordinator = FakeCoordinator(data)
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator}}})
        added: list = []
        await sensor.async_setup_entry(hass, FakeEntry(), added.extend)
        return {e._attr_unique_id: e for e in added if not getattr(e, "_addhon_account", False)}

    def test_the_ac_energy_counter_is_declared_in_watt_hours(self) -> None:
        from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
        from homeassistant.const import UnitOfEnergy

        energy = self._ac("total_energy")
        self.assertEqual(energy.attr_key, "totalElectricityUsed")
        self.assertEqual(energy.native_unit_of_measurement, UnitOfEnergy.WATT_HOUR)
        self.assertEqual(energy.suggested_unit_of_measurement, UnitOfEnergy.KILO_WATT_HOUR)
        self.assertEqual(energy.device_class, SensorDeviceClass.ENERGY)
        self.assertEqual(energy.state_class, SensorStateClass.TOTAL_INCREASING)
        # The conversion is Home Assistant's: the state stays what the device sent.
        self.assertIsNone(energy.value_fn)

    def test_the_washer_counter_keeps_kilowatt_hours(self) -> None:
        from custom_components.addhon.sensor import SENSORS
        from homeassistant.const import UnitOfEnergy

        # Same shadow key, another unit: a washer reports kWh with decimals.
        energy = next(d for d in SENSORS["WM"] if d.key == "total_energy")
        self.assertEqual(energy.attr_key, "totalElectricityUsed")
        self.assertEqual(energy.native_unit_of_measurement, UnitOfEnergy.KILO_WATT_HOUR)
        self.assertIsNone(energy.suggested_unit_of_measurement)

    async def test_the_ac_energy_state_is_the_raw_counter(self) -> None:
        built = await self._build({"totalElectricityUsed": 47037})
        self.assertEqual(built["ac-1_total_energy"].native_value, 47037.0)

    def test_the_power_row(self) -> None:
        from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
        from homeassistant.const import UnitOfPower

        power = self._ac("power")
        self.assertEqual(power.attr_key, "acInput")
        self.assertEqual(power.translation_key, "ac_power")
        self.assertEqual(power.native_unit_of_measurement, UnitOfPower.WATT)
        self.assertEqual(power.device_class, SensorDeviceClass.POWER)
        self.assertEqual(power.state_class, SensorStateClass.MEASUREMENT)
        self.assertTrue(power.gated)

    async def test_power_exists_only_where_the_device_reports_it(self) -> None:
        from custom_components.addhon.sensor import HonAcPowerSensor

        without = await self._build({"totalElectricityUsed": 0})
        self.assertNotIn("ac-1_power", without)

        # 0 is a reading (the unit is off), not an absence.
        with_it = await self._build({"totalElectricityUsed": 26, "acInput": 0})
        self.assertIsInstance(with_it["ac-1_power"], HonAcPowerSensor)
        self.assertEqual(with_it["ac-1_power"].native_value, 0.0)

    async def test_power_is_published_at_most_every_thirty_seconds(self) -> None:
        from custom_components.addhon.sensor import AC_POWER_MIN_INTERVAL

        self.assertEqual(AC_POWER_MIN_INTERVAL, 30.0)
        attributes = {"acInput": 400}
        power = (await self._build(attributes))["ac-1_power"]
        clock = [1000.0]
        power._monotonic = lambda: clock[0]

        self.assertEqual(power.native_value, 400.0)
        # The device pushes a new figure every ~2 s (#126): held until the window ends.
        for step, reading in ((2.0, 395), (4.0, 403), (29.9, 398)):
            clock[0] = 1000.0 + step
            attributes["acInput"] = reading
            self.assertEqual(power.native_value, 400.0, step)
        clock[0] = 1030.0
        self.assertEqual(power.native_value, 398.0)
        # ...and the window restarts from the value just published.
        clock[0] = 1040.0
        attributes["acInput"] = 682
        self.assertEqual(power.native_value, 398.0)
        clock[0] = 1060.0
        self.assertEqual(power.native_value, 682.0)

    async def test_a_missing_power_reading_is_never_held_back(self) -> None:
        attributes = {"acInput": 400}
        power = (await self._build(attributes))["ac-1_power"]
        clock = [1000.0]
        power._monotonic = lambda: clock[0]
        self.assertEqual(power.native_value, 400.0)

        # Unreadable inside the window: unknown at once, not the old figure.
        clock[0] = 1005.0
        attributes["acInput"] = "n/a"
        self.assertIsNone(power.native_value)
        # And the first figure after it is published without waiting.
        clock[0] = 1006.0
        attributes["acInput"] = 395
        self.assertEqual(power.native_value, 395.0)

    async def test_a_power_reading_that_is_not_finite_is_unknown(self) -> None:
        # The cloud does hand out "NaN" for a parameter (#112): a float to Python.
        for reading in ("NaN", "nan", "Infinity", "-inf", float("nan"), float("inf")):
            with self.subTest(reading=reading):
                attributes = {"acInput": 400}
                power = (await self._build(attributes))["ac-1_power"]
                clock = [1000.0]
                power._monotonic = lambda: clock[0]
                self.assertEqual(power.native_value, 400.0)
                clock[0] = 1005.0
                attributes["acInput"] = reading
                self.assertIsNone(power.native_value)
                # Never held: the next figure is published at once.
                clock[0] = 1006.0
                attributes["acInput"] = 395
                self.assertEqual(power.native_value, 395.0)


async def _build_entities(
    platform: str, app_type: str, attributes: dict, appliance=None, coordinator=None
) -> dict:
    """Entities of one appliance by unique_id, the account-level ones left out."""
    from importlib import import_module

    from custom_components.addhon.const import DOMAIN

    module = import_module(f"custom_components.addhon.{platform}")
    uid = f"{app_type.lower()}-1"
    data = {uid: {"type": app_type, "name": app_type, "attributes": attributes, "settings": {}}}
    if appliance is not None:
        data[uid]["appliance"] = appliance
    if coordinator is None:
        coordinator = FakeCoordinator(data)
    else:
        coordinator.data = data
    hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator, "client": None}}})
    added: list = []
    await module.async_setup_entry(hass, FakeEntry(), added.extend)
    return {
        e._attr_unique_id: e for e in added if not getattr(e, "_addhon_account", False)
    }


class OvenProbeReadingsTest(unittest.IsolatedAsyncioTestCase):
    """Probe 1 target and connection: built only where the oven's shadow has them."""

    async def test_target_reads_the_probe_setpoint_in_celsius(self) -> None:
        entities = await _build_entities(
            "sensor", "OV", {"tempEmployedProbe1": "41", "tempSelEmployedProbe1": "65"}
        )
        target = entities["ov-1_probe_target_temp_1"]
        self.assertEqual(target.native_value, 65.0)
        description = target.entity_description
        from homeassistant.const import UnitOfTemperature

        self.assertEqual(description.native_unit_of_measurement, UnitOfTemperature.CELSIUS)
        self.assertEqual(description.device_class, "temperature")
        # A setpoint is not graphed as a measurement.
        self.assertIsNone(description.state_class)

    async def test_target_absent_from_the_shadow_builds_nothing(self) -> None:
        entities = await _build_entities("sensor", "OV", {"tempEmployedProbe1": "41"})
        self.assertNotIn("ov-1_probe_target_temp_1", entities)

    async def test_connection_is_on_only_at_one(self) -> None:
        attributes = {"connectionStatusEmployedProbe1": "1"}
        entities = await _build_entities("binary_sensor", "OV", attributes)
        probe = entities["ov-1_probe_connected_1"]
        self.assertEqual(probe.entity_description.device_class, "connectivity")
        self.assertIs(probe.is_on, True)
        attributes["connectionStatusEmployedProbe1"] = "0"
        self.assertIs(probe.is_on, False)

    async def test_connection_absent_from_the_shadow_builds_nothing(self) -> None:
        entities = await _build_entities("binary_sensor", "OV", {"preheatStatus": "0"})
        self.assertNotIn("ov-1_probe_connected_1", entities)


class DishwasherAddDishTest(unittest.IsolatedAsyncioTestCase):
    """Whether dishes can still be added, gated on the shadow."""

    async def test_add_dish_is_on_only_at_one(self) -> None:
        attributes = {"addDishStatus": "1"}
        entities = await _build_entities("binary_sensor", "DW", attributes)
        add_dish = entities["dw-1_add_dish"]
        self.assertIs(add_dish.is_on, True)
        attributes["addDishStatus"] = "0"
        self.assertIs(add_dish.is_on, False)

    async def test_add_dish_absent_from_the_shadow_builds_nothing(self) -> None:
        entities = await _build_entities("binary_sensor", "DW", {"doorStatus": "0"})
        self.assertNotIn("dw-1_add_dish", entities)


def _category(ancillaries: dict, selected: bool = False):
    """A startProgram programme: its raw `ancillaryParameters` group."""
    return types.SimpleNamespace(ancillary_group=ancillaries, selected_explicitly=selected)


def _catalog_appliance(categories: dict, active: str, selected: bool = True):
    """An appliance whose `startProgram` is programme `active` of `categories`."""
    command = categories[active]
    command.selected_explicitly = selected
    command.categories = categories
    return types.SimpleNamespace(commands={"startProgram": command})


def _fixed(value: str) -> dict:
    return {"typology": "fixed", "fixedValue": value}


class DishwasherProgrammeRatingsTest(unittest.IsolatedAsyncioTestCase):
    """Eco index, water efficiency and saving, read off the programme catalogue."""

    _KEYS = ("eco_index", "water_efficiency", "water_saving")

    def _appliance(self, selected: bool = True):
        return _catalog_appliance(
            {
                "eco": _category({"ecoIndex": _fixed("4.5"), "waterEfficiency": _fixed("4"),
                                  "waterSaving": _fixed("78")}),
                "intensive": _category({"ecoIndex": _fixed("2"), "waterEfficiency": _fixed("2"),
                                        "waterSaving": _fixed("40")}),
                "rinse": _category({}),
            },
            active="eco",
            selected=selected,
        )

    async def test_created_from_the_catalogue_not_the_shadow(self) -> None:
        entities = await _build_entities("sensor", "DW", {"machMode": "1"}, self._appliance())
        for key in self._KEYS:
            with self.subTest(key=key):
                description = entities[f"dw-1_{key}"].entity_description
                self.assertFalse(description.entity_registry_enabled_default)
        self.assertEqual(
            entities["dw-1_water_saving"].entity_description.native_unit_of_measurement, "%"
        )

    async def test_not_created_where_no_programme_declares_them(self) -> None:
        appliance = _catalog_appliance({"rinse": _category({})}, active="rinse")
        shadow = {"ecoIndex": "3", "waterEfficiency": "4", "waterSaving": "78"}
        entities = await _build_entities("sensor", "DW", shadow, appliance)
        for key in self._KEYS:
            self.assertNotIn(f"dw-1_{key}", entities)

    async def test_programme_under_way_wins_over_the_selection(self) -> None:
        from custom_components.addhon.const import PROGRAM_PENDING_STORE

        attributes = {"machMode": "2"}
        coordinator = FakeCoordinator({})
        setattr(coordinator, PROGRAM_PENDING_STORE, {"dw-1": "intensive"})
        entities = await _build_entities(
            "sensor", "DW", attributes, self._appliance(), coordinator
        )
        self.assertEqual(entities["dw-1_eco_index"].native_value, 4.5)
        self.assertEqual(entities["dw-1_water_efficiency"].native_value, 4.0)
        self.assertEqual(entities["dw-1_water_saving"].native_value, 78.0)
        # Back at rest, the programme selected for the next start answers.
        attributes["machMode"] = "1"
        self.assertEqual(entities["dw-1_eco_index"].native_value, 2.0)
        self.assertEqual(entities["dw-1_water_saving"].native_value, 40.0)

    async def test_a_selected_programme_without_the_key_reads_unknown(self) -> None:
        from custom_components.addhon.const import PROGRAM_PENDING_STORE

        coordinator = FakeCoordinator({})
        setattr(coordinator, PROGRAM_PENDING_STORE, {"dw-1": "rinse"})
        entities = await _build_entities(
            "sensor", "DW", {"machMode": "1"}, self._appliance(), coordinator
        )
        self.assertIsNone(entities["dw-1_eco_index"].native_value)

    async def test_a_default_programme_nobody_chose_reads_unknown(self) -> None:
        entities = await _build_entities(
            "sensor", "DW", {"machMode": "1"}, self._appliance(selected=False)
        )
        for key in self._KEYS:
            self.assertIsNone(entities[f"dw-1_{key}"].native_value)


class WashDetergentDoseTest(unittest.IsolatedAsyncioTestCase):
    """The programme's detergent doses on washers and washer-dryers, off the catalogue."""

    def _appliance(self):
        return _catalog_appliance(
            {
                "cotton": _category({"liquidDetergentDose": _fixed("2"),
                                     "powderDetergentDose": _fixed("3")}),
                "wool": _category({"liquidDetergentDose": _fixed("1")}),
            },
            active="cotton",
        )

    async def test_doses_read_the_programme_off_by_default(self) -> None:
        from custom_components.addhon.const import PROGRAM_PENDING_STORE

        for app_type in ("WM", "WD"):
            with self.subTest(app_type=app_type):
                uid = app_type.lower()
                attributes = {"machMode": "2"}
                coordinator = FakeCoordinator({})
                setattr(coordinator, PROGRAM_PENDING_STORE, {f"{uid}-1": "wool"})
                entities = await _build_entities(
                    "sensor", app_type, attributes, self._appliance(), coordinator
                )
                liquid = entities[f"{uid}-1_liquid_detergent_dose"]
                powder = entities[f"{uid}-1_powder_detergent_dose"]
                self.assertEqual(liquid.native_value, 2.0)
                self.assertEqual(powder.native_value, 3.0)
                for entity in (liquid, powder):
                    description = entity.entity_description
                    self.assertFalse(description.entity_registry_enabled_default)
                    self.assertIsNone(description.native_unit_of_measurement)
                # At rest, the selected programme: wool declares no powder dose.
                attributes["machMode"] = "1"
                self.assertEqual(liquid.native_value, 1.0)
                self.assertIsNone(powder.native_value)

    async def test_doses_absent_from_the_catalogue_build_nothing(self) -> None:
        appliance = _catalog_appliance({"cotton": _category({})}, active="cotton")
        shadow = {"liquidDetergentDose": "2", "powderDetergentDose": "3"}
        entities = await _build_entities("sensor", "WM", shadow, appliance)
        self.assertNotIn("wm-1_liquid_detergent_dose", entities)
        self.assertNotIn("wm-1_powder_detergent_dose", entities)


if __name__ == "__main__":
    unittest.main()
