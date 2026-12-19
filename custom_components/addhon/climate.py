# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Climate entity for Haier hOn - air conditioner AS35PBPHRA-PRE."""
from __future__ import annotations

import logging
import math

from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import ClimateEntityFeature, HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .base_entity import HonBaseEntity
from .const import (
    APPLIANCE_AC,
    DOMAIN,
    AC_MODE_MAP,
    AC_MODE_MAP_REVERSE,
    AC_FAN_MAP,
    AC_FAN_MAP_REVERSE,
    AC_ATTR_MODE,
    AC_ATTR_TEMP,
    AC_TEMP_PARAM,
    AC_MODE_PARAM,
    AC_FAN_PARAM,
    AC_ATTR_ON_OFF,
    AC_ATTR_CURRENT_TEMP,
    AC_ATTR_FAN_SPEED,
    AC_ATTR_SWING_V,
    AC_SWING_V_PARAM,
    AC_SWING_V_ON,
    AC_SWING_MODE_ON,
    AC_SWING_MODE_OFF,
    AC_PROGRAM_MAP,
    AC_PROGRAM_SIMPLE_START,
    PROGRAM_PARAM_NAMES,
)
from .debug_utils import command_names, redact_id
from .ac_command import (
    async_send_ac_stop,
    async_send_settings,
    fixed_vertical_value,
    param_allowed_values,
    program_settings,
    settings_param,
    with_self_clean_off,
)
from .hon_commands import action_turn, param_range, param_values
from .program_options import async_send_program, startprogram_command

_LOGGER = logging.getLogger(__name__)

# Full HA mode list, used as the fallback when the device's machMode enum is not
# readable (so a device we cannot introspect keeps offering every mode, as before).
_DEFAULT_HVAC_MODES = [
    HVACMode.OFF,
    HVACMode.AUTO,
    HVACMode.COOL,
    HVACMode.DRY,
    HVACMode.HEAT,
    HVACMode.FAN_ONLY,
]


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Configure the climate entity based on the coordinator."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    coordinator = entry_data["coordinator"]
    client = entry_data["client"]
    entities = []
    for aid, data in coordinator.data.items():
        appliance = data.get("appliance")
        _LOGGER.debug(
            "Climate debug: evaluating appliance '%s' id=%s type=%s commands=%s attributes=%d",
            data.get("name"),
            redact_id(aid),
            data.get("type"),
            command_names(appliance),
            len(data.get("attributes", {})) if isinstance(data.get("attributes"), dict) else 0,
        )
        if data.get("type") == APPLIANCE_AC:
            entities.append(HaierClimateEntity(coordinator, aid, client))
            _LOGGER.debug("Climate debug: created climate entity for id=%s", redact_id(aid))
    async_add_entities(entities)


