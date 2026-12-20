# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the AC write-path: climate setters, AC switches, and the shared
``ac_command`` sender.

This is the path that sends real commands to a physical air conditioner. Before
these tests it had NO coverage on the *send* (only translation-key and
parameter-name checks existed), so a mutant inverting ON/OFF, swapping a
mode/fan map key, truncating the setpoint, or flipping swing on/off would have
survived the whole suite. See diagnostics/addhon-deep-audit-2026-06-22.md #2.

Assertions are made on ``RecordingCommand.sent`` -- the payload frozen at the
moment ``send()`` is called, i.e. exactly what reaches the device -- not on the
parameter objects' residual internal state. Expected codes are hard-coded golden
values (from the real AS35PBPHRA-PRE dump in diagnostics/live-2026-06-22/), NOT
imported from const.py: importing the maps would let a map mutation pass
unnoticed because test and code would share the bug.

The Home Assistant stubs and the Fake* harness are reused from
``test_program_select`` (importing it installs the stubs at module load), with a
local ``RecordingCommand`` that also captures the sent payload.
"""
from __future__ import annotations

import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Importing test_program_select runs _install_homeassistant_stubs() at module
# load, so the homeassistant.* modules exist before we import climate/switch.
from test_program_select import (  # noqa: E402
    FakeClient,
    FakeCoordinator,
    FakeHass,
    Param,
    _ac,
)

from homeassistant.components.climate.const import HVACMode  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402

# test_program_select's CoordinatorEntity stub omits `available`, but
# HonBaseEntity.available calls super().available. The base class is bound when
# base_entity is first imported, so we must install a CoordinatorEntity that
# exposes `available` (like the real one: coordinator.last_update_success) BEFORE
# importing the addhon entities below -- otherwise this module, collected first,
# would bind HonBaseEntity to a base without `available` and break
# test_entity_availability. Mirrors the force-assign in test_entity_availability.
import homeassistant.helpers.update_coordinator as _uc  # noqa: E402


class _CoordinatorEntity:
    def __init__(self, coordinator) -> None:
        self.coordinator = coordinator
        self.hass = getattr(coordinator, "hass", None)

    def async_write_ha_state(self) -> None:
        self.state_writes = getattr(self, "state_writes", 0) + 1

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success


# getattr-guarded: conftest installs a COMPLETE CoordinatorEntity (this one lacks
# unique_id and _handle_coordinator_update), and whichever class is installed first
# becomes the permanent base for every entity in the run.
_uc.CoordinatorEntity = getattr(_uc, "CoordinatorEntity", _CoordinatorEntity)

from custom_components.addhon import ac_command, climate, switch  # noqa: E402
from custom_components.addhon.const import (  # noqa: E402
    AC_FAN_MAP_REVERSE,
    AC_MODE_MAP_REVERSE,
)

# The shared stub's ClimateEntityFeature lacks SWING_MODE (the existing climate
# test never builds a swing-capable AC), but capability-gated swing needs it.
# climate reads ClimateEntityFeature as a module global at construction time, so
# rebinding it here is enough; the flag values are irrelevant to these tests.
import enum as _enum  # noqa: E402


class _ClimateFeature(_enum.IntFlag):
    TARGET_TEMPERATURE = 1
    FAN_MODE = 2
    TURN_ON = 4
    TURN_OFF = 8
    SWING_MODE = 16


climate.ClimateEntityFeature = _ClimateFeature


class RecordingCommand:
    """Captures the payload at send() time (kept in sync with the harness in
    test_number_setpoints.RecordingCommand, plus a `.sent` snapshot)."""

    def __init__(self, parameters=None) -> None:
        self.parameters = parameters or {}
        self.send_calls = 0
        self.sent = None

    async def send(self) -> None:
        self.send_calls += 1
        self.sent = {k: p.value for k, p in self.parameters.items()}

    async def send_exact(self, params) -> None:
        """What the caller asked to send (the AC power off, issue #160).

        The double proves the caller's choice only; that the real command puts nothing
        else on the wire is `test_ac_program_settings.AcStopEngineTest`.
        """
        self.send_calls += 1
        self.sent = {key: params[key] for key in self.parameters if key in params}
        assert self.sent == dict(params), "a key the command does not declare"


class FailingCommand(RecordingCommand):
    """Records the send attempt, then fails -- to exercise the rollback path."""

    async def send(self) -> None:
        self.send_calls += 1
        raise RuntimeError("boom")


class DomainErrorCommand(RecordingCommand):
    """send() raises a HomeAssistantError with a specific translation_key, to
    check the `except HomeAssistantError: raise` re-raise (must NOT be rewrapped
    into a generic command_error)."""

    def __init__(self, parameters=None, key="boom_key") -> None:
        super().__init__(parameters)
        self._key = key

    async def send(self) -> None:
        self.send_calls += 1
        raise HomeAssistantError(translation_domain="addhon", translation_key=self._key)


class RangeParam:
    """Range parameter stub exposing min/max/step (Param has only value/values),
    so the climate entity can read the device's real setpoint range."""

    def __init__(self, value, *, mn, mx, step) -> None:
        self.value = value
        self.min = mn
        self.max = mx
        self.step = step


class RuleParam:
    """Parameter whose value setter ALSO mutates `.values` (like the real rules
    mutate siblings). Used to prove the rollback restores the full __dict__
    (values too), not just `.value`."""

    def __init__(self, value, values) -> None:
        self._value = value
        self.values = list(values)

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, v) -> None:
        self._value = v
        self.values = ["MUTATED"]


def _climate(params: dict, attributes: dict | None = None):
    """Build an AC climate entity whose `settings` command has `params`."""
    settings = RecordingCommand(params)
    coordinator = FakeCoordinator(_ac({"settings": settings}, attributes))
    entity = climate.HaierClimateEntity(coordinator, "ac-1", FakeClient())
    entity.hass = FakeHass()
    return entity, settings, coordinator


def _climate_failing(params: dict):
    settings = FailingCommand(params)
    coordinator = FakeCoordinator(_ac({"settings": settings}))
    entity = climate.HaierClimateEntity(coordinator, "ac-1", FakeClient())
    entity.hass = FakeHass()
    return entity, settings, coordinator


# Golden startProgram `program` enum from the real program-based AC (AD71S2SM3FA(H)
# diagnostics dump), NOT imported from const: a map mutation must be caught here.
_PROGRAM_ENUM = [
    "iot_10_heating",
    "iot_auto",
    "iot_cool",
    "iot_dry",
    "iot_fan",
    "iot_heat",
    "iot_simple_start",
    "iot_uv",
    "iot_uv_and_auto",
    "iot_uv_and_cool",
    "iot_uv_and_dry",
    "iot_uv_and_fan",
    "iot_uv_and_heat",
]


def _program_climate(program_enum: list | None = None, *, with_onoff: bool = False):
    """Build a program-based AC: `settings` WITHOUT onOffStatus + startProgram/stopProgram.

    This is the AD71S2SM3FA(H) write model: power/mode are driven by startProgram
    (program enum, onOffStatus fixed "1") and stopProgram (onOffStatus fixed "0"),
    NOT by onOffStatus/machMode in `settings`. temp/fan still live on `settings`.

    ``with_onoff=True`` adds onOffStatus to `settings` to reproduce the AS35-style
    model that declares BOTH write surfaces. The program path must still win: the
    official app drives every RAC through startProgram/stopProgram regardless of
    what `settings` happens to expose (see AcClimateProgramWinsOverSettingsTest).

    Returns (entity, settings_cmd, start_cmd, stop_cmd, coordinator).
    """
    enum = list(_PROGRAM_ENUM if program_enum is None else program_enum)
    settings_params = {
        "tempSel": Param("26"),
        "machMode": Param("1", values=["0", "1", "2", "4", "6"]),
        "windSpeed": Param("5", values=["5", "3", "2", "1"]),
    }
    if with_onoff:
        settings_params["onOffStatus"] = Param("0")
    settings = RecordingCommand(settings_params)
    start = RecordingCommand(
        {"onOffStatus": Param("1"), "program": Param(enum[0], values=enum)}
    )
    stop = RecordingCommand({"onOffStatus": Param("0")})
    coordinator = FakeCoordinator(
        _ac({"settings": settings, "startProgram": start, "stopProgram": stop})
    )
    entity = climate.HaierClimateEntity(coordinator, "ac-1", FakeClient())
    entity.hass = FakeHass()
    return entity, settings, start, stop, coordinator


