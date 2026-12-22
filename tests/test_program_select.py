# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Regression tests for the restored program select and power cleanup.

Covers the Option B fix (regression that appeared in the public release 2.4.0,
the last working one was 2.2):
- the "Programma" select is created/available again even when the program is
  exposed only via startProgram;
- selecting a program does NOT start the cycle (it only sets it);
- the "Avvia programma" button applies the chosen program and clears the choice;
- the legacy "Alimentazione" switch (_power) is removed from the registry.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import enum
import logging
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _ensure_module(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = types.ModuleType(name)
        sys.modules[name] = module
    return module


def _install_homeassistant_stubs() -> None:
    homeassistant = _ensure_module("homeassistant")

    config_entries = _ensure_module("homeassistant.config_entries")

    class ConfigEntry:
        pass

    class ConfigFlow:
        def __init_subclass__(cls, **kwargs):
            super().__init_subclass__()

    config_entries.ConfigEntry = getattr(config_entries, "ConfigEntry", ConfigEntry)
    config_entries.ConfigFlow = getattr(config_entries, "ConfigFlow", ConfigFlow)

    core = _ensure_module("homeassistant.core")

    class HomeAssistant:
        pass

    core.HomeAssistant = getattr(core, "HomeAssistant", HomeAssistant)

    exceptions = _ensure_module("homeassistant.exceptions")

    class HomeAssistantError(Exception):
        pass

    class ConfigEntryNotReady(HomeAssistantError):
        pass

    class ConfigEntryAuthFailed(HomeAssistantError):
        pass

    exceptions.HomeAssistantError = getattr(exceptions, "HomeAssistantError", HomeAssistantError)
    exceptions.ConfigEntryNotReady = getattr(
        exceptions, "ConfigEntryNotReady", ConfigEntryNotReady
    )
    exceptions.ConfigEntryAuthFailed = getattr(
        exceptions, "ConfigEntryAuthFailed", ConfigEntryAuthFailed
    )

    helpers = _ensure_module("homeassistant.helpers")
    entity = _ensure_module("homeassistant.helpers.entity")
    entity.DeviceInfo = getattr(entity, "DeviceInfo", dict)

    device_registry = _ensure_module("homeassistant.helpers.device_registry")
    device_registry.DeviceEntryType = getattr(
        device_registry, "DeviceEntryType", type("DeviceEntryType", (), {"SERVICE": "service"})
    )

    entity_platform = _ensure_module("homeassistant.helpers.entity_platform")
    entity_platform.AddEntitiesCallback = getattr(
        entity_platform, "AddEntitiesCallback", object
    )

    entity_registry = _ensure_module("homeassistant.helpers.entity_registry")
    # Default no-op; the tests that need them override them.
    entity_registry.async_get = getattr(
        entity_registry, "async_get", lambda hass: None
    )
    entity_registry.async_entries_for_config_entry = getattr(
        entity_registry, "async_entries_for_config_entry", lambda registry, entry_id: []
    )

    update_coordinator = _ensure_module("homeassistant.helpers.update_coordinator")

    class CoordinatorEntity:
        def __init__(self, coordinator) -> None:
            self.coordinator = coordinator
            self.hass = getattr(coordinator, "hass", None)

        def async_write_ha_state(self) -> None:
            self.state_writes = getattr(self, "state_writes", 0) + 1

    class DataUpdateCoordinator:
        pass

    class UpdateFailed(Exception):
        pass

    update_coordinator.CoordinatorEntity = getattr(
        update_coordinator, "CoordinatorEntity", CoordinatorEntity
    )
    update_coordinator.DataUpdateCoordinator = getattr(
        update_coordinator, "DataUpdateCoordinator", DataUpdateCoordinator
    )
    update_coordinator.UpdateFailed = getattr(update_coordinator, "UpdateFailed", UpdateFailed)

    components = _ensure_module("homeassistant.components")
    button_module = _ensure_module("homeassistant.components.button")
    climate_module = _ensure_module("homeassistant.components.climate")
    climate_const = _ensure_module("homeassistant.components.climate.const")
    switch_module = _ensure_module("homeassistant.components.switch")
    select_module = _ensure_module("homeassistant.components.select")

    class SwitchEntity:
        pass

    class ButtonEntity:
        pass

    class ClimateEntity:
        pass

    class ClimateEntityFeature(enum.IntFlag):
        TARGET_TEMPERATURE = 1
        FAN_MODE = 2
        TURN_ON = 4
        TURN_OFF = 8

    class HVACMode(str, enum.Enum):
        OFF = "off"
        AUTO = "auto"
        COOL = "cool"
        DRY = "dry"
        HEAT = "heat"
        FAN_ONLY = "fan_only"

    class SelectEntity:
        pass

    button_module.ButtonEntity = getattr(button_module, "ButtonEntity", ButtonEntity)
    climate_module.ClimateEntity = getattr(climate_module, "ClimateEntity", ClimateEntity)
    climate_const.ClimateEntityFeature = getattr(
        climate_const, "ClimateEntityFeature", ClimateEntityFeature
    )
    climate_const.HVACMode = getattr(climate_const, "HVACMode", HVACMode)
    switch_module.SwitchEntity = getattr(switch_module, "SwitchEntity", SwitchEntity)
    select_module.SelectEntity = getattr(select_module, "SelectEntity", SelectEntity)

    const_module = _ensure_module("homeassistant.const")

    class UnitOfTemperature:
        CELSIUS = "°C"

    const_module.UnitOfTemperature = getattr(
        const_module, "UnitOfTemperature", UnitOfTemperature
    )
    const_module.EntityCategory = getattr(
        const_module, "EntityCategory", type("EntityCategory", (), {"CONFIG": "config", "DIAGNOSTIC": "diagnostic"})
    )

    homeassistant.config_entries = config_entries
    homeassistant.const = const_module
    homeassistant.core = core
    homeassistant.exceptions = exceptions
    homeassistant.helpers = helpers
    homeassistant.components = components
    helpers.entity = entity
    helpers.entity_platform = entity_platform
    helpers.entity_registry = entity_registry
    helpers.update_coordinator = update_coordinator
    helpers.device_registry = device_registry
    components.button = button_module
    components.climate = climate_module
    components.switch = switch_module
    components.select = select_module


_install_homeassistant_stubs()


class FakeClient:
    def __init__(self) -> None:
        self.patches: list = []

    def run_command_sync(self, coro) -> None:
        asyncio.run(coro)

    def dispatch_patch_sync(self, appliance, patch) -> bool:
        """The sparse path, recorded.

        A stand-in for `CommandDispatcher.dispatch`, not the thing itself: the real one
        wants the whole `HonCommand` surface (category swap, canonical payload,
        transaction rollback) and these fixtures are deliberately two-field doubles.
        What it reproduces is the part the callers here are asserting on -- the patch
        names its own keys, only those are applied, and the command is sent once. The
        end-to-end proof that the wire body carries nothing else lives in
        `test_issue_94_command_catalog`, on real engine commands.
        """
        self.patches.append(patch)
        command = appliance.commands[patch.command_name]
        for key, value in patch.values.items():
            command.parameters[key].value = value
        asyncio.run(command.send())
        return True


class FakeCoordinator:
    def __init__(self, data: dict) -> None:
        self.data = data
        self.hass = None
        self.refreshes = 0
        self.last_update_success = True
        self.last_exception = None
        # `DataUpdateCoordinator.async_update_listeners`: a program change re-renders every
        # entity of the coordinator, because the option controls read the pending program.
        self.listener_broadcasts = 0

    def async_update_listeners(self) -> None:
        self.listener_broadcasts += 1

    async def async_refresh(self) -> None:
        self.refreshes += 1

    async def async_request_refresh(self) -> None:
        self.refreshes += 1


class FakeHass:
    def __init__(self, data: dict | None = None) -> None:
        self.data = data or {}

    async def async_add_executor_job(self, func, *args):
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(func, *args).result(timeout=5)


class Param:
    def __init__(self, value=None, values=None, mandatory=0) -> None:
        self.value = value
        self.values = values
        # The two fields the sparse dispatcher reads off a real engine parameter: what
        # it transmits, and whether the body has to carry the key even unrequested.
        self.mandatory = mandatory

    @property
    def intern_value(self) -> str:
        return str(self.value)


class RecordingCommand:
    def __init__(self, parameters=None) -> None:
        self.parameters = parameters or {}
        self.send_calls = 0
        # The dispatcher re-resolves the live command through the appliance before it
        # builds the body (a startProgram category swap). None keeps this double as its
        # own active command, which is what every fixture here wants.
        self.appliance = None

    async def send(self) -> None:
        self.send_calls += 1


class FakeEntry:
    def __init__(self, entry_id: str = "entry-1") -> None:
        self.entry_id = entry_id


def _washer(commands: dict, attributes: dict | None = None) -> dict:
    return {
        "washer-1": {
            "type": "WM",
            "name": "Washer",
            "appliance": types.SimpleNamespace(commands=commands),
            "attributes": attributes or {},
            "settings": {},
        }
    }


def _ac(commands: dict, attributes: dict | None = None) -> dict:
    return {
        "ac-1": {
            "type": "AC",
            "name": "AC",
            "appliance": types.SimpleNamespace(commands=commands),
            "attributes": attributes or {},
            "settings": {},
        }
    }


class ProgramSelectTest(unittest.IsolatedAsyncioTestCase):
    def _attach(self, entity) -> None:
        entity.hass = FakeHass()

    async def test_select_created_for_start_program_only_appliance(self) -> None:
        from custom_components.addhon.const import DOMAIN
        from custom_components.addhon import select

        commands = {
            "startProgram": RecordingCommand(
                {"program": Param(values={"1": "Cotone", "2": "Sintetici"})}
            )
        }
        coordinator = FakeCoordinator(_washer(commands))
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator, "client": FakeClient()}}})
        added: list = []

        await select.async_setup_entry(hass, FakeEntry(), added.extend)

        self.assertEqual(1, len(added))
        self.assertEqual("program", added[0]._attr_translation_key)
        self.assertEqual(["Cotone", "Sintetici"], added[0]._attr_options)

    async def test_duplicate_program_labels_stay_distinct(self) -> None:
        # Two program CODES sharing a display label must both stay selectable and map
        # back to their OWN code, instead of collapsing (one code unreachable, the other
        # mis-selected). Colliding labels get a "(code)" suffix; unique ones untouched.
        from custom_components.addhon.select import HonProgramSelect

        start = RecordingCommand(
            {"program": Param(values={"1": "Eco", "2": "Eco", "3": "Cotone"})}
        )
        coordinator = FakeCoordinator(_washer({"startProgram": start}))
        entity = HonProgramSelect(coordinator, "washer-1", FakeClient())
        self._attach(entity)

        self.assertEqual(["Eco (1)", "Eco (2)", "Cotone"], entity._attr_options)
        await entity.async_select_option("Eco (1)")
        self.assertEqual({"washer-1": "1"}, coordinator.pending_programs)
        # Stamped, so a start followed meanwhile does not drop it (PR #127 review, S9).
        self.assertIn(
            "pending_programs", getattr(coordinator, "addhon_pending_choice_at")["washer-1"]
        )
        await entity.async_select_option("Eco (2)")
        self.assertEqual({"washer-1": "2"}, coordinator.pending_programs)
        # current_option reflects the pending disambiguated option (must be in options)
        self.assertEqual("Eco (2)", entity.current_option)
        self.assertIn(entity.current_option, entity._attr_options)

    async def test_select_option_records_pending_without_starting(self) -> None:
        from custom_components.addhon.select import HonProgramSelect

        start = RecordingCommand({"program": Param(values={"1": "Cotone", "2": "Sintetici"})})
        coordinator = FakeCoordinator(_washer({"startProgram": start}))
        entity = HonProgramSelect(coordinator, "washer-1", FakeClient())
        self._attach(entity)

        await entity.async_select_option("Sintetici")

        # No command sent: selecting does NOT start the appliance.
        self.assertEqual(0, start.send_calls)
        self.assertEqual(0, coordinator.refreshes)
        # The command parameter is NOT touched during selection.
        self.assertIsNone(start.parameters["program"].value)
        # The choice is stored and reflected right away by current_option.
        self.assertEqual({"washer-1": "2"}, coordinator.pending_programs)
        self.assertEqual("Sintetici", entity.current_option)

    async def test_start_button_applies_pending_and_clears_it(self) -> None:
        from custom_components.addhon.select import HonProgramSelect
        from custom_components.addhon.button import HonProgramCommandButton

        start = RecordingCommand({"program": Param(values={"1": "Cotone", "2": "Sintetici"})})
        coordinator = FakeCoordinator(_washer({"startProgram": start}))

        select_entity = HonProgramSelect(coordinator, "washer-1", FakeClient())
        self._attach(select_entity)
        button = HonProgramCommandButton(
            coordinator,
            "washer-1",
            FakeClient(),
            command_name="startProgram",
            unique_suffix="start_program",
            translation_key="start_program",
            icon="mdi:play-circle",
        )
        self._attach(button)

        await select_entity.async_select_option("Sintetici")
        await button.async_press()

        # The chosen program was applied to startProgram and actually started.
        self.assertEqual("2", start.parameters["program"].value)
        self.assertEqual(1, start.send_calls)
        # The pending choice was cleared: the select goes back to the device state.
        self.assertEqual({}, coordinator.pending_programs)
        self.assertEqual(1, coordinator.refreshes)

    async def test_button_debug_log_redacts_store_keys(self) -> None:
        # CR#1: the press + "consumed and removed" DEBUG logs dump the pending-program
        # store, whose KEYS are the MAC-derived appliance id. The raw MAC must NOT reach
        # the log (the AST guard can't catch the old dict(store)); behaviour unchanged.
        from custom_components.addhon.select import HonProgramSelect
        from custom_components.addhon.button import HonProgramCommandButton
        from custom_components.addhon import button as button_mod

        mac = "AA:BB:CC:DD:EE:FF"
        start = RecordingCommand({"program": Param(values={"1": "Cotone", "2": "Sintetici"})})
        # appliance keyed under the MAC so the entity's _appliance_id (and thus the
        # store key) is the MAC -- the exact identity that must not reach the log.
        coordinator = FakeCoordinator({mac: {
            "type": "WM", "name": "Washer",
            "appliance": types.SimpleNamespace(commands={"startProgram": start}),
            "attributes": {}, "settings": {},
        }})

        select_entity = HonProgramSelect(coordinator, mac, FakeClient())
        self._attach(select_entity)
        button = HonProgramCommandButton(
            coordinator, mac, FakeClient(),
            command_name="startProgram", unique_suffix="start_program",
            translation_key="start_program", icon="mdi:play-circle",
        )
        self._attach(button)

        await select_entity.async_select_option("Sintetici")
        with self.assertLogs(button_mod._LOGGER.name, level="DEBUG") as logs:
            await button.async_press()
        blob = "\n".join(logs.output)
        # behaviour unchanged: program applied + started, pending cleared
        self.assertEqual("2", start.parameters["program"].value)
        self.assertEqual(1, start.send_calls)
        self.assertEqual({}, coordinator.pending_programs)
        # both store-dump debug lines fired, with the MAC key masked
        self.assertTrue(any("press" in ln and "store=" in ln for ln in logs.output))
        self.assertTrue(any("consumed and removed" in ln for ln in logs.output))
        self.assertNotIn(mac, blob)        # raw MAC key never logged
        self.assertNotIn("AA:BB", blob)
        self.assertIn("'***': '2'", blob)  # masked key, program-code value preserved

    async def test_select_debug_log_redacts_store_keys(self) -> None:
        # CR#1 (sibling site): the select before/after-selection DEBUG logs dump the
        # same store -> the MAC key must be masked while the selection still stores
        # under the real id (redaction is log-only, behaviour unchanged).
        from custom_components.addhon.select import HonProgramSelect
        from custom_components.addhon import select as select_mod

        mac = "AA:BB:CC:DD:EE:FF"
        start = RecordingCommand({"program": Param(values={"1": "Cotone", "2": "Sintetici"})})
        coordinator = FakeCoordinator({mac: {
            "type": "WM", "name": "Washer",
            "appliance": types.SimpleNamespace(commands={"startProgram": start}),
            "attributes": {}, "settings": {},
        }})
        select_entity = HonProgramSelect(coordinator, mac, FakeClient())
        self._attach(select_entity)

        with self.assertLogs(select_mod._LOGGER.name, level="DEBUG") as logs:
            await select_entity.async_select_option("Sintetici")
        blob = "\n".join(logs.output)
        self.assertEqual("2", coordinator.pending_programs.get(mac))  # stored under real id
        self.assertTrue(any("selection" in ln and "store=" in ln for ln in logs.output))
        self.assertNotIn(mac, blob)
        self.assertIn("'***': '2'", blob)  # the "after selection" dump masks the key

    async def test_start_button_sends_command_swapped_by_program_apply(self) -> None:
        # #6: on a washer/dryer whose 'program' is a HonParameterProgram, setting its
        # value SWAPS the active startProgram command in the appliance dict
        # (category setter). The button must send the NEW (selected) command, not the
        # stale pre-swap object.
        from custom_components.addhon.button import HonProgramCommandButton

        appliance = types.SimpleNamespace(commands={})
        new_cmd = RecordingCommand({"prStr": Param("X")})

        class ProgramSwapParam:
            """Mimics HonParameterProgram: .value setter replaces the active command
            in appliance.commands[name] with the selected category's command."""

            def __init__(self) -> None:
                self._value = None

            @property
            def value(self):
                return self._value

            @value.setter
            def value(self, v) -> None:
                self._value = v
                appliance.commands["startProgram"] = new_cmd  # category swap

        old_cmd = RecordingCommand({"program": ProgramSwapParam()})
        appliance.commands["startProgram"] = old_cmd

        coordinator = FakeCoordinator(
            {"washer-1": {"type": "WM", "name": "W", "appliance": appliance,
                          "attributes": {}, "settings": {}}}
        )
        coordinator.pending_programs = {"washer-1": "2"}

        button = HonProgramCommandButton(
            coordinator, "washer-1", FakeClient(),
            command_name="startProgram", unique_suffix="start_program",
            translation_key="start_program", icon="mdi:play-circle",
            command_parameters={"prStr": "Y"},  # fixed params must land on the NEW command
        )
        self._attach(button)

        await button.async_press()

        # The selected (swapped) command was sent; the stale pre-swap one was NOT.
        self.assertEqual(1, new_cmd.send_calls)
        self.assertEqual(0, old_cmd.send_calls)
        self.assertEqual("2", old_cmd.parameters["program"].value)  # program applied
        # The fixed parameters were applied to the NEW (swapped) command, not the stale one.
        self.assertEqual("Y", new_cmd.parameters["prStr"].value)

    async def test_start_button_rolls_back_swap_on_send_failure(self) -> None:
        # If send() fails AFTER the program apply swapped the active command, the button
        # must roll back: restore appliance.commands[name] to the original command and
        # undo the parameter mutations, so the appliance does not keep pointing at a
        # program the cloud never accepted. Pending program is kept for retry.
        from homeassistant.exceptions import HomeAssistantError
        from custom_components.addhon.button import HonProgramCommandButton

        appliance = types.SimpleNamespace(commands={})

        class FailingCommand(RecordingCommand):
            async def send(self) -> None:
                self.send_calls += 1
                raise RuntimeError("cloud rejected")

        new_cmd = FailingCommand({"prStr": Param("X")})

        class ProgramSwapParam:
            def __init__(self) -> None:
                self._value = None

            @property
            def value(self):
                return self._value

            @value.setter
            def value(self, v) -> None:
                self._value = v
                appliance.commands["startProgram"] = new_cmd  # category swap

        old_cmd = RecordingCommand({"program": ProgramSwapParam()})
        appliance.commands["startProgram"] = old_cmd
        coordinator = FakeCoordinator(
            {"washer-1": {"type": "WM", "name": "W", "appliance": appliance,
                          "attributes": {}, "settings": {}}}
        )
        coordinator.pending_programs = {"washer-1": "2"}
        button = HonProgramCommandButton(
            coordinator, "washer-1", FakeClient(),
            command_name="startProgram", unique_suffix="start_program",
            translation_key="start_program", icon="mdi:play-circle",
            command_parameters={"prStr": "Y"},
        )
        self._attach(button)

        with self.assertRaises(HomeAssistantError):
            await button.async_press()

        # rolled back to the ORIGINAL command and its pre-apply parameter state
        self.assertIs(old_cmd, appliance.commands["startProgram"])
        self.assertIsNone(old_cmd.parameters["program"].value)
        self.assertEqual("X", new_cmd.parameters["prStr"].value)  # fixed mutation undone
        # pending program NOT consumed: the user can retry
        self.assertEqual({"washer-1": "2"}, coordinator.pending_programs)

    async def test_stop_button_ignores_pending_program(self) -> None:
        from custom_components.addhon.button import HonProgramCommandButton

        stop = RecordingCommand({"onOffStatus": Param("1")})
        coordinator = FakeCoordinator(_washer({"stopProgram": stop}))
        coordinator.pending_programs = {"washer-1": "2"}
        button = HonProgramCommandButton(
            coordinator,
            "washer-1",
            FakeClient(),
            command_name="stopProgram",
            unique_suffix="stop_program",
            translation_key="stop_program",
            icon="mdi:stop-circle",
            command_parameters={"onOffStatus": "0"},
        )
        self._attach(button)

        await button.async_press()

        self.assertEqual(1, stop.send_calls)
        # The stop must not consume or use the pending program choice.
        self.assertEqual({"washer-1": "2"}, coordinator.pending_programs)

    async def test_current_option_reads_device_state_when_no_pending(self) -> None:
        from custom_components.addhon.select import HonProgramSelect

        start = RecordingCommand({"program": Param(values={"1": "Cotone", "2": "Sintetici"})})
        coordinator = FakeCoordinator(_washer({"startProgram": start}, attributes={"prCode": "1"}))
        entity = HonProgramSelect(coordinator, "washer-1", FakeClient())
        self._attach(entity)

        self.assertEqual("Cotone", entity.current_option)

    async def test_current_option_matches_human_label_from_device(self) -> None:
        from custom_components.addhon.select import HonProgramSelect

        start = RecordingCommand({"program": Param(values={"1": "Cotone", "2": "Sintetici"})})
        # The device exposes the program NAME directly, not the code.
        coordinator = FakeCoordinator(
            _washer({"startProgram": start}, attributes={"programName": "Sintetici"})
        )
        entity = HonProgramSelect(coordinator, "washer-1", FakeClient())
        self._attach(entity)

        self.assertEqual("Sintetici", entity.current_option)

    async def test_current_option_resolves_name_without_unmappable_prcode_noise(self) -> None:
        """Real case (production washer/dryer): the options list is built from a
        LIST of names (name->name map), the device publishes a NUMERIC,
        unmappable settings.prCode while the correct name is available via
        startProgram.program. current_option must resolve the name WITHOUT
        stopping or logging 'not mapped' for the numeric code.

        Regression: previously the prCode keys were tried before
        startProgram.program, generating hundreds of misleading DEBUG lines.
        """
        from custom_components.addhon import select
        from custom_components.addhon.select import HonProgramSelect

        start = RecordingCommand({"program": Param(values=["hqd_smart", "hqd_eco"])})
        # The program name is reachable ONLY via startProgram (not as a direct
        # 'program' attribute, nor via settings.program); prCode is numeric.
        data = {
            "washer-1": {
                "type": "WM",
                "name": "Washer",
                "appliance": types.SimpleNamespace(commands={"startProgram": start}),
                "attributes": {"prCode": "124"},
                "settings": {},
                "startProgram": {"program": "hqd_smart"},
            }
        }
        coordinator = FakeCoordinator(data)
        entity = HonProgramSelect(coordinator, "washer-1", FakeClient())
        self._attach(entity)

        with self.assertLogs(select._LOGGER.name, level="DEBUG") as logs:
            result = entity.current_option

        self.assertEqual("hqd_smart", result)
        self.assertFalse(
            any("not mapped" in line for line in logs.output),
            msg=f"current_option must not reach the numeric prCode: {logs.output}",
        )

    async def test_start_button_keeps_pending_when_program_not_applicable(self) -> None:
        from homeassistant.exceptions import HomeAssistantError
        from custom_components.addhon.button import HonProgramCommandButton

        # startProgram without a program parameter: the chosen program is not
        # applicable, so it does NOT start and the pending choice stays.
        start = RecordingCommand({"onOffStatus": Param("1")})
        coordinator = FakeCoordinator(_washer({"startProgram": start}))
        coordinator.pending_programs = {"washer-1": "2"}
        button = HonProgramCommandButton(
            coordinator,
            "washer-1",
            FakeClient(),
            command_name="startProgram",
            unique_suffix="start_program",
            translation_key="start_program",
            icon="mdi:play-circle",
        )
        self._attach(button)

        with self.assertRaises(HomeAssistantError) as ctx:
            await button.async_press()
        # Translatable error: the wrapper carries translation_key="command_error"
        # and the underlying detail ("not applicable") in the error placeholder.
        self.assertEqual("command_error", ctx.exception.translation_key)
        self.assertIn("not applicable", ctx.exception.translation_placeholders["error"])

        self.assertEqual(0, start.send_calls)
        self.assertEqual({"washer-1": "2"}, coordinator.pending_programs)

    async def test_unknown_option_raises(self) -> None:
        from homeassistant.exceptions import HomeAssistantError
        from custom_components.addhon.select import HonProgramSelect

        start = RecordingCommand({"program": Param(values={"1": "Cotone"})})
        coordinator = FakeCoordinator(_washer({"startProgram": start}))
        entity = HonProgramSelect(coordinator, "washer-1", FakeClient())
        self._attach(entity)

        with self.assertRaises(HomeAssistantError) as ctx:
            await entity.async_select_option("Inesistente")
        self.assertEqual("program_not_found", ctx.exception.translation_key)
        self.assertEqual("Inesistente", ctx.exception.translation_placeholders["program"])