class HaierClimateEntity(HonBaseEntity, ClimateEntity):
    """Representation of the Haier hOn air conditioner."""

    # Both spellings of the temperature API (issue #144), as on the water heater: Home
    # Assistant 2026.11 uses the `native_*` names without a warning where a class
    # provides both, the releases before it know only the others. On the class, not set
    # in `__init__`: there a write to the old name is itself reported on 2026.11. The
    # old names go once the minimum is 2026.11.
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_temperature_unit = UnitOfTemperature.CELSIUS

    def __init__(self, coordinator, appliance_id: str, client=None) -> None:
        super().__init__(coordinator, appliance_id, client)
        self._attr_name = None
        self._attr_unique_id = f"{appliance_id}_climate"
        # Setpoint range/step read from the device's real tempSel parameter (see
        # min_temp/max_temp/target_temperature_step below), not hardcoded: a model
        # with a different range or half-degree step must be honoured so the UI
        # only offers values the device accepts. Fallback to 16-30/1.0 if absent.
        self._temp_param = settings_param(self._appliance, AC_TEMP_PARAM)
        self._temp_fallback_range = (
            param_range(self._temp_param) if self._temp_param is not None else None
        ) or (16.0, 30.0, 1.0)
        self._attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        # Swing: exposed ONLY if the device actually has windDirectionVertical among
        # the settings command parameters (capability-gate). Avoids offering a
        # control that the model does not support.
        swing_param = settings_param(self._appliance, AC_SWING_V_PARAM)
        self._swing_supported = swing_param is not None
        if self._swing_supported:
            self._attr_supported_features |= ClimateEntityFeature.SWING_MODE
            self._attr_swing_modes = [AC_SWING_MODE_OFF, AC_SWING_MODE_ON]
        # hvac_modes / fan_modes derived from the device's real machMode/windSpeed
        # enum (capability-gate, like swing above): the UI must not offer a mode
        # the device would reject at runtime. When the enum is NOT readable (param
        # absent or no values, e.g. a model ported without a runtime schema) we
        # fall back to the full HA list to avoid hiding modes a device supports but
        # does not expose -- the engine enum setter still rejects an invalid value.
        self._attr_hvac_modes = self._derive_hvac_modes()
        self._attr_fan_modes = self._derive_fan_modes()
        _LOGGER.debug(
            "Climate debug: initialized '%s' id=%s hvac_modes=%s fan_modes=%s temp_range=%s-%s",
            redact_id(self._attr_unique_id, appliance_id),
            redact_id(appliance_id),
            self._attr_hvac_modes,
            self._attr_fan_modes,
            self.min_temp,
            self.max_temp,
        )

    def _derive_hvac_modes(self) -> list[HVACMode]:
        """Supported HVAC modes from the device's machMode enum (OFF always present).

        Falls back to the full HA list when the enum is unreadable (param absent or
        empty values), to avoid regressing devices we cannot introspect.
        """
        param = settings_param(self._appliance, AC_MODE_PARAM)
        values = param_allowed_values(param) if param is not None else []
        if not values:
            return list(_DEFAULT_HVAC_MODES)
        modes = [HVACMode.OFF]  # OFF is onOffStatus, never a machMode value
        for code in values:  # keep the device's enum order (stable)
            name = AC_MODE_MAP.get(str(code))
            if name is None:
                continue
            try:
                mode = HVACMode(name)
            except ValueError:
                continue
            if mode not in modes:
                modes.append(mode)
        # Only OFF resolved (enum present but none mapped): keep the full list.
        return modes if len(modes) > 1 else list(_DEFAULT_HVAC_MODES)

    def _derive_fan_modes(self) -> list[str]:
        """Supported fan modes from the device's windSpeed enum, full list as fallback."""
        param = settings_param(self._appliance, AC_FAN_PARAM)
        values = param_allowed_values(param) if param is not None else []
        if not values:
            return list(AC_FAN_MAP_REVERSE.keys())
        modes: list[str] = []
        for code in values:
            name = AC_FAN_MAP.get(str(code))
            if name and name not in modes:
                modes.append(name)
        return modes or list(AC_FAN_MAP_REVERSE.keys())

    @property
    def _live_temp_range(self) -> tuple[float, float, float]:
        """(min, max, step) read from the runtime tempSel parameter, fallback to snapshot."""
        return param_range(self._temp_param) or self._temp_fallback_range

    @property
    def min_temp(self) -> float:
        return self._live_temp_range[0]

    @property
    def max_temp(self) -> float:
        return self._live_temp_range[1]

    @property
    def target_temperature_step(self) -> float:
        return self._live_temp_range[2]

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Return the current HVAC state, translating the const.py string into the HA enum."""
        on_off = self._get_attr(AC_ATTR_ON_OFF, "0")
        if str(on_off) == "0":
            _LOGGER.debug(
                "Climate debug: hvac_mode '%s' id=%s onOffStatus=%s -> OFF",
                redact_id(self._attr_unique_id, self._appliance_id),
                redact_id(self._appliance_id),
                on_off,
            )
            return HVACMode.OFF

        # Read machMode (e.g. "2") using the constant from const.py. NO default: a
        # powered-on unit whose current mode is absent (settings.machMode missing) must
        # report unknown (None), not a guessed mode. Defaulting to "1" here coerced an
        # absent mode into COOL, defeating the unknown-state contract below.
        raw_mode = self._get_attr(AC_ATTR_MODE)
        if raw_mode is None:
            _LOGGER.debug(
                "Climate debug: machMode missing id=%s -> hvac_mode None",
                redact_id(self._appliance_id),
            )
            return None
        mode_val = str(raw_mode)

        # Retrieve the text from const.py (e.g. "cool"). No default: an unmapped raw
        # value must not be coerced into a guessed mode -- HA rejects a current option
        # outside hvac_modes ("is not a valid option") and logs a warning. Report
        # unknown (None) instead, which HA represents honestly.
        mode_str = AC_MODE_MAP.get(mode_val)
        if mode_str is None:
            _LOGGER.debug(
                "Climate debug: machMode=%s not in AC_MODE_MAP, hvac_mode -> None",
                mode_val,
            )
            return None

        # Convert the string into the correct Home Assistant enum
        try:
            mode = HVACMode(str(mode_str).lower())
        except ValueError:
            _LOGGER.debug(
                "Climate debug: machMode=%s translated to mode_str=%s invalid, hvac_mode -> None",
                mode_val,
                mode_str,
            )
            return None

        # Never report a mode outside the advertised capability list (HA would ignore
        # it and warn). With the full-list fallback this can only trigger when the
        # device exposed a restricted machMode enum that excludes the current value.
        if mode not in self._attr_hvac_modes:
            _LOGGER.debug(
                "Climate debug: hvac_mode %s not in advertised modes %s -> None",
                mode,
                self._attr_hvac_modes,
            )
            return None

        _LOGGER.debug(
            "Climate debug: hvac_mode '%s' id=%s onOffStatus=%s machMode=%s -> %s",
            redact_id(self._attr_unique_id, self._appliance_id),
            redact_id(self._appliance_id),
            on_off,
            mode_val,
            mode,
        )
        return mode

    @property
    def target_temperature(self) -> float | None:
        return self.native_target_temperature

    @property
    def native_target_temperature(self) -> float | None:
        """Return the set temperature, on the device's own grid. None if not available.

        HA's dial derives the next setpoint from this STATE, so an off-grid shadow
        reading (23.2 on a step-1 range) made every +/- ask for a value the Range
        setter refuses, and the setpoint stuck. Shown on the grid the DEVICE declares
        (half a step rounding up), as the water heater does; with no declared grid --
        only the UI fallback -- it is shown as published. What is sent is untouched:
        an off-grid write still fails loudly (decision F3 of 2026-10-06).
        """
        val = self._get_attr(AC_ATTR_TEMP)
        try:
            result = float(val) if val is not None else None
        except (ValueError, TypeError):
            _LOGGER.debug("Climate debug: target_temperature not numeric raw=%r", val)
            return None
        grid = param_range(self._temp_param) if self._temp_param is not None else None
        if result is not None and grid is not None and math.isfinite(result):
            low, _high, step = grid
            if step and step > 0:
                result = low + math.floor((result - low) / step + 0.5) * step
        _LOGGER.debug("Climate debug: target_temperature raw=%r -> %s", val, result)
        return result

    @property
    def current_temperature(self) -> float | None:
        return self.native_current_temperature

    @property
    def native_current_temperature(self) -> float | None:
        """Return the room temperature."""
        val = self._get_attr(AC_ATTR_CURRENT_TEMP)
        try:
            result = float(val) if val is not None else None
            _LOGGER.debug("Climate debug: current_temperature raw=%r -> %s", val, result)
            return result
        except (ValueError, TypeError):
            _LOGGER.debug("Climate debug: current_temperature not numeric raw=%r", val)
            return None

    @property
    def fan_mode(self) -> str | None:
        """Return the fan speed based on the reversed map."""
        val = str(self._get_attr(AC_ATTR_FAN_SPEED, "0"))
        # No default: an unmapped raw value, or one outside the advertised fan_modes,
        # must report unknown (None) rather than a guessed speed HA would reject.
        fan = AC_FAN_MAP.get(val)
        if fan is None or fan not in (self._attr_fan_modes or []):
            _LOGGER.debug("Climate debug: fan_mode raw=%s not advertised -> None", val)
            return None
        _LOGGER.debug("Climate debug: fan_mode raw=%s -> %s", val, fan)
        return fan

    @property
    def swing_mode(self) -> str | None:
        """Return 'on' if the vertical position is SWING (8), otherwise 'off'."""
        if not getattr(self, "_swing_supported", False):
            return None
        val = self._get_attr(AC_ATTR_SWING_V)
        if val is None:
            return None
        mode = AC_SWING_MODE_ON if str(val) == AC_SWING_V_ON else AC_SWING_MODE_OFF
        _LOGGER.debug("Climate debug: swing_mode windDirectionVertical=%s -> %s", val, mode)
        return mode

    def _is_program_based(self) -> bool:
        """True for AC models that drive power/mode via startProgram/stopProgram.

        The gate is the presence of a startProgram command, and nothing else. On a
        room AC the official app knows only that surface for power and mode: ON is a
        startProgram, OFF a stopProgram, and choosing a mode is simply starting the
        matching program. It never writes machMode through the settings command.

        Models such as AS35PBPHRA-PRE also expose onOffStatus/machMode inside
        `settings`, and that used to demote them to a "settings-based" class written
        that way. The device obeyed, so the divergence stayed invisible from Home
        Assistant -- but only a program command moves the cloud's active-program
        pointer. On a unit driven solely from HA the pointer keeps naming whatever
        program some other channel started last, and the app renders its program
        screen from that stale schema node: the fan enum, the temperature range and
        the vertical louvre position sequence all resolve empty. See
        apk/analysis/ac-power-mode-and-winddir-rendering.md.

        Temperature and fan stay on the settings path in both models (tempSel /
        windSpeed live on `settings` either way), so only power/mode is routed here.
        A model without startProgram keeps the settings path: it has no other surface.
        """
        return startprogram_command(self._appliance) is not None

    def _startprogram_programs(self) -> list[str]:
        """Program codes the device declares in its startProgram enum, or [].

        Reads the `program`/`prCode` parameter's .values off the startProgram
        command. Used to capability-gate a mapped program BEFORE sending it.
        """
        command = startprogram_command(self._appliance)
        params = getattr(command, "parameters", None) if command is not None else None
        if not isinstance(params, dict):
            return []
        for pname in PROGRAM_PARAM_NAMES:
            param = params.get(pname)
            if param is not None:
                return param_values(param)
        return []

    def _program_for_mode(self, hvac_mode: HVACMode) -> str:
        """Map a (non-OFF) HVAC mode to its startProgram code, capability-gated.

        FAN_ONLY special-cases to iot_fan (NOT iot_fan_only). Raises
        program_not_supported when the mode has no program mapping, or when the
        mapped program is absent from the device's live startProgram enum -- never
        silently no-op nor fall back to the settings path (which lacks onOffStatus).
        Called BEFORE the send try-block so the specific key is not rewrapped.
        """
        program_code = AC_PROGRAM_MAP.get(hvac_mode.value)
        if program_code is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="program_not_supported",
                translation_placeholders={"program": str(hvac_mode.value)},
            )
        self._assert_program_available(program_code)
        return program_code

    def _assert_program_available(self, program_code: str) -> None:
        """Guard: raise program_not_supported if the device's startProgram enum is
        readable AND does not declare `program_code`. When the enum is unreadable
        (empty) we let it through (the engine enum setter still rejects a bad value),
        mirroring the hvac_modes/fan_modes full-list fallback."""
        available = self._startprogram_programs()
        if available and program_code not in available:
            _LOGGER.debug(
                "Climate debug: program %s not in startProgram enum %s",
                program_code,
                available,
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="program_not_supported",
                translation_placeholders={"program": str(program_code)},
            )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Send the mode change.

        Settings-based model: onOffStatus (+ machMode) into the `settings` command,
        exactly as before. Program-based model: OFF -> stopProgram; a concrete mode ->
        startProgram with the mapped iot_<mode> program.
        """
        await self._async_send_hvac_mode(hvac_mode)
        await self._async_refresh_after("set_hvac_mode")

    async def _async_refresh_after(self, action: str) -> None:
        """Read the unit again after `action`'s send, outside the appliance's turn."""
        try:
            await self._async_request_command_refresh()
        except Exception as err:
            _LOGGER.error("Climate: %s error: %s", action, err, exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err

    async def _async_send_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """The send of `async_set_hvac_mode`, without the read that follows it."""
        appliance = self._appliance
        client = self._hon_client
        # Both checks BEFORE the try: a missing appliance/client must surface the
        # specific key, not be rewrapped into command_error by the except below
        # (consistent with set_temperature/fan/swing).
        if not appliance or not client:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="appliance_or_client_unavailable",
            )
        program_based = self._is_program_based()
        # Resolve + capability-gate the program BEFORE the try, so a
        # program_not_supported surfaces with its own key (like the swing gate) rather
        # than being rewrapped into command_error by the except below.
        program_code = None
        if program_based and hvac_mode != HVACMode.OFF:
            program_code = self._program_for_mode(hvac_mode)
        try:
            if hvac_mode == HVACMode.OFF:
                if program_based:
                    # Program-based OFF: stopProgram with onOffStatus="0" alone, as the
                    # app sends it, plus the key beep as Home Assistant set it (issues
                    # #152 and #160).
                    _LOGGER.debug("Climate debug: set_hvac_mode OFF -> stopProgram")
                    await async_send_ac_stop(self.hass, client, appliance)
                else:
                    _LOGGER.debug("Climate debug: set_hvac_mode OFF -> onOffStatus=0")
                    await self._send_command_in_executor(
                        client, appliance, {"onOffStatus": "0"}
                    )
            elif program_based:
                _LOGGER.debug(
                    "Climate debug: set_hvac_mode %s -> startProgram %s",
                    hvac_mode,
                    program_code,
                )
                await async_send_program(
                    self.hass, client, appliance, program_code,
                    program_settings(appliance, program_code),
                )
            else:
                # HVACMode is a StrEnum: .value returns the string directly ("cool", "heat", etc.)
                mode_str = hvac_mode.value

                # Look up the numeric code in AC_MODE_MAP_REVERSE
                mode_key = AC_MODE_MAP_REVERSE.get(mode_str, "1")
                _LOGGER.debug(
                    "Climate debug: set_hvac_mode %s -> onOffStatus=1 machMode=%s",
                    hvac_mode,
                    mode_key,
                )

                await self._send_command_in_executor(
                    client,
                    appliance,
                    with_self_clean_off(
                        appliance, {"onOffStatus": "1", "machMode": str(mode_key)}
                    ),
                )
        except Exception as err:
            _LOGGER.error("Climate: set_hvac_mode error: %s", err, exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err

    async def async_turn_on(self) -> None:
        """Turn the AC back on, restoring its last mode.

        HA convention for TURN_ON is to resume the previous operating state, not
        force a fixed mode. Settings-based model: send only onOffStatus=1, so the
        device keeps its stored machMode and resumes the last mode (the old code
        forced COOL). Program-based model: send startProgram iot_simple_start, the
        program the device uses to resume its last mode.
        """
        appliance = self._appliance
        client = self._hon_client
        if not appliance or not client:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="appliance_or_client_unavailable",
            )
        program_based = self._is_program_based()
        # Capability-gate simple-start BEFORE the try (same reasoning as set_hvac_mode).
        if program_based:
            self._assert_program_available(AC_PROGRAM_SIMPLE_START)
        try:
            if program_based:
                _LOGGER.debug(
                    "Climate debug: turn_on -> startProgram %s", AC_PROGRAM_SIMPLE_START
                )
                await async_send_program(
                    self.hass, client, appliance, AC_PROGRAM_SIMPLE_START,
                    program_settings(appliance, AC_PROGRAM_SIMPLE_START),
                )
            else:
                _LOGGER.debug("Climate debug: turn_on -> onOffStatus=1 (mode preserved)")
                await self._send_command_in_executor(
                    client, appliance, with_self_clean_off(appliance, {"onOffStatus": "1"})
                )
            await self._async_request_command_refresh()
        except Exception as err:
            _LOGGER.error("Climate: turn_on error: %s", err, exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err

    async def async_turn_off(self) -> None:
        """Turn off the air conditioner."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    def _requested_hvac_mode(self, value) -> HVACMode:
        """`value` as an HVAC mode this entity offers, else hvac_mode_not_supported.

        Home Assistant checks the `hvac_mode` of `climate.set_temperature` only for
        being an HVAC mode, not against the entity's `hvac_modes` as it does for
        `climate.set_hvac_mode`, so the check is made here.
        """
        try:
            mode = HVACMode(value)
        except ValueError:
            mode = None
        if mode is None or mode not in (self._attr_hvac_modes or []):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="hvac_mode_not_supported",
                translation_placeholders={"mode": str(getattr(value, "value", value))},
            )
        return mode

    async def async_set_temperature(self, **kwargs) -> None:
        """Send the target temperature, in this appliance's turn when a mode comes with it.

        The mode asked is compared with the current one, which a start or a power off
        still awaiting its answer is about to change: heat asked during a power off
        from heat is a start, not a setpoint alone (PR #162 review).
        """
        if kwargs.get("hvac_mode") is None:
            sent = await self._async_send_temperature(**kwargs)
        else:
            async with action_turn(self._appliance):
                sent = await self._async_send_temperature(**kwargs)
        if sent:
            await self._async_refresh_after("set_temperature")

    async def _async_send_temperature(self, **kwargs) -> bool:
        """Send the target temperature, with the `hvac_mode` it may carry.

        Returns whether anything was sent, for the read that follows.

        Home Assistant passes the `hvac_mode` of `climate.set_temperature` here as a
        keyword, it does not call `async_set_hvac_mode` (owner's decisions of
        2026-12-01, apk2/analysis/repo-esterni-2026-12-01-giro2/K-clima-hvac-mode-preset.md
        section 1):

        - no mode, or the mode the unit already runs (off included): tempSel alone,
          as before; at a unit that is off this keeps it off. HomeKit sends
          set_hvac_mode and then set_temperature with the same mode: the second call
          lands here and starts nothing again;
        - another mode, or any mode but off at a unit that is off: ONE send. Program
          based: the mode's startProgram with tempSel written over the programme's
          own; settings based: one `settings` body with onOffStatus 1, machMode and
          tempSel;
        - off at a unit that is on: tempSel first, then the unit's power-off command;
        - fan_only: the temperature is dropped, as the app disables the setpoint in
          fan mode; the mode alone goes as async_set_hvac_mode sends it, and nothing
          at all when the unit already runs fan_only.
        """
        temp = kwargs.get("temperature")
        if temp is None:
            _LOGGER.debug("Climate debug: set_temperature ignored, temperature absent kwargs=%s", kwargs)
            return False
        requested = kwargs.get("hvac_mode")
        hvac_mode = None if requested is None else self._requested_hvac_mode(requested)
        appliance = self._appliance
        client = self._hon_client
        if not appliance or not client:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="appliance_or_client_unavailable",
            )
        current = self.hvac_mode
        if hvac_mode == HVACMode.FAN_ONLY:
            # Owner's decision of 2026-12-01: in fan mode the app disables the
            # setpoint (+/- off), so the temperature is not sent.
            _LOGGER.debug(
                "Climate debug: set_temperature %s with fan_only (was %s) -> temperature ignored",
                temp,
                current,
            )
            if current == HVACMode.FAN_ONLY:
                return False
            await self._async_send_hvac_mode(HVACMode.FAN_ONLY)
            return True
        program_based = self._is_program_based()
        if hvac_mode is None or hvac_mode == current:
            plan = "temperature"
        elif hvac_mode == HVACMode.OFF:
            plan = "temperature_then_off"
        else:
            plan = "start"
        # Resolved BEFORE the try, as in async_set_hvac_mode, so a missing program or
        # machMode code surfaces with its own key, not rewrapped into command_error.
        # No COOL fallback for an unmapped mode on the settings model.
        program_code = mode_key = None
        if plan == "start":
            if program_based:
                program_code = self._program_for_mode(hvac_mode)
            else:
                mode_key = AC_MODE_MAP_REVERSE.get(hvac_mode.value)
                if mode_key is None:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="hvac_mode_not_supported",
                        translation_placeholders={"mode": str(hvac_mode.value)},
                    )
        try:
            # Do NOT int()-truncate: an integer value stays a clean int string
            # ("23"), a fractional one keeps its decimals ("23.5") and the engine
            # Range setter validates it against the device's real step/grid
            # (mirrors number.py; the old int() silently dropped the half degree).
            send_value = str(int(temp)) if float(temp).is_integer() else str(temp)
            if plan == "start" and program_based:
                _LOGGER.debug(
                    "Climate debug: set_temperature %s with %s (was %s) -> startProgram %s tempSel=%s",
                    temp,
                    hvac_mode,
                    current,
                    program_code,
                    send_value,
                )
                await async_send_program(
                    self.hass, client, appliance, program_code,
                    program_settings(appliance, program_code, extra={"tempSel": send_value}),
                )
            elif plan == "start":
                _LOGGER.debug(
                    "Climate debug: set_temperature %s with %s (was %s) -> onOffStatus=1 machMode=%s tempSel=%s",
                    temp,
                    hvac_mode,
                    current,
                    mode_key,
                    send_value,
                )
                # machMode before tempSel: the mode is applied first, so a rule it
                # fires cannot overwrite the setpoint asked for.
                await self._send_command_in_executor(
                    client,
                    appliance,
                    with_self_clean_off(
                        appliance,
                        {"onOffStatus": "1", "machMode": mode_key, "tempSel": send_value},
                    ),
                )
            else:
                _LOGGER.debug(
                    "Climate debug: set_temperature %s (hvac_mode=%s, was %s) -> tempSel=%s",
                    temp,
                    hvac_mode,
                    current,
                    send_value,
                )
                await self._send_command_in_executor(client, appliance, {"tempSel": send_value})
        except Exception as err:
            _LOGGER.error("Climate: set_temperature error: %s", err, exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err
        if plan == "temperature_then_off":
            # The setpoint is written: now the model's own power-off.
            await self._async_send_hvac_mode(HVACMode.OFF)
        return True

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Send the fan speed based on the map in const.py."""
        appliance = self._appliance
        client = self._hon_client
        if not appliance or not client:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="appliance_or_client_unavailable",
            )
        try:
            speed_key = AC_FAN_MAP_REVERSE.get(fan_mode, "5")
            _LOGGER.debug("Climate debug: set_fan_mode %s -> windSpeed=%s", fan_mode, speed_key)
            await self._send_command_in_executor(client, appliance, {"windSpeed": speed_key})
            await self._async_request_command_refresh()
        except Exception as err:
            _LOGGER.error("Climate: set_fan_mode error: %s", err, exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Enable/disable the vertical oscillation (windDirectionVertical).

        'on' -> 8 (swing). 'off' -> a fixed position ALLOWED by the device. 0 is
        NEVER sent: the valid values are read from the parameter .values.
        """
        appliance = self._appliance
        client = self._hon_client
        if not appliance or not client:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="appliance_or_client_unavailable",
            )
        param = settings_param(appliance, AC_SWING_V_PARAM)
        if param is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="swing_not_supported",
            )
        allowed = param_allowed_values(param)
        if swing_mode == AC_SWING_MODE_ON:
            target = AC_SWING_V_ON
        else:
            target = fixed_vertical_value(allowed)
            if target == AC_SWING_V_ON:
                # No genuine fixed (non-swing) position exists for this model, so
                # fixed_vertical_value fell back to the swing-ON code (8). Sending it
                # for an OFF request would START oscillation -- the opposite of what
                # was asked. Refuse instead of transmitting the wrong command.
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="swing_position_not_allowed",
                    translation_placeholders={"position": str(target), "allowed": str(allowed)},
                )
        if allowed and target not in allowed:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="swing_position_not_allowed",
                translation_placeholders={"position": str(target), "allowed": str(allowed)},
            )
        try:
            _LOGGER.debug(
                "Climate debug: set_swing_mode %s -> windDirectionVertical=%s (allowed=%s)",
                swing_mode, target, allowed,
            )
            await self._send_command_in_executor(
                client, appliance, {AC_SWING_V_PARAM: target}
            )
            await self._async_request_command_refresh()
        except HomeAssistantError:
            raise
        except Exception as err:
            _LOGGER.error("Climate: set_swing_mode error: %s", err, exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err

    async def _send_command_in_executor(self, client, appliance, params: dict) -> None:
        """Send the AC settings command (windDirection sanitation included).

        Delegates to ac_command.async_send_settings, shared with the AC switches.
        """
        await async_send_settings(self.hass, client, appliance, params)