class AcClimateWritePathTest(unittest.IsolatedAsyncioTestCase):
    """climate.HaierClimateEntity send semantics."""

    async def test_turn_on_sends_only_onoff_preserving_mode(self) -> None:
        # No machMode in the command: turn_on must send ONLY onOffStatus=1 so the
        # device keeps its last mode. If it tried to send machMode, async_send_command
        # would raise "Parameter(s) not found" and the assert would fail.
        entity, settings, coord = _climate({"onOffStatus": Param("0")})
        await entity.async_turn_on()
        self.assertEqual({"onOffStatus": "1"}, settings.sent)
        self.assertEqual(1, settings.send_calls)
        self.assertEqual(1, coord.refreshes)

    async def test_turn_on_does_not_force_cool(self) -> None:
        # Regression on #16: with a machMode present, turn_on must NOT overwrite it
        # (old code forced COOL="1"). Sending only onOffStatus leaves machMode as-is.
        entity, settings, _ = _climate(
            {"onOffStatus": Param("0"), "machMode": Param("4")}
        )
        await entity.async_turn_on()
        self.assertEqual("4", settings.sent["machMode"])
        self.assertEqual("1", settings.sent["onOffStatus"])

    async def test_turn_off_sends_only_onoff(self) -> None:
        # No machMode in the command: if turn_off tried to send it, async_send_command
        # would raise "Parameter(s) not found" and the assert would fail. So this also
        # proves OFF does NOT touch machMode.
        entity, settings, _ = _climate({"onOffStatus": Param("1")})
        await entity.async_turn_off()
        self.assertEqual({"onOffStatus": "0"}, settings.sent)
        self.assertEqual(1, settings.send_calls)

    async def test_turn_on_send_failure_raises_command_error(self) -> None:
        entity, settings, coord = _climate_failing({"onOffStatus": Param("0")})
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_turn_on()
        self.assertEqual("command_error", getattr(ctx.exception, "translation_key", None))
        self.assertEqual(1, settings.send_calls)
        self.assertEqual(0, coord.refreshes)

    async def test_turn_on_client_none_raises(self) -> None:
        settings = RecordingCommand({"onOffStatus": Param("0")})
        coordinator = FakeCoordinator(_ac({"settings": settings}))
        entity = climate.HaierClimateEntity(coordinator, "ac-1", None)
        entity.hass = FakeHass()
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_turn_on()
        self.assertEqual(
            "appliance_or_client_unavailable",
            getattr(ctx.exception, "translation_key", None),
        )
        self.assertEqual(0, settings.send_calls)

    async def test_set_hvac_mode_maps_each_mode(self) -> None:
        # Golden codes from AS35: auto=0, cool=1, dry=2, heat=4, fan_only=6.
        cases = [
            (HVACMode.COOL, "1"),
            (HVACMode.HEAT, "4"),
            (HVACMode.AUTO, "0"),
            (HVACMode.DRY, "2"),
            (HVACMode.FAN_ONLY, "6"),
        ]
        for mode, code in cases:
            with self.subTest(mode=mode):
                entity, settings, _ = _climate(
                    {"onOffStatus": Param("0"), "machMode": Param("0")}
                )
                await entity.async_set_hvac_mode(mode)
                self.assertEqual(
                    {"onOffStatus": "1", "machMode": code}, settings.sent
                )

    async def test_set_hvac_mode_off_branch(self) -> None:
        entity, settings, _ = _climate({"onOffStatus": Param("1")})
        await entity.async_set_hvac_mode(HVACMode.OFF)
        self.assertEqual({"onOffStatus": "0"}, settings.sent)

    async def test_set_hvac_mode_client_none_raises(self) -> None:
        # client None: must surface appliance_or_client_unavailable (check moved
        # before the try), NOT be rewrapped into command_error.
        settings = RecordingCommand({"onOffStatus": Param("0"), "machMode": Param("0")})
        coordinator = FakeCoordinator(_ac({"settings": settings}))
        entity = climate.HaierClimateEntity(coordinator, "ac-1", None)
        entity.hass = FakeHass()
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_set_hvac_mode(HVACMode.COOL)
        self.assertEqual(
            "appliance_or_client_unavailable",
            getattr(ctx.exception, "translation_key", None),
        )
        self.assertEqual(0, settings.send_calls)

    async def test_set_hvac_mode_unknown_defaults_to_cool(self) -> None:
        # A mode whose .value is not in the map must fall back to "1" (cool),
        # exercising the AC_MODE_MAP_REVERSE.get(..., "1") default literal.
        entity, settings, _ = _climate(
            {"onOffStatus": Param("0"), "machMode": Param("0")}
        )
        await entity.async_set_hvac_mode(types.SimpleNamespace(value="not_a_real_mode"))
        self.assertEqual({"onOffStatus": "1", "machMode": "1"}, settings.sent)

    async def test_set_temperature_client_none_raises(self) -> None:
        # Appliance present but client None: the client check (distinct from the
        # appliance one) runs BEFORE the try, so it raises the specific key and
        # sends nothing. A mutant dropping the client check would instead fall
        # through and surface a generic command_error.
        settings = RecordingCommand({"tempSel": Param("16")})
        coordinator = FakeCoordinator(_ac({"settings": settings}))
        entity = climate.HaierClimateEntity(coordinator, "ac-1", None)
        entity.hass = FakeHass()
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_set_temperature(temperature=22)
        self.assertEqual(
            "appliance_or_client_unavailable",
            getattr(ctx.exception, "translation_key", None),
        )
        self.assertEqual(0, settings.send_calls)

    async def test_swing_reraises_domain_error_unchanged(self) -> None:
        # A HomeAssistantError surfacing from the send must propagate with its own
        # translation_key, NOT be rewrapped into "command_error".
        settings = DomainErrorCommand(
            {"windDirectionVertical": Param("2", values=["2", "8"])}, key="inner_key"
        )
        coordinator = FakeCoordinator(_ac({"settings": settings}))
        entity = climate.HaierClimateEntity(coordinator, "ac-1", FakeClient())
        entity.hass = FakeHass()
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_set_swing_mode("on")
        self.assertEqual("inner_key", getattr(ctx.exception, "translation_key", None))

    async def test_set_temperature_integer_sent_clean(self) -> None:
        entity, settings, _ = _climate({"tempSel": Param("16")})
        await entity.async_set_temperature(temperature=23.0)
        # Integer-valued: clean int string, never "23.0".
        self.assertEqual({"tempSel": "23"}, settings.sent)

    async def test_set_temperature_fractional_not_truncated(self) -> None:
        entity, settings, _ = _climate({"tempSel": Param("16")})
        await entity.async_set_temperature(temperature=23.5)
        # Fractional value keeps its decimals (no int() truncation to "23"); the
        # engine Range setter validates it against the device step/grid.
        self.assertEqual({"tempSel": "23.5"}, settings.sent)

    async def test_temp_range_read_from_device(self) -> None:
        entity, _, _ = _climate(
            {"tempSel": RangeParam("20", mn=18, mx=28, step=0.5)}
        )
        self.assertEqual(18.0, entity.min_temp)
        self.assertEqual(28.0, entity.max_temp)
        self.assertEqual(0.5, entity.target_temperature_step)

    async def test_temp_range_is_live_not_snapshot(self) -> None:
        # The range is read live from the parameter (like number.py), so a runtime
        # change to the device's min/max/step is reflected, not frozen at __init__.
        param = RangeParam("20", mn=18, mx=28, step=1)
        entity, _, _ = _climate({"tempSel": param})
        param.min, param.max, param.step = 10.0, 32.0, 0.5
        self.assertEqual(10.0, entity.min_temp)
        self.assertEqual(32.0, entity.max_temp)
        self.assertEqual(0.5, entity.target_temperature_step)

    async def test_temp_range_fallback_when_not_a_range(self) -> None:
        # tempSel present but without min/max/step -> fallback (16, 30, 1.0).
        entity, _, _ = _climate({"tempSel": Param("20")})
        self.assertEqual(16.0, entity.min_temp)
        self.assertEqual(30.0, entity.max_temp)
        self.assertEqual(1.0, entity.target_temperature_step)

    async def test_set_temperature_without_temperature_is_noop(self) -> None:
        entity, settings, coord = _climate({"tempSel": Param("16")})
        await entity.async_set_temperature(target_temp_high=25)
        self.assertEqual(0, settings.send_calls)
        self.assertIsNone(settings.sent)
        self.assertEqual(0, coord.refreshes)

    async def test_set_fan_mode_maps_each_speed(self) -> None:
        # Golden codes from AS35: high=1, medium=2, low=3, auto=5.
        for fan, code in [("auto", "5"), ("high", "1"), ("medium", "2"), ("low", "3")]:
            with self.subTest(fan=fan):
                entity, settings, _ = _climate({"windSpeed": Param("5")})
                await entity.async_set_fan_mode(fan)
                self.assertEqual({"windSpeed": code}, settings.sent)

    async def test_set_fan_mode_unknown_defaults_to_auto(self) -> None:
        entity, settings, _ = _climate({"windSpeed": Param("1")})
        await entity.async_set_fan_mode("nonsense")
        self.assertEqual({"windSpeed": "5"}, settings.sent)

    async def test_set_swing_on_sends_8(self) -> None:
        entity, settings, _ = _climate(
            {"windDirectionVertical": Param("2", values=["2", "4", "5", "8"])}
        )
        await entity.async_set_swing_mode("on")
        self.assertEqual({"windDirectionVertical": "8"}, settings.sent)

    async def test_set_swing_off_prefers_fixed_2(self) -> None:
        entity, settings, _ = _climate(
            {"windDirectionVertical": Param("8", values=["0", "2", "4", "8"])}
        )
        await entity.async_set_swing_mode("off")
        # OFF must pick a fixed position; never 8 (swing) and never 0.
        self.assertEqual({"windDirectionVertical": "2"}, settings.sent)

    async def test_set_swing_off_first_fixed_when_no_2(self) -> None:
        entity, settings, _ = _climate(
            {"windDirectionVertical": Param("8", values=["4", "5", "8"])}
        )
        await entity.async_set_swing_mode("off")
        self.assertEqual({"windDirectionVertical": "4"}, settings.sent)

    async def test_set_swing_not_supported_raises(self) -> None:
        # settings has no windDirectionVertical -> swing unsupported.
        entity, settings, _ = _climate({"onOffStatus": Param("0")})
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_set_swing_mode("on")
        self.assertEqual("swing_not_supported", getattr(ctx.exception, "translation_key", None))
        self.assertEqual(0, settings.send_calls)

    async def test_set_swing_position_not_allowed_raises(self) -> None:
        # "8" requested for ON but not among the allowed values.
        entity, settings, _ = _climate(
            {"windDirectionVertical": Param("2", values=["2", "4", "5"])}
        )
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_set_swing_mode("on")
        self.assertEqual(
            "swing_position_not_allowed", getattr(ctx.exception, "translation_key", None)
        )
        self.assertEqual(0, settings.send_calls)

    async def test_hvac_mode_send_failure_rolls_back(self) -> None:
        entity, settings, coord = _climate_failing(
            {"onOffStatus": Param("0"), "machMode": Param("0")}
        )
        with self.assertRaises(HomeAssistantError):
            await entity.async_set_hvac_mode(HVACMode.COOL)
        self.assertEqual(1, settings.send_calls)
        # Rollback restored the pre-send values.
        self.assertEqual("0", settings.parameters["onOffStatus"].value)
        self.assertEqual("0", settings.parameters["machMode"].value)
        # No refresh after a failed command.
        self.assertEqual(0, coord.refreshes)

    async def test_hvac_modes_derived_from_enum(self) -> None:
        # Device exposes only auto+cool: HEAT/DRY/FAN_ONLY must NOT be offered.
        entity, _, _ = _climate({"machMode": Param("0", values=["0", "1"])})
        self.assertEqual([HVACMode.OFF, HVACMode.AUTO, HVACMode.COOL], entity._attr_hvac_modes)
        self.assertNotIn(HVACMode.HEAT, entity._attr_hvac_modes)

    async def test_hvac_modes_full_when_all_enum_values(self) -> None:
        entity, _, _ = _climate(
            {"machMode": Param("1", values=["0", "1", "2", "4", "6"])}
        )
        self.assertEqual(
            [
                HVACMode.OFF,
                HVACMode.AUTO,
                HVACMode.COOL,
                HVACMode.DRY,
                HVACMode.HEAT,
                HVACMode.FAN_ONLY,
            ],
            entity._attr_hvac_modes,
        )

    async def test_hvac_modes_skips_unmapped_enum_code(self) -> None:
        # Real devices may report machMode codes not in AC_MODE_MAP (e.g. "3","7"):
        # they must be skipped, not crash the entity construction.
        entity, _, _ = _climate(
            {"machMode": Param("0", values=["0", "1", "3", "7"])}
        )
        self.assertEqual([HVACMode.OFF, HVACMode.AUTO, HVACMode.COOL], entity._attr_hvac_modes)

    async def test_hvac_modes_fallback_when_enum_absent(self) -> None:
        # machMode present but no enum values -> full HA list (no regression).
        entity, _, _ = _climate({"machMode": Param("0")})
        self.assertEqual(6, len(entity._attr_hvac_modes))
        self.assertIn(HVACMode.HEAT, entity._attr_hvac_modes)

    async def test_hvac_modes_fallback_when_param_missing(self) -> None:
        entity, _, _ = _climate({"onOffStatus": Param("0")})  # no machMode
        self.assertIn(HVACMode.OFF, entity._attr_hvac_modes)
        self.assertIn(HVACMode.HEAT, entity._attr_hvac_modes)

    async def test_fan_modes_derived_from_enum(self) -> None:
        # windSpeed exposes only auto+high (enum order preserved).
        entity, _, _ = _climate({"windSpeed": Param("5", values=["5", "1"])})
        self.assertEqual(["auto", "high"], entity._attr_fan_modes)
        self.assertNotIn("medium", entity._attr_fan_modes)

    async def test_fan_modes_fallback_when_param_missing(self) -> None:
        entity, _, _ = _climate({"onOffStatus": Param("0")})  # no windSpeed
        self.assertEqual({"auto", "low", "medium", "high"}, set(entity._attr_fan_modes))

    async def test_appliance_unavailable_raises(self) -> None:
        # Appliance missing (client valid): must surface the specific key from the
        # pre-try guard, not a generic command_error from the except below.
        coordinator = FakeCoordinator({})  # no appliance data
        entity = climate.HaierClimateEntity(coordinator, "ac-1", FakeClient())
        entity.hass = FakeHass()
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_set_hvac_mode(HVACMode.COOL)
        self.assertEqual(
            "appliance_or_client_unavailable",
            getattr(ctx.exception, "translation_key", None),
        )

    async def test_turn_off_client_none_raises(self) -> None:
        # turn_off delegates to set_hvac_mode(OFF); with client None the pre-try
        # guard must surface the specific key through the delegation chain.
        settings = RecordingCommand({"onOffStatus": Param("1")})
        coordinator = FakeCoordinator(_ac({"settings": settings}))
        entity = climate.HaierClimateEntity(coordinator, "ac-1", None)
        entity.hass = FakeHass()
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_turn_off()
        self.assertEqual(
            "appliance_or_client_unavailable",
            getattr(ctx.exception, "translation_key", None),
        )
        self.assertEqual(0, settings.send_calls)

    async def test_set_hvac_mode_active_clears_self_clean(self) -> None:
        entity, settings, _ = _climate(
            {
                "onOffStatus": Param("0"),
                "machMode": Param("0"),
                "selfCleaningStatus": Param("1"),
                "selfCleaning56Status": Param("1"),
            }
        )
        await entity.async_set_hvac_mode(HVACMode.COOL)
        self.assertEqual("1", settings.sent["onOffStatus"])
        self.assertEqual("1", settings.sent["machMode"])
        self.assertEqual("0", settings.sent["selfCleaningStatus"])
        self.assertEqual("0", settings.sent["selfCleaning56Status"])

    async def test_turn_on_clears_self_clean(self) -> None:
        entity, settings, _ = _climate(
            {
                "onOffStatus": Param("0"),
                "machMode": Param("4"),
                "selfCleaningStatus": Param("1"),
            }
        )
        await entity.async_turn_on()
        self.assertEqual("1", settings.sent["onOffStatus"])
        self.assertEqual("0", settings.sent["selfCleaningStatus"])

    async def test_set_temperature_does_not_clear_self_clean(self) -> None:
        entity, settings, _ = _climate(
            {"tempSel": Param("16"), "selfCleaningStatus": Param("1")}
        )
        await entity.async_set_temperature(temperature=22)
        self.assertEqual("1", settings.sent["selfCleaningStatus"])

    async def test_self_clean_switch_turn_on_still_sets_one(self) -> None:
        settings = RecordingCommand({"selfCleaningStatus": Param("0")})
        coordinator = FakeCoordinator(_ac({"settings": settings}))
        desc = switch.HonSettingsSwitchDescription(
            key="self_clean", param="selfCleaningStatus"
        )
        sw = switch.HonSettingsSwitch(coordinator, "ac-1", desc, FakeClient())
        sw.hass = FakeHass()
        await sw.async_turn_on()
        self.assertEqual("1", settings.sent["selfCleaningStatus"])