class ProgramSelectAtRestTest(unittest.TestCase):
    """Issue #130, decision F2: at rest the select shows what Start would start.

    Lajahome's washer after a cycle: the shadow sits on the resting code 136 ("Eco
    40-60") while "Avvia programma" sends the category started last. The select showed
    the first and Start sent the second.
    """

    _PROGRAMS = ["hqd_cottons", "iot_wash_denim_jeans", "hqd_eco_40_60"]

    def _entity(self, kind="WM", **attributes):
        from custom_components.addhon.select import HonProgramSelect

        start = RecordingCommand({"program": Param(values=list(self._PROGRAMS))})
        data = _washer({"startProgram": start}, attributes={
            "programName": "hqd_eco_40_60",
            "startProgram.program": "iot_wash_denim_jeans",
            **attributes,
        })
        data["washer-1"]["type"] = kind
        entity = HonProgramSelect(FakeCoordinator(data), "washer-1", FakeClient())
        entity.hass = FakeHass()
        return entity

    def test_at_rest_the_start_target_is_shown(self) -> None:
        for mode in ("0", "1", "6", "7", "8", "9"):
            with self.subTest(machMode=mode):
                self.assertEqual("iot_wash_denim_jeans", self._entity(machMode=mode).current_option)

    def test_during_a_cycle_the_running_programme_is_shown(self) -> None:
        for mode in ("2", "3", "5"):
            with self.subTest(machMode=mode):
                self.assertEqual("hqd_eco_40_60", self._entity(machMode=mode).current_option)

    def test_a_pending_choice_still_comes_first(self) -> None:
        entity = self._entity(machMode="1")
        entity.coordinator.pending_programs = {"washer-1": "hqd_cottons"}
        self.assertEqual("hqd_cottons", entity.current_option)

    def test_the_select_reads_the_engine_s_cycle_set(self) -> None:
        # Review of PR #139 (S4): one set for the name, the cycle edges and the select.
        from unittest.mock import patch

        from custom_components.addhon import select

        with patch.object(select, "cycle_modes", return_value=frozenset({1})):
            self.assertEqual("hqd_eco_40_60", self._entity(machMode="1").current_option)

    def test_mach_mode_4_runs_on_the_dishwasher_alone(self) -> None:
        self.assertEqual("hqd_eco_40_60", self._entity("DW", machMode="4").current_option)
        self.assertEqual("iot_wash_denim_jeans", self._entity("WM", machMode="4").current_option)

    def test_the_other_types_and_an_unreadable_mode_read_as_before(self) -> None:
        for kind, mode in (
            ("REF", "1"), ("OV", "1"), ("WM", None), ("WM", "x"), ("WM", "inf"), ("WM", "nan"),
        ):
            with self.subTest(kind=kind, machMode=mode):
                attributes = {} if mode is None else {"machMode": mode}
                self.assertEqual("hqd_eco_40_60", self._entity(kind, **attributes).current_option)

    def test_the_end_of_cycle_tumbling_is_not_rest_on_the_washers(self) -> None:
        # Issue #138: a reporter's HQD washer at machMode 7 with prPhase 20 (the
        # end-of-cycle tumbling, TUMBLING on HQD) showed the last recovered programme
        # while the name sensor still said the cycle's. The app keeps the cycle's card
        # until the phase is READY (`apk2/analysis/issue138-beta3/16-app-ciclo-da-
        # pannello-keepfresh-machmode7.md` section 2, apk2 decomp.txt @2591537-2591543).
        for kind in ("WM", "WD"):
            with self.subTest(kind=kind):
                entity = self._entity(kind, machMode="7", prPhase="20")
                self.assertEqual("hqd_eco_40_60", entity.current_option)
                self.assertEqual("hqd_eco_40_60", self._entity(kind, machMode="7", prPhase=20.0).current_option)
                # The phase left 20, or machMode did: rest, as before.
                self.assertEqual("iot_wash_denim_jeans", self._entity(kind, machMode="7", prPhase="0").current_option)
                self.assertEqual("iot_wash_denim_jeans", self._entity(kind, machMode="7").current_option)
                self.assertEqual("iot_wash_denim_jeans", self._entity(kind, machMode="1", prPhase="20").current_option)

    def test_phase_29_is_not_rest_either(self) -> None:
        # App 2.33.5 maps 29 to TUMBLING_START in both washer tables: the cycle's card
        # stays, as at phase 20.
        for kind in ("WM", "WD"):
            with self.subTest(kind=kind):
                self.assertEqual("hqd_eco_40_60", self._entity(kind, machMode="7", prPhase="29").current_option)
                self.assertEqual("iot_wash_denim_jeans", self._entity(kind, machMode="1", prPhase="29").current_option)

    def test_the_tumbling_rule_is_the_washers_alone(self) -> None:
        for kind in ("TD", "DW"):
            for phase in ("20", "29"):
                with self.subTest(kind=kind, phase=phase):
                    self.assertEqual("iot_wash_denim_jeans", self._entity(kind, machMode="7", prPhase=phase).current_option)

    def test_a_start_target_the_list_lacks_falls_back_to_the_name(self) -> None:
        # Review of PR #139 (S6): the same rest state twice, with a running name that is
        # neither start target, so only the at-rest rule can tell the two answers apart.
        listed = self._entity(machMode="1", programName="hqd_cottons")
        self.assertEqual("iot_wash_denim_jeans", listed.current_option)
        unlisted = self._entity(
            machMode="1",
            programName="hqd_cottons",
            **{"startProgram.program": "iot_hidden_programme"},
        )
        self.assertEqual("hqd_cottons", unlisted.current_option)