class AcFlagCompanionsTest(unittest.IsolatedAsyncioTestCase):
    """The flags the app switches together (ac_command.AC_FLAG_COMPANIONS).

    The app's program screen (apk2 decomp.txt @4540860-4541150), minus what Clima bar
    did by itself live on 2026-11-27 (Rapid turned Silent off on its own).
    """

    _FLAGS = ("rapidMode", "muteStatus", "silentSleepStatus", "screenDisplayStatus")

    async def _press(self, param: str, on: bool, flags=_FLAGS, start=None) -> dict:
        start = start or {"rapidMode": "0", "muteStatus": "0", "silentSleepStatus": "0",
                          "screenDisplayStatus": "1"}
        settings = RecordingCommand({name: Param(start[name]) for name in flags})
        coordinator = FakeCoordinator(_ac({"settings": settings}))
        desc = switch.HonSettingsSwitchDescription(key=param, param=param)
        sw = switch.HonSettingsSwitch(coordinator, "ac-1", desc, FakeClient())
        sw.hass = FakeHass()
        await (sw.async_turn_on() if on else sw.async_turn_off())
        return settings.sent

    async def test_rapid_on_turns_night_off(self) -> None:
        sent = await self._press("rapidMode", True, start={
            "rapidMode": "0", "muteStatus": "0", "silentSleepStatus": "1",
            "screenDisplayStatus": "0"})
        self.assertEqual(("1", "0"), (sent["rapidMode"], sent["silentSleepStatus"]))

    async def test_rapid_on_leaves_silent_to_the_unit(self) -> None:
        # Live: the unit turned Silent off by itself; the body keeps what it holds.
        sent = await self._press("rapidMode", True, start={
            "rapidMode": "0", "muteStatus": "1", "silentSleepStatus": "0",
            "screenDisplayStatus": "1"})
        self.assertEqual("1", sent["muteStatus"])

    async def test_night_on_turns_rapid_and_the_display_off(self) -> None:
        sent = await self._press("silentSleepStatus", True, start={
            "rapidMode": "1", "muteStatus": "0", "silentSleepStatus": "0",
            "screenDisplayStatus": "1"})
        self.assertEqual(("1", "0", "0"), (sent["silentSleepStatus"], sent["rapidMode"],
                                           sent["screenDisplayStatus"]))

    async def test_night_off_turns_the_display_back_on(self) -> None:
        sent = await self._press("silentSleepStatus", False, start={
            "rapidMode": "0", "muteStatus": "0", "silentSleepStatus": "1",
            "screenDisplayStatus": "0"})
        self.assertEqual(("0", "1"), (sent["silentSleepStatus"], sent["screenDisplayStatus"]))

    async def test_silent_on_turns_rapid_off(self) -> None:
        sent = await self._press("muteStatus", True, start={
            "rapidMode": "1", "muteStatus": "0", "silentSleepStatus": "0",
            "screenDisplayStatus": "1"})
        self.assertEqual(("1", "0"), (sent["muteStatus"], sent["rapidMode"]))

    async def test_a_companion_the_device_lacks_is_not_injected(self) -> None:
        sent = await self._press("silentSleepStatus", True,
                                 flags=("silentSleepStatus", "rapidMode"),
                                 start={"silentSleepStatus": "0", "rapidMode": "1"})
        self.assertNotIn("screenDisplayStatus", sent)
        self.assertEqual("0", sent["rapidMode"])

    async def test_turning_rapid_or_silent_off_writes_nothing_else(self) -> None:
        for param in ("rapidMode", "muteStatus"):
            with self.subTest(param=param):
                start = {"rapidMode": "1", "muteStatus": "1", "silentSleepStatus": "1",
                         "screenDisplayStatus": "0"}
                sent = await self._press(param, False, start=start)
                others = {k: v for k, v in sent.items() if k in self._FLAGS and k != param}
                self.assertEqual({k: start[k] for k in others}, others)


class AcClimateProgramWritePathTest(unittest.IsolatedAsyncioTestCase):
    """Program-based AC (AD71S2SM3FA(H)): power/mode via startProgram/stopProgram.

    Its `settings` command has NO onOffStatus, so the old settings path raised
    "Parameter(s) not found" for on/off/mode -- every such command looked ignored.
    Here on/off/mode must route to startProgram (ON) / stopProgram (OFF), while
    temp/fan stay on `settings` (tempSel/windSpeed exist there). Assertions verify
    the ACTUAL command sent (start vs stop vs settings) AND the program value.
    """

    async def test_turn_on_sends_startprogram_simple_start(self) -> None:
        entity, settings, start, stop, coord = _program_climate()
        await entity.async_turn_on()
        # turn_on = resume last mode -> iot_simple_start on startProgram, NOT settings.
        self.assertEqual(1, start.send_calls)
        self.assertEqual(
            {"onOffStatus": "1", "program": "iot_simple_start"}, start.sent
        )
        self.assertEqual(0, stop.send_calls)
        self.assertEqual(0, settings.send_calls)
        self.assertEqual(1, coord.refreshes)

    async def test_set_hvac_mode_sends_mapped_program(self) -> None:
        # Golden mode->program from the AD71 startProgram enum.
        cases = [
            (HVACMode.COOL, "iot_cool"),
            (HVACMode.HEAT, "iot_heat"),
            (HVACMode.AUTO, "iot_auto"),
            (HVACMode.DRY, "iot_dry"),
            (HVACMode.FAN_ONLY, "iot_fan"),
        ]
        for mode, program in cases:
            with self.subTest(mode=mode):
                entity, settings, start, stop, _ = _program_climate()
                await entity.async_set_hvac_mode(mode)
                self.assertEqual(1, start.send_calls)
                self.assertEqual(
                    {"onOffStatus": "1", "program": program}, start.sent
                )
                self.assertEqual(0, stop.send_calls)
                self.assertEqual(0, settings.send_calls)

    async def test_fan_only_maps_to_iot_fan_not_iot_fan_only(self) -> None:
        # HVACMode.FAN_ONLY.value == "fan_only" but the program is iot_fan: a naive
        # "iot_" + value would send iot_fan_only (absent from the enum). This locks
        # the special case explicitly.
        entity, _, start, _, _ = _program_climate()
        await entity.async_set_hvac_mode(HVACMode.FAN_ONLY)
        self.assertEqual("iot_fan", start.sent["program"])
        self.assertNotEqual("iot_fan_only", start.sent["program"])

    async def test_set_hvac_mode_off_sends_stopprogram(self) -> None:
        entity, settings, start, stop, coord = _program_climate()
        await entity.async_set_hvac_mode(HVACMode.OFF)
        # OFF -> stopProgram (mandatory fixed onOffStatus="0" serialized by the engine).
        self.assertEqual(1, stop.send_calls)
        self.assertEqual({"onOffStatus": "0"}, stop.sent)
        self.assertEqual(0, start.send_calls)
        self.assertEqual(0, settings.send_calls)
        self.assertEqual(1, coord.refreshes)

    async def test_turn_off_delegates_to_stopprogram(self) -> None:
        entity, settings, start, stop, _ = _program_climate()
        await entity.async_turn_off()
        self.assertEqual(1, stop.send_calls)
        self.assertEqual(0, start.send_calls)
        self.assertEqual(0, settings.send_calls)

    async def test_set_temperature_uses_settings_not_program(self) -> None:
        entity, settings, start, stop, coord = _program_climate()
        await entity.async_set_temperature(temperature=24)
        self.assertEqual(1, settings.send_calls)
        self.assertEqual("24", settings.sent["tempSel"])
        self.assertEqual(0, start.send_calls)
        self.assertEqual(0, stop.send_calls)
        self.assertEqual(1, coord.refreshes)

    async def test_set_fan_mode_uses_settings_not_program(self) -> None:
        entity, settings, start, stop, _ = _program_climate()
        await entity.async_set_fan_mode("high")  # golden windSpeed high=1
        self.assertEqual(1, settings.send_calls)
        self.assertEqual("1", settings.sent["windSpeed"])
        self.assertEqual(0, start.send_calls)
        self.assertEqual(0, stop.send_calls)

    async def test_mode_absent_from_enum_raises_without_send(self) -> None:
        # startProgram enum lacks iot_dry: requesting DRY must raise
        # program_not_supported and send NOTHING (no silent fallback to settings).
        enum = ["iot_auto", "iot_cool", "iot_heat", "iot_fan", "iot_simple_start"]
        entity, settings, start, stop, coord = _program_climate(enum)
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_set_hvac_mode(HVACMode.DRY)
        self.assertEqual(
            "program_not_supported", getattr(ctx.exception, "translation_key", None)
        )
        self.assertEqual(0, start.send_calls)
        self.assertEqual(0, settings.send_calls)
        self.assertEqual(0, coord.refreshes)

    async def test_program_send_failure_raises_command_error(self) -> None:
        # startProgram send fails -> command_error, no refresh (rollback path).
        settings = RecordingCommand(
            {"tempSel": Param("26"), "windSpeed": Param("5", values=["5", "1"])}
        )
        start = FailingCommand(
            {"onOffStatus": Param("1"), "program": Param("iot_auto", values=_PROGRAM_ENUM)}
        )
        stop = RecordingCommand({"onOffStatus": Param("0")})
        coordinator = FakeCoordinator(
            _ac({"settings": settings, "startProgram": start, "stopProgram": stop})
        )
        entity = climate.HaierClimateEntity(coordinator, "ac-1", FakeClient())
        entity.hass = FakeHass()
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_set_hvac_mode(HVACMode.COOL)
        self.assertEqual(
            "command_error", getattr(ctx.exception, "translation_key", None)
        )
        self.assertEqual(1, start.send_calls)
        self.assertEqual(0, coordinator.refreshes)


class AcKeyBeepOnProgramsTest(unittest.IsolatedAsyncioTestCase):
    """Issue #152: every AC start and stop carries the key beep Home Assistant set.

    maybejoe (2026-12-05): with the beep off, temperature and fan changes were silent
    but a mode change or a power off beeped. The real AC declares `echoStatus` in
    `startProgram` and `stopProgram` too, mandatory with default 0 (dumps of mik
    2026-08-15 and aires 2026-11-09), and those sends carried that 0.
    """

    def _climate(self, echo: str | None, *, declared: bool = True):
        entity, settings, start, stop, coord = _program_climate()
        appliance = coord.data["ac-1"]["appliance"]
        appliance.appliance_type = "AC"
        if echo is not None:
            settings.parameters["echoStatus"] = Param(echo)
        if declared:
            start.parameters["echoStatus"] = Param("0")
            stop.parameters["echoStatus"] = Param("0")
        return entity, settings, start, stop

    async def test_a_mode_change_carries_the_settings_value(self) -> None:
        entity, settings, start, _ = self._climate("1")
        await entity.async_set_hvac_mode(HVACMode.HEAT)
        self.assertEqual("1", start.sent["echoStatus"])
        self.assertEqual("iot_heat", start.sent["program"])
        self.assertEqual(0, settings.send_calls)

    async def test_a_power_off_carries_the_settings_value(self) -> None:
        entity, _, _, stop = self._climate("1")
        await entity.async_set_hvac_mode(HVACMode.OFF)
        self.assertEqual({"onOffStatus": "0", "echoStatus": "1"}, stop.sent)

    async def test_a_power_on_carries_the_settings_value(self) -> None:
        entity, _, start, _ = self._climate("1")
        await entity.async_turn_on()
        self.assertEqual(
            {"onOffStatus": "1", "program": "iot_simple_start", "echoStatus": "1"},
            start.sent,
        )

    async def test_a_temperature_with_a_mode_carries_the_settings_value(self) -> None:
        entity, _, start, _ = self._climate("1")
        start.parameters["tempSel"] = Param("26")
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.HEAT)
        self.assertEqual("1", start.sent["echoStatus"])
        self.assertEqual("24", start.sent["tempSel"])

    async def test_the_default_goes_out_while_home_assistant_never_set_it(self) -> None:
        entity, _, _, stop = self._climate("0")
        await entity.async_set_hvac_mode(HVACMode.OFF)
        self.assertEqual("0", stop.sent["echoStatus"])

    async def test_a_command_without_the_key_is_sent_as_before(self) -> None:
        entity, _, start, stop = self._climate("1", declared=False)
        await entity.async_set_hvac_mode(HVACMode.OFF)
        self.assertEqual({"onOffStatus": "0"}, stop.sent)
        await entity.async_set_hvac_mode(HVACMode.COOL)
        self.assertNotIn("echoStatus", start.sent)

    def _late_write(self, entity, settings) -> None:
        """A key beep write landing between the request and the send (review of PR #159).

        Runs on the client side, right before the send coroutine, as the switch's own
        send does when a scene sets the beep and the mode in the same moment.
        """
        class _Client(FakeClient):
            def run_command_sync(self, coro) -> None:
                settings.parameters["echoStatus"].value = "1"
                super().run_command_sync(coro)

        entity._client = _Client()

    async def test_a_mode_change_sends_the_beep_written_after_it_was_asked(self) -> None:
        entity, settings, start, _ = self._climate("0")
        self._late_write(entity, settings)
        await entity.async_set_hvac_mode(HVACMode.HEAT)
        self.assertEqual("1", start.sent["echoStatus"])

    async def test_a_power_off_sends_the_beep_written_after_it_was_asked(self) -> None:
        entity, settings, _, stop = self._climate("0")
        self._late_write(entity, settings)
        await entity.async_set_hvac_mode(HVACMode.OFF)
        self.assertEqual("1", stop.sent["echoStatus"])

    async def test_a_temperature_start_sends_the_beep_written_after_it_was_asked(self) -> None:
        entity, settings, start, _ = self._climate("0")
        start.parameters["tempSel"] = Param("26")
        self._late_write(entity, settings)
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.HEAT)
        self.assertEqual(("1", "24"), (start.sent["echoStatus"], start.sent["tempSel"]))

    def test_the_mapping_is_read_when_walked_with_extra_on_top(self) -> None:
        from custom_components.addhon import ac_command

        _, settings, start, _ = self._climate("0")
        appliance = types.SimpleNamespace(
            commands={"settings": settings, "startProgram": start}, appliance_type="AC"
        )
        start.parameters["tempSel"] = Param("26")
        lazy = ac_command.program_settings(appliance, None, extra={"tempSel": "24"})
        settings.parameters["echoStatus"].value = "1"
        self.assertEqual({"echoStatus": "1", "tempSel": "24"}, dict(lazy))
        over = ac_command.program_settings(appliance, None, extra={"echoStatus": "0"})
        self.assertEqual({"echoStatus": "0", "tempSel": "26"}, dict(over))
        self.assertEqual(["tempSel", "echoStatus"], list(over))

    async def test_another_appliance_type_sends_the_power_off_alone(self) -> None:
        entity, _, _, stop = self._climate("1")
        entity.coordinator.data["ac-1"]["appliance"].appliance_type = "WC"
        await entity.async_set_hvac_mode(HVACMode.OFF)
        self.assertEqual({"onOffStatus": "0"}, stop.sent)


class AcProgramsKeepTheUnitSettingsTest(unittest.IsolatedAsyncioTestCase):
    """Issue #160: a start or a stop keeps the unit's settings instead of the defaults.

    SusoINC (AS35SBBHRA-MB, 2026-12-06): every `startProgram` and `stopProgram` went
    out with the schema defaults (louvre 5, setpoint 22, fan auto) over a unit set to
    louvre 7. A stop now carries `onOffStatus` alone, as the app sends it; a start
    carries every free programme parameter at its `settings` value.
    """

    def _climate(self, settings_extra: dict, start_extra: dict, stop_extra=None):
        entity, settings, start, stop, coord = _program_climate()
        appliance = coord.data["ac-1"]["appliance"]
        appliance.appliance_type = "AC"
        settings.parameters.update(settings_extra)
        start.parameters.update(start_extra)
        stop.parameters.update(stop_extra or {})
        return entity, settings, start, stop, appliance

    async def test_a_mode_change_keeps_louvre_setpoint_and_fan(self) -> None:
        # Every settings value differs from the programme's own, so one left out shows.
        entity, _, start, _, _ = self._climate(
            {
                "windDirectionVertical": Param("7", values=["1", "2", "3", "4", "5", "6", "7", "8"]),
                "windSpeed": Param("2", values=["1", "2", "3", "5"]),
            },
            {
                "windDirectionVertical": Param("5", values=["1", "2", "3", "4", "5", "6", "7", "8"]),
                "tempSel": Param("22"),
                "windSpeed": Param("5", values=["1", "2", "3", "5"]),
            },
        )
        await entity.async_set_hvac_mode(HVACMode.HEAT)
        self.assertEqual(
            ("7", "26", "2"),
            (start.sent["windDirectionVertical"], start.sent["tempSel"], start.sent["windSpeed"]),
        )

    async def test_a_power_on_resumes_the_last_mode(self) -> None:
        entity, _, start, _, _ = self._climate(
            {"machMode": Param("4", values=["0", "1", "2", "4", "6"])},
            {"machMode": Param("0", values=["0", "1", "2", "4", "6"])},
        )
        await entity.async_turn_on()
        self.assertEqual(("iot_simple_start", "4"), (start.sent["program"], start.sent["machMode"]))

    async def test_onoffstatus_is_never_copied(self) -> None:
        entity, _, start, _, _ = self._climate(
            {"onOffStatus": Param("0")}, {"onOffStatus": Param("1", values=["0", "1"])}
        )
        await entity.async_turn_on()
        self.assertEqual("1", start.sent["onOffStatus"])

    async def test_a_start_never_turns_self_clean_on(self) -> None:
        entity, _, start, _, _ = self._climate(
            {"selfCleaningStatus": Param("1"), "selfCleaning56Status": Param("1")},
            {"selfCleaningStatus": Param("1"), "selfCleaning56Status": Param("1")},
        )
        await entity.async_turn_on()
        self.assertEqual(
            ("0", "0"),
            (start.sent["selfCleaningStatus"], start.sent["selfCleaning56Status"]),
        )

    # Values the programme refuses (louvre, off-grid setpoint, rule cascades) are
    # decided by the real setters: tests/test_ac_program_settings.py.

    async def test_fixed_and_ancillary_parameters_are_left_alone(self) -> None:
        from custom_components.addhon.client.engine.parameter.fixed import HonParameterFixed

        ancillary = Param("0", values=["0", "1"])
        ancillary.group = "ancillaryParameters"
        entity, _, start, _, _ = self._climate(
            {"ecoMode": Param("1")},
            {
                "machMode": HonParameterFixed("machMode", {"fixedValue": "4"}, "parameters"),
                "ecoMode": ancillary,
            },
        )
        await entity.async_set_hvac_mode(HVACMode.HEAT)
        self.assertEqual(("4", "0"), (start.sent["machMode"], start.sent["ecoMode"]))

    async def test_a_power_off_sends_onoffstatus_alone(self) -> None:
        entity, _, _, stop, _ = self._climate(
            {"windDirectionVertical": Param("7")},
            {},
            {"windDirectionVertical": Param("5"), "tempSel": Param("22")},
        )
        await entity.async_set_hvac_mode(HVACMode.OFF)
        self.assertEqual({"onOffStatus": "0"}, stop.sent)

    async def test_a_power_off_mirrors_only_what_went_out(self) -> None:
        entity, _, _, _, appliance = self._climate({}, {})
        mirrored = []
        appliance.sync_payload_to_params = mirrored.append
        await entity.async_set_hvac_mode(HVACMode.OFF)
        self.assertEqual([{"onOffStatus": "0"}], mirrored)

    async def test_a_refused_power_off_is_command_rejected(self) -> None:
        from custom_components.addhon.client.engine.exceptions import ApiError
        from custom_components.addhon import ac_command

        entity, _, _, stop, appliance = self._climate({}, {})

        async def _refuse(params) -> None:
            raise ApiError("Can't send command")

        stop.send_exact = _refuse
        with self.assertRaises(HomeAssistantError) as ctx:
            await ac_command.async_send_ac_stop(FakeHass(), FakeClient(), appliance)
        self.assertEqual("command_rejected", ctx.exception.translation_key)


class AcModeAskedDuringASendTest(unittest.IsolatedAsyncioTestCase):
    """PR #162 review: the mode asked is compared with the state the send in flight leaves."""

    async def _mode_and_setpoint_during(self, first: HVACMode, on: str, asked: HVACMode) -> tuple:
        """`climate.set_temperature` 25 with mode `asked` while `first` awaits its answer.

        The entity reads the snapshot Home Assistant holds, built before `first` went out.
        """
        from custom_components.addhon.hon_client import _get_attributes
        from tests.test_ac_program_settings import (
            _answer_until_done,
            _AwaitingHass,
            _hold_answers,
            _LoopClient,
            _settle,
            _shadow,
            _shown,
            _start,
            _stop,
            _unit,
        )

        appliance, connection = await _unit(
            _start(mach_mode_free=False), "iot_heat", {}, stopProgram=_stop())
        _shadow(appliance, onOffStatus=on, machMode="4", tempSel="22")
        answers, client = _hold_answers(appliance), _LoopClient()

        uid = appliance.unique_id
        entity = climate.HaierClimateEntity(FakeCoordinator({uid: {
            "type": "AC", "name": "AC", "appliance": appliance,
            "attributes": _get_attributes(appliance), "settings": {},
        }}), uid, client)
        entity.hass = _AwaitingHass(client)
        sends = [asyncio.ensure_future(
            entity.async_set_hvac_mode(first))]
        await _settle()
        sends.append(asyncio.ensure_future(
            entity.async_set_temperature(temperature=25, hvac_mode=asked)))
        await _answer_until_done(answers, sends)
        await asyncio.gather(*sends)
        return (
            [post["commandName"] for post in connection.posts],
            _shown(appliance, "onOffStatus", "tempSel"),
        )

    async def test_a_mode_asked_during_a_power_off_starts_the_unit(self) -> None:
        self.assertEqual(
            (["stopProgram", "startProgram"], ("1", "25")),
            await self._mode_and_setpoint_during(HVACMode.OFF, "1", HVACMode.HEAT),
        )

    async def test_off_asked_during_a_start_turns_the_unit_off(self) -> None:
        self.assertEqual(
            (["startProgram", "settings", "stopProgram"], ("0", "25")),
            await self._mode_and_setpoint_during(HVACMode.HEAT, "0", HVACMode.OFF),
        )