_FAMILIES = REPO_ROOT / "tests" / "fixtures" / "program_families.json"


def _category(family: list[str] | None, favourite: bool = False):
    """A startProgram category double carrying only what the list filter reads."""
    parameters: dict = {}
    if family is not None:
        parameters["programFamily"] = Param(values=list(family))
    if favourite:
        parameters["favourite"] = Param(value="1")
    return types.SimpleNamespace(parameters=parameters)


def _catalog_appliance(app_type: str, categories: dict, attributes: dict | None = None):
    """An appliance whose startProgram offers `categories` (code -> category double)."""
    start = RecordingCommand({"program": Param(values=list(categories))})
    start.categories = categories
    return {
        "dev-1": {
            "type": app_type,
            "name": "Device",
            "appliance": types.SimpleNamespace(commands={"startProgram": start}),
            "attributes": attributes or {},
            "settings": {},
        }
    }


def _real_catalog(name: str) -> tuple[str, dict]:
    import json

    entry = json.loads(_FAMILIES.read_text(encoding="utf-8"))[name]
    return entry["type"], {code: _category(words) for code, words in entry["programs"].items()}


class ProgramListFilterTest(unittest.TestCase):
    """#71: the select lists what the hOn app's program list shows, by `programFamily`.

    The app's visible list is written last by `filterProgramListEpic` (apk2 decomp.txt
    @1395015): favourites, plus families containing dashboard/download/hidden (@1031170).
    On top of that we keep the check-up families (diagnostic/cleaning), which the app
    launches from its Maintenance screen and HA has no equivalent of. Data: four real
    catalogues reduced to `programFamily` in tests/fixtures/program_families.json.
    """

    def _options(self, app_type: str, categories: dict, attributes: dict | None = None):
        from custom_components.addhon.select import HonProgramSelect

        coordinator = FakeCoordinator(_catalog_appliance(app_type, categories, attributes))
        return HonProgramSelect(coordinator, "dev-1", FakeClient())

    def test_hw80_drops_the_care_and_guided_voice_programs(self) -> None:
        app_type, categories = _real_catalog("wm_haier_hw80_b14959tu1s")
        entity = self._options(app_type, categories)

        dropped = set(categories) - set(entity._attr_options)
        self.assertEqual(91, len(categories))
        self.assertEqual(66, len(entity._attr_options))
        self.assertEqual(
            {
                "iot_wash_cold_wash", "iot_wash_colored", "iot_wash_colored_delicate",
                "iot_wash_coloured", "iot_wash_cotton", "iot_wash_delicate",
                "iot_wash_delicate_dark", "iot_wash_delicate_whites", "iot_wash_handwash",
                "iot_wash_handwash_colored", "iot_wash_handwash_dark", "iot_wash_mixed",
                "iot_wash_rapid_14", "iot_wash_rapid_30", "iot_wash_rapid_44",
                "iot_wash_rapid_59", "iot_wash_resistant_colored", "iot_wash_resistant_dark",
                "iot_wash_resistant_whites", "iot_wash_rinse", "iot_wash_spin",
                "iot_wash_sport", "iot_wash_synthetic", "iot_wash_whites", "iot_wash_wool",
            },
            dropped,
        )
        # Drum clean is in the app's list (family hidden|maintenance); check-up is kept
        # although the app drops it by key, because HA has no Maintenance screen.
        self.assertIn("hqd_autoclean", entity._attr_options)
        self.assertIn("hqd_checkup", entity._attr_options)

    def test_check_up_kept_where_its_only_family_is_diagnostic(self) -> None:
        for name, kept in (
            ("wm_candy_bp49sbl8fr", {"iot_checkup", "autoclean"}),
            ("dw_haier_xs6b0s3fsb", {"iot_checkup", "dishwasher_care"}),
            ("td_haier_hd100_c367gu1", {"hqd_checkup"}),
        ):
            with self.subTest(name):
                app_type, categories = _real_catalog(name)
                entity = self._options(app_type, categories)
                self.assertLessEqual(kept, set(entity._attr_options))

    def test_every_program_select_type_is_filtered(self) -> None:
        for name, expected in (
            ("wm_candy_bp49sbl8fr", 86),
            ("td_haier_hd100_c367gu1", 45),
            ("dw_haier_xs6b0s3fsb", 37),
        ):
            with self.subTest(name):
                app_type, categories = _real_catalog(name)
                self.assertEqual(expected, len(self._options(app_type, categories)._attr_options))

    def test_favourite_is_listed_whatever_its_family(self) -> None:
        categories = {
            "hqd_cottons": _category(["dashboard"]),
            "iot_wash_cotton": _category(["guided", "voice"]),
            "Mio cotone": _category(["guided", "voice"], favourite=True),
        }
        entity = self._options("WM", categories)
        self.assertEqual(["hqd_cottons", "Mio cotone"], entity._attr_options)

    def test_program_without_family_is_listed(self) -> None:
        categories = {
            "hqd_cottons": _category(["dashboard"]),
            "iot_wash_cotton": _category(["guided", "voice"]),
            "mystery": _category(None),
        }
        entity = self._options("WM", categories)
        self.assertEqual(["hqd_cottons", "mystery"], entity._attr_options)

    def test_nothing_is_filtered_when_the_filter_would_empty_the_list(self) -> None:
        categories = {
            "iot_wash_cotton": _category(["guided", "voice"]),
            "iot_wash_whites": _category(["care"]),
        }
        entity = self._options("WM", categories)
        self.assertEqual(["iot_wash_cotton", "iot_wash_whites"], entity._attr_options)

    def test_family_words_read_off_the_engine_parameters(self) -> None:
        # The doubles above carry plain word lists; the engine hands back the schema's
        # words plus the joined default (`hidden_maintenance`), and a fixed family keeps
        # its brackets. Both must read as the same words.
        from custom_components.addhon.client.engine.parameter.enum import HonParameterEnum
        from custom_components.addhon.client.engine.parameter.fixed import HonParameterFixed
        from custom_components.addhon.select import _family_words

        enum_family = HonParameterEnum(
            "programFamily",
            {"typology": "enum", "enumValues": ["hidden", "maintenance"],
             "defaultValue": "[hidden|maintenance]"},
            "ancillaryParameters",
        )
        fixed_family = HonParameterFixed(
            "programFamily", {"typology": "fixed", "fixedValue": "[download]"},
            "ancillaryParameters",
        )
        self.assertEqual({"hidden", "maintenance"}, _family_words(enum_family))
        self.assertEqual({"download"}, _family_words(fixed_family))

    def test_running_hidden_program_leaves_the_select_empty(self) -> None:
        categories = {
            "hqd_cottons": _category(["dashboard"]),
            "iot_wash_cotton": _category(["guided", "voice"]),
        }
        entity = self._options("WM", categories, {"programName": "iot_wash_cotton"})
        self.assertIsNone(entity.current_option)