class AcActionsKeepTheirOrderTest(unittest.IsolatedAsyncioTestCase):
    """PR #162 review: an action picks its command in its own place in line.

    Through the entities, the real engine and one client loop: the state read is the one
    the previous action left, and an action asked later never goes out first.
    """

    async def _run(self, *actions, settle: bool = True, cancel_first: bool = False) -> tuple:
        """Every action asked while the first awaits its answer; with `settle` off, all
        at once; with `cancel_first`, the first is cancelled before the others are asked.
        Returns the commands sent, the state shown and each action's outcome."""
        from custom_components.addhon import hon_commands, switch
        from custom_components.addhon.hon_client import _get_attributes
        from tests import test_ac_program_settings as engine

        connection = engine._Connection({
            **engine._catalog(), "stopProgram": engine._stop(), "settings": engine._settings()})
        appliance = await engine._appliance(connection)
        engine._shadow(appliance, onOffStatus="1", machMode="1", tempSel="22", windSpeed="5")
        answers, client = engine._hold_answers(appliance), engine._LoopClient()
        uid = appliance.unique_id
        coordinator = FakeCoordinator({uid: {
            "type": "AC", "name": "AC", "appliance": appliance,
            "attributes": _get_attributes(appliance), "settings": {},
        }})
        unit = climate.HaierClimateEntity(coordinator, uid, client)
        eco = switch.HonAcEcoModeSwitch(coordinator, uid, client)
        unit.hass = eco.hass = engine._AwaitingHass(client)
        sends = []
        for action in actions:
            sends.append(asyncio.ensure_future(action(unit, eco)))
            if settle:
                await engine._settle()
            if cancel_first and len(sends) == 1:
                sends[0].cancel()
        await engine._settle()
        self.assertEqual(1, len(connection.posts))
        await engine._answer_until_done(answers, sends)
        outcomes = await asyncio.gather(*sends, return_exceptions=True)
        self.assertEqual({}, hon_commands._ACTION_TURNS)
        return (
            [(post.get("programName") or post["commandName"]).rsplit(".", 1)[-1]
             for post in connection.posts],
            engine._shown(appliance, "onOffStatus", "machMode"),
            outcomes,
        )

    async def test_a_power_off_asked_after_eco_goes_out_after_it(self) -> None:
        sent, shown, _ = await self._run(
            lambda unit, eco: unit.async_set_temperature(temperature=24),
            lambda unit, eco: eco.async_turn_on(),
            lambda unit, eco: unit.async_set_hvac_mode(HVACMode.OFF),
        )
        self.assertEqual(["settings", "IOT_COOL", "stopProgram"], sent)
        self.assertEqual(("0", "1"), shown)

    async def test_a_power_off_asked_after_a_mode_and_setpoint_goes_out_after_it(self) -> None:
        sent, shown, _ = await self._run(
            lambda unit, eco: unit.async_set_temperature(temperature=24),
            lambda unit, eco: unit.async_set_temperature(
                temperature=25, hvac_mode=HVACMode.HEAT),
            lambda unit, eco: unit.async_set_hvac_mode(HVACMode.OFF),
        )
        self.assertEqual(["settings", "IOT_HEAT", "stopProgram"], sent)
        self.assertEqual(("0", "4"), shown)

    async def test_eco_asked_at_once_with_a_mode_change_follows_the_new_mode(self) -> None:
        sent, shown, _ = await self._run(
            lambda unit, eco: unit.async_set_hvac_mode(HVACMode.HEAT),
            lambda unit, eco: eco.async_turn_on(),
            settle=False,
        )
        self.assertEqual(["IOT_HEAT", "IOT_HEAT"], sent)
        self.assertEqual(("1", "4"), shown)

    async def test_eco_asked_at_once_with_a_power_off_leaves_the_unit_off(self) -> None:
        sent, shown, outcomes = await self._run(
            lambda unit, eco: unit.async_set_hvac_mode(HVACMode.OFF),
            lambda unit, eco: eco.async_turn_on(),
            settle=False,
        )
        self.assertEqual((["stopProgram"], ("0", "1")), (sent, shown))
        self.assertEqual("program_not_supported", outcomes[1].translation_key)

    async def test_a_setpoint_asked_after_a_waiting_eco_goes_out_after_it(self) -> None:
        sent, _, _ = await self._run(
            lambda unit, eco: unit.async_set_hvac_mode(HVACMode.HEAT),
            lambda unit, eco: eco.async_turn_on(),
            lambda unit, eco: unit.async_set_temperature(temperature=24),
        )
        self.assertEqual(["IOT_HEAT", "IOT_HEAT", "settings"], sent)

    async def test_eco_after_a_cancelled_power_off_leaves_the_unit_off(self) -> None:
        # A script restarted while its power off was in flight: the send goes on.
        sent, shown, outcomes = await self._run(
            lambda unit, eco: unit.async_set_hvac_mode(HVACMode.OFF),
            lambda unit, eco: eco.async_turn_on(),
            cancel_first=True,
        )
        self.assertEqual((["stopProgram"], ("0", "1")), (sent, shown))
        self.assertIsInstance(outcomes[0], asyncio.CancelledError)
        self.assertEqual("program_not_supported", outcomes[1].translation_key)

    async def test_a_mode_after_a_cancelled_power_off_starts_the_unit(self) -> None:
        sent, shown, _ = await self._run(
            lambda unit, eco: unit.async_set_hvac_mode(HVACMode.OFF),
            lambda unit, eco: unit.async_set_temperature(
                temperature=25, hvac_mode=HVACMode.COOL),
            cancel_first=True,
        )
        self.assertEqual((["stopProgram", "IOT_COOL"], ("1", "1")), (sent, shown))

    async def test_the_read_after_a_mode_and_setpoint_holds_nobody(self) -> None:
        from custom_components.addhon import hon_commands

        held = []

        async def _set(unit, eco) -> None:
            async def _refresh() -> None:
                held.append(dict(hon_commands._ACTION_TURNS))

            unit._async_request_command_refresh = _refresh
            await unit.async_set_temperature(temperature=25, hvac_mode=HVACMode.OFF)

        sent, _, _ = await self._run(_set)
        self.assertEqual(["settings", "stopProgram"], sent)
        self.assertEqual([{}], held)

    async def test_off_after_a_setpoint_takes_one_place_in_line(self) -> None:
        # The setpoint, then the power off, within one action: no wait on itself.
        sent, shown, outcomes = await self._run(
            lambda unit, eco: unit.async_set_temperature(
                temperature=25, hvac_mode=HVACMode.OFF),
        )
        self.assertEqual((["settings", "stopProgram"], ("0", "1")), (sent, shown))
        self.assertEqual([None], outcomes)


class AcClimateProgramWinsOverSettingsTest(unittest.IsolatedAsyncioTestCase):
    """A model declaring BOTH surfaces must still drive power/mode via programs.

    The AS35 family exposes onOffStatus/machMode inside `settings` AND a full
    startProgram/stopProgram pair. The gate used to read that as "settings-based"
    and route power/mode into `settings`, which the official app never does on a
    RAC: there, ON is startProgram, OFF is stopProgram and a mode change is just
    another startProgram.

    The divergence is not cosmetic. The cloud tracks the appliance's active
    program from the last program command; a `settings` write updates values but
    leaves that pointer untouched. On a unit driven only from Home Assistant the
    pointer therefore keeps naming whatever program was last started by some other
    channel, and the app renders the program screen from that stale schema node --
    empty fan list, temperature picker collapsed to 0, `Fissa(NaN)` for the vertical
    louvre. Observed on two units in the wild; see
    apk/analysis/ac-power-mode-and-winddir-rendering.md.

    temp/fan stay on `settings` in both models and are covered above.
    """

    async def test_turn_on_uses_startprogram(self) -> None:
        entity, settings, start, stop, coord = _program_climate(with_onoff=True)
        await entity.async_turn_on()
        self.assertEqual(1, start.send_calls)
        self.assertEqual(
            {"onOffStatus": "1", "program": "iot_simple_start"}, start.sent
        )
        self.assertEqual(0, settings.send_calls)
        self.assertEqual(0, stop.send_calls)
        self.assertEqual(1, coord.refreshes)

    async def test_set_mode_uses_startprogram(self) -> None:
        entity, settings, start, stop, _ = _program_climate(with_onoff=True)
        await entity.async_set_hvac_mode(HVACMode.HEAT)
        self.assertEqual(1, start.send_calls)
        self.assertEqual({"onOffStatus": "1", "program": "iot_heat"}, start.sent)
        self.assertEqual(0, settings.send_calls)
        self.assertEqual(0, stop.send_calls)

    async def test_off_uses_stopprogram(self) -> None:
        entity, settings, start, stop, _ = _program_climate(with_onoff=True)
        await entity.async_set_hvac_mode(HVACMode.OFF)
        self.assertEqual(1, stop.send_calls)
        self.assertEqual({"onOffStatus": "0"}, stop.sent)
        self.assertEqual(0, settings.send_calls)
        self.assertEqual(0, start.send_calls)

    async def test_settings_only_model_keeps_settings_path(self) -> None:
        # The gate now keys on startProgram alone, so a model WITHOUT it must still
        # write power/mode into `settings` -- otherwise this change would silently
        # break every AC that has no program surface at all.
        entity, settings, _ = _climate(
            {"onOffStatus": Param("0"), "machMode": Param("0")}
        )
        await entity.async_turn_on()
        self.assertEqual(1, settings.send_calls)
        self.assertEqual("1", settings.sent["onOffStatus"])


class AcClimateReadPathTest(unittest.IsolatedAsyncioTestCase):
    """hvac_mode / fan_mode read semantics: never report a value outside the
    advertised capability list (HA logs 'is not a valid option' and ignores it).
    A current value that is unmapped, or mapped but not advertised, -> None.
    """

    async def test_an_off_grid_target_is_shown_on_the_device_grid(self) -> None:
        # Decision F3 of 2026-10-06: HA's dial derives the next setpoint from the
        # STATE, so an off-grid shadow reading (23.2 on a step-1 range) turned every
        # +/- into a request the Range setter refuses. Shown on the grid, as the
        # water heater already does; what is sent stays exactly what is asked.
        entity, _, _ = _climate(
            {"tempSel": RangeParam("23", mn=16, mx=30, step=1)},
            attributes={"settings.tempSel": "23.2"},
        )
        self.assertEqual(23.0, entity.target_temperature)

    async def test_both_temperature_apis_read_the_same(self) -> None:
        # Issue #144: the `native_*` names for Home Assistant 2026.11, which uses them
        # without a deprecation warning where the class itself provides both; the old
        # names for the releases before it.
        entity, _, _ = _climate(
            {"tempSel": RangeParam("23", mn=16, mx=30, step=1)},
            attributes={"settings.tempSel": "23.2", "tempIndoor": "21.5"},
        )
        self.assertEqual(23.0, entity.native_target_temperature)
        self.assertEqual(entity.native_target_temperature, entity.target_temperature)
        self.assertEqual(21.5, entity.native_current_temperature)
        self.assertEqual(entity.native_current_temperature, entity.current_temperature)
        members = vars(climate.HaierClimateEntity)
        for old, native in (
            ("_attr_temperature_unit", "_attr_native_temperature_unit"),
            ("current_temperature", "native_current_temperature"),
            ("target_temperature", "native_target_temperature"),
        ):
            self.assertIn(old, members)
            self.assertIn(native, members)

    async def test_a_half_degree_grid_keeps_its_half_degrees(self) -> None:
        entity, _, _ = _climate(
            {"tempSel": RangeParam("22", mn=16, mx=30, step=0.5)},
            attributes={"settings.tempSel": "22.7"},
        )
        self.assertEqual(22.5, entity.target_temperature)
        on_grid, _, _ = _climate(
            {"tempSel": RangeParam("22", mn=16, mx=30, step=0.5)},
            attributes={"settings.tempSel": "22.5"},
        )
        self.assertEqual(22.5, on_grid.target_temperature)

    async def test_without_a_device_grid_the_target_is_shown_as_published(self) -> None:
        # The fallback range is a UI guess, not the device's grid: never snap to it.
        entity, _, _ = _climate(
            {"tempSel": Param("23")}, attributes={"settings.tempSel": "23.2"}
        )
        self.assertEqual(23.2, entity.target_temperature)

    async def test_hvac_mode_valid_mapped_and_advertised(self) -> None:
        entity, _, _ = _climate(
            {"machMode": Param("1", values=["0", "1", "2", "4", "6"])},
            attributes={"settings.onOffStatus": "1", "settings.machMode": "1"},
        )
        self.assertEqual(HVACMode.COOL, entity.hvac_mode)

    async def test_hvac_mode_unmapped_raw_returns_none(self) -> None:
        # Cloud reports a machMode code not in AC_MODE_MAP (e.g. "3"): report
        # unknown instead of guessing COOL (which HA would then reject).
        entity, _, _ = _climate(
            {"machMode": Param("1", values=["0", "1", "2", "4", "6"])},
            attributes={"settings.onOffStatus": "1", "settings.machMode": "3"},
        )
        self.assertIsNone(entity.hvac_mode)

    async def test_hvac_mode_mapped_but_not_advertised_returns_none(self) -> None:
        # Device exposes only AUTO+DRY; a current machMode of "1" (cool) is mapped
        # but is NOT in the advertised list -> None (no HA "not a valid option").
        entity, _, _ = _climate(
            {"machMode": Param("0", values=["0", "2"])},
            attributes={"settings.onOffStatus": "1", "settings.machMode": "1"},
        )
        self.assertNotIn(HVACMode.COOL, entity._attr_hvac_modes)
        self.assertIsNone(entity.hvac_mode)

    async def test_hvac_mode_off_wins_over_unmapped(self) -> None:
        # onOffStatus=0 -> OFF regardless of an unmapped machMode.
        entity, _, _ = _climate(
            {"machMode": Param("1", values=["0", "1"])},
            attributes={"settings.onOffStatus": "0", "settings.machMode": "3"},
        )
        self.assertEqual(HVACMode.OFF, entity.hvac_mode)

    async def test_hvac_mode_missing_machmode_returns_none(self) -> None:
        # Powered on (onOffStatus=1) but settings.machMode is ABSENT entirely: report
        # unknown (None), not a guessed COOL. This is the separate branch from the
        # unmapped/non-advertised cases -- the old code defaulted a missing machMode to
        # "1" (COOL).
        entity, _, _ = _climate(
            {"machMode": Param("1", values=["0", "1", "2", "4", "6"])},
            attributes={"settings.onOffStatus": "1"},  # no settings.machMode
        )
        self.assertIsNone(entity.hvac_mode)

    async def test_fan_mode_valid_returns_speed(self) -> None:
        entity, _, _ = _climate(
            {"windSpeed": Param("5", values=["5", "3", "2", "1"])},
            attributes={"settings.windSpeed": "3"},
        )
        self.assertEqual("low", entity.fan_mode)

    async def test_fan_mode_unmapped_raw_returns_none(self) -> None:
        # windSpeed "0" is not in AC_FAN_MAP -> None instead of guessing "auto".
        entity, _, _ = _climate(
            {"windSpeed": Param("5", values=["5", "3", "2", "1"])},
            attributes={"settings.windSpeed": "0"},
        )
        self.assertIsNone(entity.fan_mode)

    async def test_fan_mode_mapped_but_not_advertised_returns_none(self) -> None:
        # Device exposes only auto+high; a current "3" (low) is mapped but not
        # advertised -> None.
        entity, _, _ = _climate(
            {"windSpeed": Param("5", values=["5", "1"])},
            attributes={"settings.windSpeed": "3"},
        )
        self.assertNotIn("low", entity._attr_fan_modes)
        self.assertIsNone(entity.fan_mode)


class AcSwitchWritePathTest(unittest.IsolatedAsyncioTestCase):
    """switch.HonSettingsSwitch send semantics."""

    _DESC = switch.HonSettingsSwitchDescription(key="eco", param="echoStatus", icon="mdi:leaf")

    def _switch(self, params: dict, attributes: dict | None = None, *, failing=False):
        cmd = (FailingCommand if failing else RecordingCommand)(params)
        coordinator = FakeCoordinator(_ac({"settings": cmd}, attributes))
        entity = switch.HonSettingsSwitch(coordinator, "ac-1", self._DESC, FakeClient())
        entity.hass = FakeHass()
        return entity, cmd, coordinator

    async def test_turn_on_sends_1(self) -> None:
        entity, cmd, coord = self._switch({"echoStatus": Param("0")})
        await entity.async_turn_on()
        self.assertEqual({"echoStatus": "1"}, cmd.sent)
        self.assertEqual(1, cmd.send_calls)
        self.assertEqual(1, coord.refreshes)

    async def test_turn_off_sends_0(self) -> None:
        entity, cmd, _ = self._switch({"echoStatus": Param("1")})
        await entity.async_turn_off()
        self.assertEqual({"echoStatus": "0"}, cmd.sent)

    async def test_is_on_reads_param(self) -> None:
        desc = switch.HonSettingsSwitchDescription(
            key="mute", param="muteStatus", icon="mdi:volume-off"
        )

        def make(params, attributes):
            coordinator = FakeCoordinator(_ac({"settings": RecordingCommand(params)}, attributes))
            return switch.HonSettingsSwitch(coordinator, "ac-1", desc, FakeClient())

        on = make({"muteStatus": Param("1")}, {"muteStatus": "1"})
        off = make({"muteStatus": Param("0")}, {"muteStatus": "0"})
        # not mirrored into the shadow -> honest unknown (we do NOT fall back to the
        # command value, which the device never refreshes per poll and would be stale)
        absent = make({"muteStatus": Param("0")}, {})
        self.assertIs(True, on.is_on)
        self.assertIs(False, off.is_on)
        self.assertIsNone(absent.is_on)

    async def test_echo_status_reads_the_command_not_the_stale_shadow(self) -> None:
        # Issue #152: the AC shadow keeps echoStatus at a frozen 0 after a delivered
        # write, and the engine no longer copies it into `settings`, so the command
        # holds what Home Assistant last wrote and is what the switch shows.
        written, _, _ = self._switch({"echoStatus": Param("1")}, {"echoStatus": "0"})
        default, _, _ = self._switch({"echoStatus": Param("0")}, {"echoStatus": "1"})
        self.assertIs(True, written.is_on)
        self.assertIs(False, default.is_on)

    async def test_echo_status_without_settings_param_is_unknown(self) -> None:
        entity, _, _ = self._switch({}, {"echoStatus": "1"})
        self.assertIsNone(entity.is_on)

    async def test_send_failure_rolls_back(self) -> None:
        entity, cmd, _ = self._switch({"echoStatus": Param("0")}, failing=True)
        with self.assertRaises(HomeAssistantError):
            await entity.async_turn_on()
        self.assertEqual(1, cmd.send_calls)
        self.assertEqual("0", cmd.parameters["echoStatus"].value)

    async def test_set_param_client_none_raises(self) -> None:
        cmd = RecordingCommand({"echoStatus": Param("0")})
        coordinator = FakeCoordinator(_ac({"settings": cmd}))
        entity = switch.HonSettingsSwitch(coordinator, "ac-1", self._DESC, None)
        entity.hass = FakeHass()
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_turn_on()
        self.assertEqual(
            "appliance_or_client_unavailable",
            getattr(ctx.exception, "translation_key", None),
        )
        self.assertEqual(0, cmd.send_calls)

    async def test_reraises_domain_error_unchanged(self) -> None:
        cmd = DomainErrorCommand({"echoStatus": Param("0")}, key="inner_sw")
        coordinator = FakeCoordinator(_ac({"settings": cmd}))
        entity = switch.HonSettingsSwitch(coordinator, "ac-1", self._DESC, FakeClient())
        entity.hass = FakeHass()
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_turn_on()
        self.assertEqual("inner_sw", getattr(ctx.exception, "translation_key", None))


class AcKeyBeepSwitchTest(unittest.IsolatedAsyncioTestCase):
    """The AC key beep switch (`echoStatus`) is inverted (issue #152).

    On the reporter's AS35XCAHRA (2026-12-01) `echoStatus` 1 silences the unit and 0
    lets it beep, so "Key beep" on must send 0. The description is taken from the real
    switch table, not rebuilt here, so a lost `inverted` flag fails these tests.
    """

    _DESC = next(d for d in switch._AC_SWITCHES if d.param == "echoStatus")

    def _switch(self, params: dict, attributes: dict | None = None):
        cmd = RecordingCommand(params)
        coordinator = FakeCoordinator(_ac({"settings": cmd}, attributes))
        entity = switch.HonSettingsSwitch(coordinator, "ac-1", self._DESC, FakeClient())
        entity.hass = FakeHass()
        return entity, cmd

    def test_description_is_inverted_and_keeps_its_unique_id_key(self) -> None:
        self.assertTrue(self._DESC.inverted)
        self.assertEqual("eco", self._DESC.key)

    def test_only_echo_status_is_inverted(self) -> None:
        inverted = [d.param for d in switch._AC_SWITCHES if d.inverted]
        self.assertEqual(["echoStatus"], inverted)

    async def test_turn_on_sends_0(self) -> None:
        entity, cmd = self._switch({"echoStatus": Param("1")})
        await entity.async_turn_on()
        self.assertEqual({"echoStatus": "0"}, cmd.sent)

    async def test_turn_off_sends_1(self) -> None:
        entity, cmd = self._switch({"echoStatus": Param("0")})
        await entity.async_turn_off()
        self.assertEqual({"echoStatus": "1"}, cmd.sent)

    async def test_is_on_when_the_command_holds_0(self) -> None:
        # The command, not the frozen shadow, is read (issue #152); after a reload it
        # holds the schema default 0, the unit's factory beep, so the switch reads on.
        beeping, _ = self._switch({"echoStatus": Param("0")}, {"echoStatus": "1"})
        silent, _ = self._switch({"echoStatus": Param("1")}, {"echoStatus": "0"})
        self.assertIs(True, beeping.is_on)
        self.assertIs(False, silent.is_on)

    async def test_unknown_stays_unknown(self) -> None:
        entity, _ = self._switch({}, {"echoStatus": "1"})
        self.assertIsNone(entity.is_on)

    async def test_a_value_other_than_0_or_1_is_unknown(self) -> None:
        # Read as "not 1" it would become on through the inversion (Sourcery, PR #157).
        entity, _ = self._switch({"echoStatus": Param("2")}, {"echoStatus": "2"})
        self.assertIsNone(entity.is_on)

    async def _restarted(self, stored, params=None, attributes=None):
        """The switch as Home Assistant adds it again, with `stored` as its restore data."""
        entity, cmd = self._switch(params or {"echoStatus": Param("0")}, attributes)

        class _Stored:
            def as_dict(self):
                return stored

        async def _last():
            return None if stored is None else _Stored()

        with mock.patch.object(entity, "async_get_last_extra_data", _last):
            await entity.async_added_to_hass()
        return entity, cmd

    async def test_a_written_value_is_kept_for_the_next_start(self) -> None:
        entity, _ = self._switch({"echoStatus": Param("0")})
        self.assertIsNone(entity.extra_restore_state_data)
        await entity.async_turn_off()
        self.assertEqual({"written": "1"}, entity.extra_restore_state_data.as_dict())

    async def test_a_failed_send_keeps_nothing(self) -> None:
        cmd = FailingCommand({"echoStatus": Param("0")})
        entity = switch.HonSettingsSwitch(
            FakeCoordinator(_ac({"settings": cmd})), "ac-1", self._DESC, FakeClient()
        )
        entity.hass = FakeHass()
        with self.assertRaises(HomeAssistantError):
            await entity.async_turn_off()
        self.assertIsNone(entity.extra_restore_state_data)

    async def test_the_restored_value_goes_back_into_the_command(self) -> None:
        # Sourcery, PR #157: after a restart the command held the schema default 0, so
        # the switch read on and the next settings send turned the beep back on.
        entity, cmd = await self._restarted({"written": "1"}, attributes={"echoStatus": "0"})
        self.assertEqual("1", cmd.parameters["echoStatus"].value)
        self.assertIs(False, entity.is_on)
        self.assertEqual({"written": "1"}, entity.extra_restore_state_data.as_dict())

    async def test_nothing_stored_leaves_the_default(self) -> None:
        entity, cmd = await self._restarted(None)
        self.assertEqual("0", cmd.parameters["echoStatus"].value)
        self.assertIsNone(entity.extra_restore_state_data)

    async def test_a_malformed_stored_value_is_ignored(self) -> None:
        entity, cmd = await self._restarted({"written": "2"})
        self.assertEqual("0", cmd.parameters["echoStatus"].value)
        self.assertIsNone(entity.extra_restore_state_data)

    async def test_a_synced_switch_restores_nothing(self) -> None:
        desc = switch.HonSettingsSwitchDescription(key="mute", param="muteStatus")
        cmd = RecordingCommand({"muteStatus": Param("0")})
        entity = switch.HonSettingsSwitch(
            FakeCoordinator(_ac({"settings": cmd}, {"muteStatus": "0"})), "ac-1", desc, FakeClient()
        )
        entity.hass = FakeHass()

        async def _last():
            raise AssertionError("a synced switch must not read restore data")

        with mock.patch.object(entity, "async_get_last_extra_data", _last):
            await entity.async_added_to_hass()
        await entity.async_turn_on()
        self.assertIsNone(entity.extra_restore_state_data)

    async def test_a_plain_switch_reads_a_value_other_than_0_or_1_as_unknown(self) -> None:
        desc = switch.HonSettingsSwitchDescription(key="mute", param="muteStatus")
        coordinator = FakeCoordinator(
            _ac({"settings": RecordingCommand({"muteStatus": Param("0")})}, {"muteStatus": "2"})
        )
        entity = switch.HonSettingsSwitch(coordinator, "ac-1", desc, FakeClient())
        self.assertIsNone(entity.is_on)