class LegacyPowerCleanupTest(unittest.TestCase):
    def test_removes_only_power_entities(self) -> None:
        from homeassistant.helpers import entity_registry as er
        from custom_components.addhon import _remove_legacy_entities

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
            RegEntry("switch.washer_alimentazione", "washer-1_power"),
            RegEntry("switch.washer_pausa", "washer-1_pause"),
            RegEntry("select.washer_programma", "washer-1_program"),
            RegEntry("sensor.washer_energia_totale", "washer-1_total_energy"),
        ])
        # Test-scoped patch: restores the registry's global functions even on
        # failure, so the other tests are not dirtied.
        self.addCleanup(setattr, er, "async_get", er.async_get)
        self.addCleanup(
            setattr, er, "async_entries_for_config_entry", er.async_entries_for_config_entry
        )
        er.async_get = lambda hass: registry
        er.async_entries_for_config_entry = lambda reg, entry_id: list(reg._entries)

        _remove_legacy_entities(FakeHass(), FakeEntry())

        # Only the "Alimentazione" entity (_power) is removed; the others stay.
        self.assertEqual(["switch.washer_alimentazione"], registry.removed)


class GetAttributesStatisticsTest(unittest.TestCase):
    def test_statistics_are_merged_into_attributes(self) -> None:
        from custom_components.addhon.hon_client import _get_attributes

        appliance = types.SimpleNamespace(
            attributes={"parameters": {"machMode": "1"}, "lastConnEvent": "x"},
            settings={"tempSel": "40"},
            statistics={
                "totalElectricityUsed": "123.4",
                "totalWaterUsed": "5000",
                "totalWashCycle": "42",
            },
        )

        attrs = _get_attributes(appliance)

        # The consumption counters from the statistics container are now visible.
        self.assertEqual("123.4", attrs["totalElectricityUsed"])
        self.assertEqual("5000", attrs["totalWaterUsed"])
        self.assertEqual("42", attrs["totalWashCycle"])
        # Real-time attributes and settings keep working.
        self.assertEqual("1", attrs["machMode"])
        self.assertEqual("40", attrs["tempSel"])

    def test_realtime_attributes_win_over_statistics_on_conflict(self) -> None:
        from custom_components.addhon.hon_client import _get_attributes

        appliance = types.SimpleNamespace(
            attributes={"parameters": {"totalElectricityUsed": "999"}},
            settings={},
            statistics={"totalElectricityUsed": "1"},
        )

        attrs = _get_attributes(appliance)

        # On a conflicting key the real-time value wins, not statistics.
        self.assertEqual("999", attrs["totalElectricityUsed"])

    def test_missing_statistics_is_tolerated(self) -> None:
        from custom_components.addhon.hon_client import _get_attributes

        appliance = types.SimpleNamespace(
            attributes={"parameters": {"machMode": "2"}},
            settings={},
        )

        attrs = _get_attributes(appliance)

        self.assertEqual("2", attrs["machMode"])

    def test_update_refreshes_statistics_even_when_attributes_exist(self) -> None:
        from custom_components.addhon.hon_client import HonClient, _get_attributes

        class Appliance:
            nick_name = "Dryer"
            appliance_type = "TD"
            unique_id = "td-1"
            commands = {}
            settings = {}
            statistics = {}
            attributes = {}

            def __init__(self) -> None:
                self.update_calls = 0
                self.statistics_calls = 0

            async def update(self) -> None:
                self.update_calls += 1
                self.attributes = {"parameters": {"machMode": "1"}}

            async def load_statistics(self) -> None:
                self.statistics_calls += 1
                self.statistics = {"programsCounter": "27"}

        appliance = Appliance()
        client = HonClient(email="user@example.com", password="secret")
        client._run_on_hon_loop = lambda coro, timeout=None: asyncio.run(coro)

        client._update_appliance_sync(appliance)

        self.assertEqual(1, appliance.update_calls)
        self.assertEqual(1, appliance.statistics_calls)
        self.assertEqual("27", _get_attributes(appliance)["programsCounter"])


class DebugUtilsTest(unittest.TestCase):
    def test_debug_utils_exports_key_sample_and_rich_param_snapshot(self) -> None:
        from custom_components.addhon.debug_utils import (
            DEBUG_KEY_SAMPLE_LIMIT,
            command_names,
            debug_key_sample,
            param_snapshot,
        )

        values = {f"k{i:03d}": i for i in range(DEBUG_KEY_SAMPLE_LIMIT + 2)}
        self.assertEqual(
            [*sorted(values.keys())[:DEBUG_KEY_SAMPLE_LIMIT], "... (+2)"],
            debug_key_sample(values),
        )

        appliance = types.SimpleNamespace(commands={"z": object(), "a": object()})
        self.assertEqual(["a", "z"], command_names(appliance))
        self.assertEqual([], command_names(types.SimpleNamespace(commands=[])))
        self.assertEqual(
            {"program": {"value": "1", "has_values": True, "values_count": 2}},
            param_snapshot({"program": Param("1", {"1": "Cotone", "2": "Sintetici"})}),
        )
        self.assertEqual({"<non-dict>": "list"}, param_snapshot([]))


class DiagnosticsTest(unittest.IsolatedAsyncioTestCase):
    async def test_config_entry_diagnostics_redacts_email_from_title(self) -> None:
        from custom_components.addhon.const import DOMAIN
        from custom_components.addhon.diagnostics import (
            async_get_config_entry_diagnostics,
        )

        entry = types.SimpleNamespace(
            entry_id="entry-1",
            title="Haier (person@example.com)",
            data={"email": "person@example.com", "password": "secret"},
            options={"scan_interval": 60},
        )
        hass = FakeHass(
            {DOMAIN: {"entry-1": {"coordinator": FakeCoordinator({})}}}
        )

        diagnostics = await async_get_config_entry_diagnostics(hass, entry)

        self.assertEqual("Haier (***@example.com)", diagnostics["entry"]["title"])
        self.assertNotIn("person", diagnostics["entry"]["title"])