class SettingsSwitchChannelTest(unittest.IsolatedAsyncioTestCase):
    """Which appliances still put the WHOLE `settings` group on the wire.

    `HonSettingsSwitch` grew a second write channel for the cooker hood (#83),
    whose `settings` group also carries clock fields the device never mirrors back
    -- a full-group send reset the hood's clock on every toggle. The wine cooler's
    light moved to it too, as the app sends it. The air conditioner must be
    untouched by that change: its toggles have always transmitted every parameter
    of the group, and it NEEDS to, because `ac_command.sanitize_wind_direction` repairs sibling
    parameters on the way out and a sparse payload would drop the repair on the
    floor -- the cloud then rejects the whole command (the reason that sanitizer
    exists at all).

    The EXACT key set is asserted, not merely the toggled one: a switch quietly
    moved to the dispatcher would send a single key and satisfy every other
    assertion in this file. `FakeClient` implements only the legacy
    `run_command_sync`, so such a move also fails loudly instead of silently.
    """

    class _Entry:
        def __init__(self) -> None:
            self.entry_id = "entry-1"
            self.options: dict = {}

    @staticmethod
    def _data(app_type: str, appliance_id: str, command) -> dict:
        return {
            appliance_id: {
                "type": app_type,
                "name": app_type,
                "appliance": types.SimpleNamespace(commands={"settings": command}),
                "attributes": {},
                "settings": {},
            }
        }

    async def _switches(self, app_type: str, appliance_id: str, params: dict):
        """Every settings switch the SHIPPED table gives this appliance.

        Built through the real platform setup so the descriptions are the ones the
        integration ships, not a copy written here that could keep passing after
        the table moved on.
        """
        from custom_components.addhon.const import DOMAIN

        command = RecordingCommand(params)
        coordinator = FakeCoordinator(self._data(app_type, appliance_id, command))
        hass = FakeHass(
            {DOMAIN: {"entry-1": {"coordinator": coordinator, "client": FakeClient()}}}
        )
        added: list = []
        await switch.async_setup_entry(hass, self._Entry(), added.extend)
        for entity in added:
            entity.hass = hass
        appliance_switches = [
            e for e in added if not getattr(e, "_addhon_account", False)
        ]
        return appliance_switches, command

    @staticmethod
    def _fresh_ac_settings() -> dict:
        """The air conditioner's `settings`, FRESH on every call.

        A class attribute holding these would be copied by `dict(...)` one level
        deep only, so every test would share the same mutable `Param` objects and
        inherit whatever the previous send left in them. The louvre repair test
        is the one that would rot: `windDirectionVertical` arriving already at
        "2" makes it assert that the sanitizer did something it no longer had to
        do, and it would keep passing after the sanitizer was removed. Test order
        is not a contract, so the fixture must not depend on it.

        Mirrors the part of the AS35PBPHRA-PRE schema that matters here: the
        toggled flag, a louvre parameter the sanitizer has to repair, and two
        unrelated siblings that must still travel.
        """
        return {
            "lightStatus": Param("0"),
            "windDirectionVertical": Param("0", values=["2", "4", "8"]),
            "machMode": Param("1"),
            "tempSel": Param("22"),
        }

    async def test_an_ac_toggle_still_sends_the_whole_settings_group(self) -> None:
        switches, command = await self._switches("AC", "ac-1", self._fresh_ac_settings())
        light = next(s for s in switches if s._attr_unique_id == "ac-1_light")
        await light.async_turn_on()
        self.assertEqual(
            {
                "lightStatus": "1",
                # Repaired from the reported 0, which its own enum does not allow.
                "windDirectionVertical": "2",
                "machMode": "1",
                "tempSel": "22",
            },
            command.sent,
        )

    async def test_an_ac_toggle_still_repairs_the_louvre_on_the_way_out(self) -> None:
        # The concrete harm of a sparse conversion, stated on its own: the louvre
        # value the device reports while it is off is not in its own enum, and the
        # cloud rejects a command carrying it. A one-key payload cannot repair it.
        switches, command = await self._switches("AC", "ac-1", self._fresh_ac_settings())
        light = next(s for s in switches if s._attr_unique_id == "ac-1_light")
        await light.async_turn_off()
        self.assertIn("windDirectionVertical", command.sent)
        self.assertNotEqual("0", command.sent["windDirectionVertical"])

    def test_only_the_air_conditioner_keeps_the_full_group_channel(self) -> None:
        # The table-level statement of the same fact, so a new appliance family
        # added to `_SETTINGS_SWITCHES` has to declare its channel here rather than
        # inherit one by accident. The wine cooler left the full group for the
        # sparse channel: its light carries `lightStatus` alone, as the app's body
        # does (test_wine_cellar.WineCellarLightTest pins the wire body).
        tables = switch._SETTINGS_SWITCHES
        self.assertEqual({"AC", "WC", "HO"}, set(tables))
        self.assertTrue(tables["AC"])  # not vacuous
        for desc in tables["AC"]:
            self.assertIsNone(desc.sparse_command, f"AC.{desc.key}")
        for app_type in ("WC", "HO"):
            self.assertTrue(tables[app_type], app_type)
            for desc in tables[app_type]:
                self.assertEqual("settings", desc.sparse_command, f"{app_type}.{desc.key}")


class WithSelfCleanOffTest(unittest.TestCase):
    def _ac_settings(self, params: dict):
        return types.SimpleNamespace(commands={"settings": RecordingCommand(params)})

    def test_injects_zero_for_exposed_flags(self) -> None:
        appliance = self._ac_settings(
            {
                "onOffStatus": Param("0"),
                "machMode": Param("0"),
                "selfCleaningStatus": Param("1"),
                "selfCleaning56Status": Param("1"),
            }
        )
        out = ac_command.with_self_clean_off(
            appliance, {"onOffStatus": "1", "machMode": "1"}
        )
        self.assertEqual(
            {
                "onOffStatus": "1",
                "machMode": "1",
                "selfCleaningStatus": "0",
                "selfCleaning56Status": "0",
            },
            out,
        )

    def test_skips_flags_the_device_does_not_expose(self) -> None:
        appliance = self._ac_settings(
            {"onOffStatus": Param("0"), "machMode": Param("0")}
        )
        out = ac_command.with_self_clean_off(
            appliance, {"onOffStatus": "1", "machMode": "1"}
        )
        self.assertEqual({"onOffStatus": "1", "machMode": "1"}, out)

    def test_does_not_override_caller_supplied_value(self) -> None:
        appliance = self._ac_settings({"selfCleaningStatus": Param("0")})
        out = ac_command.with_self_clean_off(appliance, {"selfCleaningStatus": "1"})
        self.assertEqual("1", out["selfCleaningStatus"])

    def test_does_not_mutate_input(self) -> None:
        appliance = self._ac_settings({"selfCleaningStatus": Param("1")})
        params = {"onOffStatus": "1"}
        ac_command.with_self_clean_off(appliance, params)
        self.assertEqual({"onOffStatus": "1"}, params)


class AcCommandUnitTest(unittest.IsolatedAsyncioTestCase):
    """Pure helpers of ac_command + the requested-value-wins integration."""

    def test_reverse_maps_are_exact(self) -> None:
        self.assertEqual(
            {"auto": "0", "cool": "1", "dry": "2", "heat": "4", "fan_only": "6"},
            AC_MODE_MAP_REVERSE,
        )
        self.assertEqual(
            {"auto": "5", "low": "3", "medium": "2", "high": "1"},
            AC_FAN_MAP_REVERSE,
        )

    def test_fixed_vertical_value(self) -> None:
        self.assertEqual("2", ac_command.fixed_vertical_value(["2", "4", "8"]))
        self.assertEqual("4", ac_command.fixed_vertical_value(["4", "5", "8"]))
        self.assertEqual("8", ac_command.fixed_vertical_value(["8"]))
        self.assertEqual("8", ac_command.fixed_vertical_value([]))

    def test_param_allowed_values(self) -> None:
        self.assertEqual(
            ["2", "4", "8"], ac_command.param_allowed_values(Param(values=["2", 4, "8"]))
        )
        self.assertEqual([], ac_command.param_allowed_values(Param(values=None)))

    def test_sanitize_vertical_resets_when_not_allowed(self) -> None:
        param = Param("0", values=["2", "4", "8"])
        ac_command.sanitize_wind_direction({"windDirectionVertical": param})
        self.assertEqual("2", param.value)

    def test_sanitize_keeps_allowed_value(self) -> None:
        param = Param("4", values=["2", "4", "8"])
        ac_command.sanitize_wind_direction({"windDirectionVertical": param})
        self.assertEqual("4", param.value)

    def test_sanitize_horizontal_picks_non_zero(self) -> None:
        # current "9" is NOT allowed -> horizontal branch picks the first non-"0".
        param = Param("9", values=["0", "3", "5"])
        ac_command.sanitize_wind_direction({"windDirectionHorizontal": param})
        self.assertEqual("3", param.value)

    async def test_requested_value_wins_over_sanitize(self) -> None:
        # Order-discriminant: the requested windDirectionVertical="8" is NOT among
        # the allowed values, so sanitize WOULD rewrite it. Only if pre_send runs
        # BEFORE the requested params are applied does "8" survive on the wire.
        # (If the order were swapped, pre_send would see "8", find it disallowed and
        # reset it to the fixed value "2".) The untouched windDirectionHorizontal=9
        # (not allowed) still gets sanitized to the first non-zero allowed ("3").
        wdv = Param("0", values=["2", "4"])  # no "8"
        wdh = Param("9", values=["0", "3"])
        settings = RecordingCommand(
            {"windDirectionVertical": wdv, "windDirectionHorizontal": wdh}
        )
        appliance = _ac({"settings": settings})["ac-1"]["appliance"]
        await ac_command.async_send_settings(
            FakeHass(), FakeClient(), appliance, {"windDirectionVertical": "8"}
        )
        self.assertEqual(
            {"windDirectionVertical": "8", "windDirectionHorizontal": "3"}, settings.sent
        )

    async def test_pre_send_payload_matches_legacy_golden(self) -> None:
        settings = RecordingCommand(
            {
                "windDirectionVertical": Param("0", values=["2", "4"]),
                "windDirectionHorizontal": Param("9", values=["0", "3"]),
                "tempSel": Param("21"),
            }
        )
        appliance = _ac({"settings": settings})["ac-1"]["appliance"]

        await ac_command.async_send_settings(
            FakeHass(),
            FakeClient(),
            appliance,
            {"windDirectionVertical": "8", "tempSel": "23"},
        )

        self.assertEqual(
            {
                "windDirectionVertical": "8",
                "windDirectionHorizontal": "3",
                "tempSel": "23",
            },
            settings.sent,
        )
        self.assertEqual(1, settings.send_calls)

    async def test_sanitize_skips_when_allowed_empty(self) -> None:
        # A wind-direction param with no enum values must be left untouched, never
        # silently forced to "8" (swing). The send carries another param so the
        # command actually goes out.
        wdv = Param("0", values=None)
        settings = RecordingCommand(
            {"windDirectionVertical": wdv, "tempSel": Param("16")}
        )
        appliance = _ac({"settings": settings})["ac-1"]["appliance"]
        await ac_command.async_send_settings(
            FakeHass(), FakeClient(), appliance, {"tempSel": "20"}
        )
        self.assertEqual("0", wdv.value)

    async def test_missing_param_raises(self) -> None:
        settings = RecordingCommand({"tempSel": Param("16")})
        appliance = _ac({"settings": settings})["ac-1"]["appliance"]
        with self.assertRaises(RuntimeError) as ctx:
            await ac_command.async_send_settings(
                FakeHass(), FakeClient(), appliance, {"ghostParam": "1"}
            )
        self.assertIn("not found", str(ctx.exception).lower())
        self.assertEqual(0, settings.send_calls)

    async def test_rollback_restores_full_dict_not_just_value(self) -> None:
        # The rollback restores __dict__ (value AND values/min/max), not only value.
        # RuleParam mutates .values on assignment; after a failed send both must
        # be back to their pre-send state.
        param = RuleParam("16", ["16", "17"])
        settings = FailingCommand({"tempSel": param})
        appliance = _ac({"settings": settings})["ac-1"]["appliance"]
        with self.assertRaises(RuntimeError):
            await ac_command.async_send_settings(
                FakeHass(), FakeClient(), appliance, {"tempSel": "20"}
            )
        self.assertEqual("16", param.value)
        self.assertEqual(["16", "17"], param.values)



class _WriteLog(list):
    """Every send of every command, in order: (command name, body at send time)."""


class LoggedCommand(RecordingCommand):
    """RecordingCommand that also appends (name, body) to a log shared by commands,
    so the ORDER of sends across `settings`, startProgram and stopProgram is checked."""

    def __init__(self, name: str, log: _WriteLog, parameters=None) -> None:
        super().__init__(parameters)
        self._name = name
        self._log = log

    async def send(self) -> None:
        await super().send()
        self._log.append((self._name, dict(self.sent)))

    async def send_exact(self, params) -> None:
        await super().send_exact(params)
        self._log.append((self._name, dict(self.sent)))


class TrackedParam(Param):
    """Param recording every assignment in a shared list, to prove WHICH keys a
    call wrote (the fake command keeps values between sends, so a body alone
    cannot tell a key written again from a key left as it was)."""

    def __init__(self, name: str, writes: list, value=None, values=None) -> None:
        self._name = name
        self._writes = writes
        super().__init__(value, values)

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, v) -> None:
        self._value = v
        if hasattr(self, "_writes"):
            self._writes.append((self._name, v))


def _shadow(coordinator, on: bool, mach_mode: str = "1") -> None:
    """Set the unit's shadow as the engine mirrors it after an accepted command."""
    coordinator.data["ac-1"]["attributes"].update(
        {"settings.onOffStatus": "1" if on else "0", "settings.machMode": mach_mode}
    )


def _settings_climate_logged(*, on: bool, mach_mode: str = "1", modes=None, extra=None):
    """Settings-based AC (no startProgram) whose sends land in one ordered log."""
    log = _WriteLog()
    writes: list = []
    values = modes or ["0", "1", "2", "4", "6"]
    params = {
        "onOffStatus": TrackedParam("onOffStatus", writes, "1" if on else "0"),
        "machMode": TrackedParam("machMode", writes, mach_mode, values=values),
        "tempSel": TrackedParam("tempSel", writes, "22"),
    }
    params.update(extra or {})
    settings = LoggedCommand("settings", log, params)
    coordinator = FakeCoordinator(_ac({"settings": settings}, {}))
    _shadow(coordinator, on, mach_mode)
    entity = climate.HaierClimateEntity(coordinator, "ac-1", FakeClient())
    entity.hass = FakeHass()
    writes.clear()
    return entity, settings, coordinator, log, writes