class SelectLoggingTest(unittest.IsolatedAsyncioTestCase):
    async def test_added_select_log_redacts_identity(self) -> None:
        # Privacy: the INFO "Added program select" log must carry the redacted id,
        # never the appliance nickname (INFO is not gated by the debug toggles, so
        # it always lands in home-assistant.log and gets attached to public issues).
        from custom_components.addhon import select
        from custom_components.addhon.const import DOMAIN

        commands = {
            "startProgram": RecordingCommand(
                {"program": Param(values={"1": "Cotone", "2": "Sintetici"})}
            )
        }
        coordinator = FakeCoordinator(_washer(commands))
        hass = FakeHass(
            {DOMAIN: {"entry-1": {"coordinator": coordinator, "client": FakeClient()}}}
        )
        added: list = []

        with self.assertLogs(select._LOGGER.name, level="INFO") as logs:
            await select.async_setup_entry(hass, FakeEntry(), added.extend)

        added = [e for e in added if not getattr(e, "_addhon_account", False)]
        self.assertEqual(1, len(added))
        blob = "\n".join(logs.output)
        self.assertIn("Added program select: id=***", blob)
        self.assertNotIn("Washer", blob)
        self.assertNotIn("washer-1", blob)


class SwitchLoggingTest(unittest.IsolatedAsyncioTestCase):
    async def test_added_switch_log_only_emitted_when_entity_is_created(self) -> None:
        from custom_components.addhon import switch
        from custom_components.addhon.const import DOMAIN

        missing_resume = {"pauseProgram": RecordingCommand()}
        coordinator = FakeCoordinator(_washer(missing_resume))
        hass = FakeHass(
            {DOMAIN: {"entry-1": {"coordinator": coordinator, "client": FakeClient()}}}
        )
        added: list = []

        with self.assertNoLogs(switch._LOGGER.name, level="INFO"):
            await switch.async_setup_entry(hass, FakeEntry(), added.extend)

        # Ignore the account-level debug switches added once per entry.
        added = [e for e in added if not getattr(e, "_addhon_account", False)]
        self.assertEqual([], added)

        complete_commands = {
            "pauseProgram": RecordingCommand(),
            "resumeProgram": RecordingCommand(),
        }
        coordinator = FakeCoordinator(_washer(complete_commands))
        hass = FakeHass(
            {DOMAIN: {"entry-1": {"coordinator": coordinator, "client": FakeClient()}}}
        )
        added = []

        with self.assertLogs(switch._LOGGER.name, level="INFO") as logs:
            await switch.async_setup_entry(hass, FakeEntry(), added.extend)

        added = [e for e in added if not getattr(e, "_addhon_account", False)]
        self.assertEqual(1, len(added))
        # Privacy: the INFO "added" log must carry the redacted id, never the
        # nickname (it lands in home-assistant.log even with debug off).
        blob = "\n".join(logs.output)
        self.assertIn("Added pause switch: id=***", blob)
        self.assertNotIn("Washer", blob)
        self.assertNotIn("washer-1", blob)


class DebugLoggingGuardTest(unittest.IsolatedAsyncioTestCase):
    def _attach(self, entity) -> None:
        entity.hass = FakeHass()

    def _force_info_logging(self, logger: logging.Logger) -> None:
        original_level = logger.level
        logger.setLevel(logging.INFO)
        self.addCleanup(logger.setLevel, original_level)

    def _replace_snapshot_with_failure(self, module) -> None:
        # The AC settings send moved to ac_command, which builds no param_snapshot,
        # so the climate module may not expose param_snapshot/_param_snapshot at all.
        # When neither exists there is nothing to guard -> no-op (the send is then
        # only checked for correctness below).
        name = "param_snapshot" if hasattr(module, "param_snapshot") else "_param_snapshot"
        if not hasattr(module, name):
            return
        original = getattr(module, name)

        def fail_if_called(params):
            raise AssertionError("param snapshot should not be built outside DEBUG")

        setattr(module, name, fail_if_called)
        self.addCleanup(setattr, module, name, original)

    async def test_button_does_not_build_param_snapshot_when_debug_is_disabled(self) -> None:
        from custom_components.addhon import button

        start = RecordingCommand({"program": Param(values={"1": "Cotone"})})
        coordinator = FakeCoordinator(_washer({"startProgram": start}))
        entity = button.HonProgramCommandButton(
            coordinator,
            "washer-1",
            FakeClient(),
            command_name="startProgram",
            unique_suffix="start_program",
            translation_key="start_program",
            icon="mdi:play-circle",
        )
        self._attach(entity)
        self._force_info_logging(button._LOGGER)
        self._replace_snapshot_with_failure(button)

        await entity.async_press()

        self.assertEqual(1, start.send_calls)

    async def test_climate_does_not_build_param_snapshot_when_debug_is_disabled(self) -> None:
        from custom_components.addhon import climate

        settings = RecordingCommand({"tempSel": Param("20")})
        appliance = types.SimpleNamespace(commands={"settings": settings})
        coordinator = FakeCoordinator(_ac({"settings": settings}))
        entity = climate.HaierClimateEntity(coordinator, "ac-1", FakeClient())
        self._attach(entity)
        self._force_info_logging(climate._LOGGER)
        self._replace_snapshot_with_failure(climate)

        await entity._send_command_in_executor(
            FakeClient(), appliance, {"tempSel": "21"}
        )

        self.assertEqual("21", settings.parameters["tempSel"].value)
        self.assertEqual(1, settings.send_calls)


if __name__ == "__main__":
    unittest.main()