def _program_climate_logged(*, on: bool, mach_mode: str = "1", program_enum=None):
    """Program-based AC whose startProgram declares tempSel (as the real category
    does, mandatory, live 2026-08-15 dump), with every send in one ordered log."""
    log = _WriteLog()
    writes: list = []
    enum = list(_PROGRAM_ENUM if program_enum is None else program_enum)
    settings = LoggedCommand(
        "settings",
        log,
        {
            "tempSel": TrackedParam("tempSel", writes, "22"),
            "machMode": Param(mach_mode, values=["0", "1", "2", "4", "6"]),
            "windSpeed": Param("5", values=["5", "3", "2", "1"]),
        },
    )
    start = LoggedCommand(
        "startProgram",
        log,
        {
            "onOffStatus": Param("1"),
            "program": Param(enum[0], values=enum),
            "tempSel": Param("25"),
        },
    )
    stop = LoggedCommand("stopProgram", log, {"onOffStatus": Param("0")})
    coordinator = FakeCoordinator(
        _ac({"settings": settings, "startProgram": start, "stopProgram": stop}, {})
    )
    _shadow(coordinator, on, mach_mode)
    entity = climate.HaierClimateEntity(coordinator, "ac-1", FakeClient())
    entity.hass = FakeHass()
    writes.clear()
    return entity, start, coordinator, log, writes


class AcClimateSetTemperatureHvacModeTest(unittest.IsolatedAsyncioTestCase):
    """`climate.set_temperature` with an `hvac_mode` (owner's decisions of 2026-12-01).

    Home Assistant hands the mode to async_set_temperature as a keyword; it used to
    be dropped, so {temperature: 24, hvac_mode: cool} left an off unit off. Golden
    codes: cool=1, heat=4; programs iot_cool, iot_heat.
    """

    # --- decision 1: the mode is checked against the entity's hvac_modes --------

    async def test_a_mode_the_entity_does_not_offer_raises_and_sends_nothing(self) -> None:
        entity, _, coord, log, _ = _settings_climate_logged(on=False, modes=["1", "4"])
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.DRY)
        self.assertEqual(
            "hvac_mode_not_supported", getattr(ctx.exception, "translation_key", None)
        )
        self.assertEqual({"mode": "dry"}, ctx.exception.translation_placeholders)
        self.assertEqual([], log)
        self.assertEqual(0, coord.refreshes)

    async def test_a_mode_the_program_model_does_not_offer_raises(self) -> None:
        entity, _, _, log, _ = _program_climate_logged(on=False)
        entity._attr_hvac_modes = [HVACMode.OFF, HVACMode.COOL]
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.HEAT)
        self.assertEqual(
            "hvac_mode_not_supported", getattr(ctx.exception, "translation_key", None)
        )
        self.assertEqual([], log)

    # --- decision 2: the mode already running -> tempSel alone -----------------

    async def test_settings_same_mode_on_sends_the_temperature_only(self) -> None:
        entity, _, coord, log, writes = _settings_climate_logged(on=True, mach_mode="1")
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.COOL)
        self.assertEqual([("tempSel", "24")], writes)
        self.assertEqual(["settings"], [name for name, _ in log])
        self.assertEqual(1, coord.refreshes)

    async def test_program_same_mode_on_sends_the_temperature_only(self) -> None:
        entity, start, _, log, writes = _program_climate_logged(on=True, mach_mode="4")
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.HEAT)
        self.assertEqual([("tempSel", "24")], writes)
        self.assertEqual(["settings"], [name for name, _ in log])
        self.assertEqual(0, start.send_calls)

    # --- decision 3: another mode, or an off unit -> ONE send ------------------

    async def test_settings_off_unit_starts_mode_and_setpoint_in_one_body(self) -> None:
        entity, _, coord, log, writes = _settings_climate_logged(on=False, mach_mode="0")
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.COOL)
        self.assertEqual(
            [("settings", {"onOffStatus": "1", "machMode": "1", "tempSel": "24"})], log
        )
        # machMode written before tempSel, so a rule the mode fires cannot move it.
        self.assertEqual(
            [("onOffStatus", "1"), ("machMode", "1"), ("tempSel", "24")], writes
        )
        self.assertEqual(1, coord.refreshes)

    async def test_settings_other_mode_while_on_is_one_body(self) -> None:
        entity, _, _, log, _ = _settings_climate_logged(on=True, mach_mode="1")
        await entity.async_set_temperature(temperature=26, hvac_mode=HVACMode.HEAT)
        self.assertEqual(
            [("settings", {"onOffStatus": "1", "machMode": "4", "tempSel": "26"})], log
        )

    async def test_settings_one_body_turns_self_clean_off(self) -> None:
        # As async_set_hvac_mode on this model: an exposed self-clean flag goes to 0.
        entity, _, _, log, _ = _settings_climate_logged(
            on=False, extra={"selfCleaningStatus": Param("1")}
        )
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.HEAT)
        self.assertEqual(1, len(log))
        self.assertEqual("0", log[0][1]["selfCleaningStatus"])
        self.assertEqual(("1", "4", "24"), tuple(log[0][1][k] for k in (
            "onOffStatus", "machMode", "tempSel")))

    async def test_settings_unmapped_mode_is_refused_not_turned_into_cool(self) -> None:
        # Decision 7: async_set_hvac_mode on this model maps an unknown mode to COOL;
        # the new path refuses it instead and sends nothing.
        entity, _, coord, log, _ = _settings_climate_logged(on=False)
        reverse = {k: v for k, v in climate.AC_MODE_MAP_REVERSE.items() if k != "heat"}
        original = climate.AC_MODE_MAP_REVERSE
        climate.AC_MODE_MAP_REVERSE = reverse
        try:
            with self.assertRaises(HomeAssistantError) as ctx:
                await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.HEAT)
        finally:
            climate.AC_MODE_MAP_REVERSE = original
        self.assertEqual(
            "hvac_mode_not_supported", getattr(ctx.exception, "translation_key", None)
        )
        self.assertEqual([], log)
        self.assertEqual(0, coord.refreshes)

    async def test_program_off_unit_is_one_startprogram_with_the_setpoint(self) -> None:
        entity, start, coord, log, writes = _program_climate_logged(on=False)
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.COOL)
        self.assertEqual(
            [("startProgram", {"onOffStatus": "1", "program": "iot_cool", "tempSel": "24"})],
            log,
        )
        self.assertEqual([], writes)  # nothing on `settings`
        # The setpoint rides on this start only: the programme's own value is back.
        self.assertEqual("25", start.parameters["tempSel"].value)
        self.assertEqual(1, coord.refreshes)

    async def test_program_other_mode_while_on_is_one_startprogram(self) -> None:
        entity, _, _, log, _ = _program_climate_logged(on=True, mach_mode="1")
        await entity.async_set_temperature(temperature=27, hvac_mode=HVACMode.HEAT)
        self.assertEqual(
            [("startProgram", {"onOffStatus": "1", "program": "iot_heat", "tempSel": "27"})],
            log,
        )

    async def test_program_half_degree_rides_unchanged(self) -> None:
        entity, _, _, log, _ = _program_climate_logged(on=False)
        await entity.async_set_temperature(temperature=23.5, hvac_mode=HVACMode.COOL)
        self.assertEqual(["startProgram"], [name for name, _ in log])
        self.assertEqual("23.5", log[0][1]["tempSel"])

    async def test_program_mode_missing_from_the_enum_raises_without_send(self) -> None:
        enum = ["iot_auto", "iot_cool", "iot_heat", "iot_fan", "iot_simple_start"]
        entity, _, coord, log, _ = _program_climate_logged(on=False, program_enum=enum)
        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.DRY)
        self.assertEqual(
            "program_not_supported", getattr(ctx.exception, "translation_key", None)
        )
        self.assertEqual([], log)
        self.assertEqual(0, coord.refreshes)

    # --- decision 4: off -> tempSel first, then power off ----------------------

    async def test_settings_off_sends_the_setpoint_then_powers_off(self) -> None:
        entity, _, coord, log, _ = _settings_climate_logged(on=True, mach_mode="1")
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.OFF)
        self.assertEqual(
            [
                ("settings", {"onOffStatus": "1", "machMode": "1", "tempSel": "24"}),
                ("settings", {"onOffStatus": "0", "machMode": "1", "tempSel": "24"}),
            ],
            log,
        )
        self.assertEqual(1, coord.refreshes)

    async def test_program_off_sends_the_setpoint_then_stopprogram(self) -> None:
        entity, start, _, log, _ = _program_climate_logged(on=True, mach_mode="1")
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.OFF)
        self.assertEqual(["settings", "stopProgram"], [name for name, _ in log])
        self.assertEqual("24", log[0][1]["tempSel"])
        self.assertEqual({"onOffStatus": "0"}, log[1][1])
        self.assertEqual(0, start.send_calls)

    # --- owner's decision of 2026-12-01: off at a unit already off -> tempSel --

    async def test_settings_off_at_an_off_unit_sends_the_setpoint_only(self) -> None:
        entity, _, coord, log, writes = _settings_climate_logged(on=False)
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.OFF)
        self.assertEqual([("tempSel", "24")], writes)
        self.assertEqual(
            [("settings", {"onOffStatus": "0", "machMode": "1", "tempSel": "24"})], log
        )
        self.assertEqual(1, coord.refreshes)

    async def test_program_off_at_an_off_unit_sends_no_stopprogram(self) -> None:
        entity, start, _, log, _ = _program_climate_logged(on=False)
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.OFF)
        self.assertEqual(["settings"], [name for name, _ in log])
        self.assertEqual("24", log[0][1]["tempSel"])
        self.assertEqual(0, start.send_calls)

    # --- owner's decision of 2026-12-01: fan_only drops the temperature --------

    async def test_program_fan_only_starts_iot_fan_without_the_setpoint(self) -> None:
        entity, start, coord, log, writes = _program_climate_logged(on=False)
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.FAN_ONLY)
        # Exactly async_set_hvac_mode's start: the temperature asked is dropped and the
        # unit's current setpoint goes, as on every start (issue #160).
        self.assertEqual(
            [("startProgram", {"onOffStatus": "1", "program": "iot_fan", "tempSel": "22"})],
            log,
        )
        self.assertEqual([], writes)
        self.assertEqual(1, coord.refreshes)

    async def test_settings_fan_only_sends_the_mode_without_the_setpoint(self) -> None:
        entity, _, _, log, writes = _settings_climate_logged(on=True, mach_mode="1")
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.FAN_ONLY)
        self.assertEqual([("onOffStatus", "1"), ("machMode", "6")], writes)
        self.assertEqual("22", log[0][1]["tempSel"])
        self.assertEqual(1, len(log))

    async def test_fan_only_already_running_sends_nothing(self) -> None:
        for builder in (_settings_climate_logged, _program_climate_logged):
            with self.subTest(builder=builder.__name__):
                entity, _, coord, log, _ = builder(on=True, mach_mode="6")
                await entity.async_set_temperature(
                    temperature=24, hvac_mode=HVACMode.FAN_ONLY
                )
                self.assertEqual([], log)
                self.assertEqual(0, coord.refreshes)

    # --- decision 5: no mode at an off unit -> tempSel alone, stays off --------

    async def test_settings_temperature_alone_at_off_does_not_power_on(self) -> None:
        entity, _, _, log, writes = _settings_climate_logged(on=False)
        await entity.async_set_temperature(temperature=24)
        self.assertEqual([("tempSel", "24")], writes)
        self.assertEqual("0", log[0][1]["onOffStatus"])

    async def test_program_temperature_alone_at_off_does_not_power_on(self) -> None:
        entity, start, _, log, _ = _program_climate_logged(on=False)
        await entity.async_set_temperature(temperature=24)
        self.assertEqual(["settings"], [name for name, _ in log])
        self.assertEqual(0, start.send_calls)

    # --- decision 6: HomeKit, set_hvac_mode then set_temperature, same mode ----

    async def test_homekit_program_sequence_starts_the_mode_once(self) -> None:
        entity, start, coord, log, _ = _program_climate_logged(on=False, mach_mode="0")
        await entity.async_set_hvac_mode(HVACMode.COOL)
        # The engine mirrors the accepted startProgram into the shadow
        # (HonCommand.send_parameters -> sync_payload_to_params, shielded).
        _shadow(coord, True, "1")
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.COOL)
        self.assertEqual(["startProgram", "settings"], [name for name, _ in log])
        self.assertEqual(1, start.send_calls)
        self.assertEqual("24", log[1][1]["tempSel"])

    async def test_homekit_settings_sequence_writes_the_mode_once(self) -> None:
        entity, _, coord, log, writes = _settings_climate_logged(on=False, mach_mode="0")
        await entity.async_set_hvac_mode(HVACMode.COOL)
        _shadow(coord, True, "1")
        await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.COOL)
        self.assertEqual(
            [("onOffStatus", "1"), ("machMode", "1"), ("tempSel", "24")], writes
        )
        self.assertEqual(2, len(log))


if __name__ == "__main__":
    unittest.main()
