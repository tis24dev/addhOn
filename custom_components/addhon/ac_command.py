# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Shared sending of the air conditioner's `settings` command.

Both the climate entity (mode/temp/fan/swing) and the AC switches modify the SAME
the `settings` command, which on send transmits ALL of its parameters. So every
send must apply the same sanitization of
`windDirectionVertical`/`windDirectionHorizontal`: the device may report them as 0
(a value not allowed by the enumValues) and the API would reject the command.
Centralizing this here avoids divergences between climate.py and switch.py.
"""
from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
import logging
from types import MappingProxyType

from homeassistant.exceptions import HomeAssistantError

from .client.engine.appliance import shadow_unsynced_keys
from .client.engine.exceptions import ApiError
from .client.engine.parameter.fixed import HonParameterFixed
from .client.engine.parameter.program import HonParameterProgram
from .const import AC_PROGRAM_SIMPLE_START, DOMAIN, PROGRAM_PARAM_NAMES
from .hon_commands import (
    action_turn,
    async_send_command,
    command_param,
    get_command,
    in_program_turn,
)
from .param_rollback import restore_params, snapshot_params

_LOGGER = logging.getLogger(__name__)

AC_START_COMMAND = "startProgram"
AC_STOP_COMMAND = "stopProgram"
# The AC settings switches not built where the schema fixes their parameter at '0',
# as {switch key: parameter}. The list is closed to these three (owner's decisions of
# 2026-12-22). "Fixed at '0'" alone does NOT prove a command is ignored: on a live
# AS68PDAHRA the three others tried, `freshAirStatus`, `lockStatus` and
# `electricHeatingStatus`, are fixed the same way and were reported on after a send,
# while `lightStatus`, `halfDegreeSettingStatus` and `energySavingStatus` stayed at 0.
# One model only. Do not add a parameter here from the schema alone.
AC_WITHHELD_SWITCHES: Mapping[str, str] = MappingProxyType({
    "energy_saving": "energySavingStatus",
    "light": "lightStatus",
    "half_degree": "halfDegreeSettingStatus",
})

# Wind-direction parameters that may be 0 (device off): to be sanitized.
AC_WIND_DIR_PARAMS = ("windDirectionVertical", "windDirectionHorizontal")
AC_SWING_V_PARAM = "windDirectionVertical"
AC_SWING_V_ON = "8"  # 8 = vertical oscillation


def settings_param(appliance, name):
    """Return the `name` parameter of the `settings` command, or None if absent."""
    commands = getattr(appliance, "commands", None)
    commands = commands if isinstance(commands, dict) else {}
    settings = commands.get("settings")
    params = getattr(settings, "parameters", None) if settings is not None else None
    if isinstance(params, dict):
        return params.get(name)
    return None


def _fixed_at_zero(param) -> bool:
    return (
        getattr(param, "typology", None) == "fixed"
        and str(getattr(param, "schema_value", None)) == "0"
    )


def ac_switch_withheld(appliance, key: str) -> bool:
    """True when the AC switch `key` is not to be built on this unit.

    Only for the keys of `AC_WITHHELD_SWITCHES`, and only for an air conditioner: the
    caller checks the type, since the light of a wine cellar or a hood is another
    matter. The shape of the rule is the app's `hasAiEcoCapability` for energy saving
    (2.33.5, apk3 decomp.txt:2168513-2168570: some program of `startProgram` carries
    the parameter and does not fix it at '0'). The switch writes `settings`, so both
    have to say no: fixed at '0' there, and in every program. True only on a positive
    answer: a missing or unreadable schema is False, so the switch and its registry
    entry stay.
    """
    param = AC_WITHHELD_SWITCHES.get(key)
    if param is None or not _fixed_at_zero(settings_param(appliance, param)):
        return False
    start = get_command(appliance, AC_START_COMMAND)
    categories = getattr(start, "categories", None)
    if not categories:
        return False
    for program in categories.values():
        parameters = getattr(program, "parameters", None)
        if not parameters:
            return False
        parameter = parameters.get(param)
        if parameter is not None and not _fixed_at_zero(parameter):
            return False
    return True


class ProgramSettings(Mapping[str, str]):
    """What an AC `startProgram` carries over its programme's own values (issue #160).

    Every programme parameter the programme leaves free (not fixed, not an ancillary,
    not the programme selector) takes the value of the same key in `settings`: the
    unit's current state, synced from the shadow, plus the key beep Home Assistant
    wrote (issue #152). Before, a start went out with the schema defaults: louvre 5,
    setpoint 22, fan auto, whatever the unit was set to. A value the programme
    refuses is left out, except a louvre, which takes the safe value the `settings`
    path uses (`sanitize_wind_direction`). `onOffStatus` is never copied and the
    self-clean flags go as "0"; `machMode` is copied on `iot_simple_start` only, the
    power on resuming the last mode, since on a mode's programme the mode is the
    programme (owner's decisions of 2026-12-17). `keep` names keys sent at the
    programme's schema value (Eco off: its setpoint, fan and louvres, as the app gives
    them back from `defaultCommandParameters`, apk2 decomp.txt @4538103), not at the
    category's live value, which after a restart holds the last start recovered from
    the history (an Eco start's 26 included). `extra` goes on top and last, so a rule
    an `extra` key fires (the Eco mode) still has the last word.

    Read when walked, inside the send coroutine after the programme is applied, as
    `async_send_program` walks it: a key beep written in the same moment is the one
    that goes out (review of PR #159). `items()` reads ONE snapshot: the sender assigns
    each value as it walks, and a rule an earlier value fires may narrow a later key,
    so a key read again afterwards could be gone (KeyError, review of #160).
    """

    def __init__(
        self, appliance, program_code: str | None,
        extra: Mapping[str, str] | None = None, keep: Collection[str] = (),
    ) -> None:
        self._appliance = appliance
        self._program_code = program_code
        self._extra = dict(extra or {})
        self._keep = frozenset(keep)

    def _current(self) -> dict[str, str]:
        base = _program_settings_now(
            self._appliance, self._program_code, self._keep, frozenset(self._extra)
        )
        out = {key: value for key, value in base.items() if key not in self._extra}
        out.update(self._extra)
        return out

    def __getitem__(self, key: str) -> str:
        return self._current()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._current())

    def items(self):  # type: ignore[override]
        """Keys and values of one snapshot, read once: what the sender walks."""
        return self._current().items()

    def __len__(self) -> int:
        return len(self._current())

    def __repr__(self) -> str:
        return repr(self._current())


def program_settings(
    appliance, program_code: str | None, extra: Mapping[str, str] | None = None,
    keep: Collection[str] = (),
) -> ProgramSettings:
    """The `settings` values an AC programme start carries, `extra` on top (`ProgramSettings`)."""
    return ProgramSettings(appliance, program_code, extra, keep)


# Never copied from `settings` into a start: the programme turns the unit on.
_NEVER_CARRIED = frozenset({"onOffStatus", *PROGRAM_PARAM_NAMES})


def _program_parameters(appliance, program_code: str | None) -> Mapping:
    """The parameters of `program_code`'s `startProgram` category, else the active one's."""
    command = get_command(appliance, AC_START_COMMAND)
    if command is None:
        return {}
    categories = getattr(command, "categories", None)
    if program_code and isinstance(categories, Mapping):
        command = categories.get(program_code, command)
    params = getattr(command, "parameters", None)
    return params if isinstance(params, Mapping) else {}


def _program_settings_now(
    appliance, program_code: str | None, keep: Collection[str] = (),
    skip: Collection[str] = (),
) -> dict[str, str]:
    """The values a start carries, each one tried on the programme's own setter.

    Tried in the order the sender assigns them, then every parameter is put back: a
    rule an earlier value fires can narrow a later key, and a value the setter
    refuses there would abort the whole start (review of #160). A refused value is
    left out, a refused louvre takes the safe value, as the docstring of
    `ProgramSettings` says. `skip` (the `extra` keys, sent last) is not tried here.
    """
    params = _program_parameters(appliance, program_code)
    if not isinstance(params, dict):
        return {}
    out: dict[str, str] = {}
    snapshots = snapshot_params(params)
    try:
        for name, param in list(params.items()):
            if name in _NEVER_CARRIED or name in skip or not _free_parameter(param):
                continue
            if name == "machMode" and program_code != AC_PROGRAM_SIMPLE_START:
                continue
            if name in keep:
                # The category is at the programme's own limits here, never at Eco's. No
                # Eco start is in flight: the sends of one appliance take turns
                # (`in_program_turn`). After a restart the history recovery writes the
                # recorded `parameters` only, and `ecoMode` is an ancillary: no AC start
                # recorded in our dumps carries it among them.
                value = getattr(param, "schema_value", None)
            elif name in AC_SELF_CLEAN_PARAMS:
                value = "0"
            else:
                value = getattr(settings_param(appliance, name), "value", None)
            if value is None or str(value) == "":
                continue
            value = str(value)
            if not _try_value(param, value):
                # A `keep` louvre goes at the programme's own position or not at all:
                # a substitute would be picked among the values left, Eco's if narrowed.
                substitute = name in AC_WIND_DIR_PARAMS and name not in keep
                safe = _safe_wind_value(name, param) if substitute else None
                if safe is None or not _try_value(param, safe):
                    _LOGGER.debug(
                        "AC start: %s=%r not accepted by %s, programme value kept",
                        name, value, program_code,
                    )
                    continue
                value = safe
            out[name] = value
    finally:
        restore_params(params, snapshots)
    return out


def _free_parameter(param) -> bool:
    """True for a programme parameter a start may set: not fixed, not an ancillary."""
    if isinstance(param, (HonParameterFixed, HonParameterProgram)):
        return False
    return getattr(param, "group", "parameters") != "ancillaryParameters"


def _try_value(param, value: str) -> bool:
    """True when `param`'s own setter takes `value` (the caller puts it back)."""
    try:
        param.value = value
    except ValueError:
        return False
    return True


def _safe_wind_value(name: str, param) -> str | None:
    """The louvre value `sanitize_wind_direction` would choose among `param`'s values."""
    allowed = param_allowed_values(param)
    if not allowed:
        return None
    if name == AC_SWING_V_PARAM:
        return fixed_vertical_value(allowed)
    return next((v for v in allowed if v != "0"), allowed[0])


async def async_send_ac_stop(hass, client, appliance) -> None:
    """Power the AC off as the app does: `stopProgram` with `onOffStatus` "0" alone.

    Issue #160: the full command carried all 43 parameters at their schema defaults,
    so a power off reset the louvre, setpoint and fan. The app sends
    `{onOffStatus: "0"}` and nothing else (apk2 decomp.txt @2209940 and @3937165).
    The key beep rides along as Home Assistant set it (issue #152), when the command
    declares it. Only the keys sent are mirrored into the local state, in the send's own
    turn, so a late answer cannot mark off a unit a newer start turned on (PR #162
    review); `settings` is then realigned to that state, as after a start.
    """
    if not appliance or not client:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="appliance_or_client_unavailable",
        )

    def _do_send():
        @in_program_turn(appliance)
        async def _inner():
            command = get_command(appliance, AC_STOP_COMMAND)
            if command is None:
                raise RuntimeError(f"Command '{AC_STOP_COMMAND}' not found on the device")
            params = {"onOffStatus": "0", **_unsynced_now(appliance, AC_STOP_COMMAND)}
            _LOGGER.debug("AC stop: %s %s", AC_STOP_COMMAND, params)
            # The command's own ancillaries ride along, as in the app's stop: it
            # replaces `parameters` alone and keeps `ancillaryParameters` (apk2
            # decomp.txt @2209922-2209940). On the AC models seen they are the fixed
            # `remoteActionable` and `remoteVisible`, no setting among them.
            await command.send_exact(params)
            for name, arguments in (
                ("sync_payload_to_params", (params,)),
                ("sync_params_to_command", ("settings", params)),
            ):
                if callable(sync := getattr(appliance, name, None)):
                    sync(*arguments)

        client.run_command_sync(_inner())

    try:
        async with action_turn(appliance) as turn:
            await turn.run(hass, _do_send)
    except ApiError as error:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_rejected",
        ) from error


def _unsynced_now(appliance, command_name: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in sorted(shadow_unsynced_keys(getattr(appliance, "appliance_type", None))):
        param = settings_param(appliance, name)
        value = getattr(param, "value", None) if param is not None else None
        if value is None:
            continue
        if command_name is not None and command_param(appliance, command_name, name) is None:
            continue
        out[name] = str(value)
    return out


# Self-clean flags. On the settings write path these must be 0 whenever HA starts or
# resumes an operating mode: the Haier app's startProgram payload always carries
# selfCleaningStatus=0 for a normal mode, and on single-split (1to1) installs the
# fixed-0 programRule is inert, so a mode command could otherwise ship machMode together
# with a cached selfCleaningStatus=1 and the unit runs the fan with the compressor off.
AC_SELF_CLEAN_PARAMS = ("selfCleaningStatus", "selfCleaning56Status")


def with_self_clean_off(appliance, params: dict) -> dict:
    """Return a copy of `params` with the self-clean flags forced to '0', for the flags
    the device exposes on its settings command. Capability-gated (an absent flag is not
    injected). setdefault so a caller that set the flag itself is never overridden."""
    out = dict(params)
    for name in AC_SELF_CLEAN_PARAMS:
        if settings_param(appliance, name) is not None:
            out.setdefault(name, "0")
    return out


# What turning one AC flag on (or Night off) also writes, as the app's program screen
# does (`AirConditionerProgramDetail`, apk2 decomp.txt @4540860-4541150), minus what
# the unit already does by itself. Live on Clima bar (2026-11-27, apk2/analysis/
# repo-esterni-2026-11-27/H-esclusioni-ac.md section 7): Rapid sent with Silent on came back
# with Silent off, so Rapid needs nothing for Silent; Rapid sent with Night on kept
# both, and Night sent with the display on kept the display on, so those two the app's
# way. Silent on turning Rapid off is the app's rule, not seen live. The fan speed the
# app also moves is left alone. Owner's decisions of 2026-11-27.
AC_FLAG_COMPANIONS: dict[tuple[str, str], dict[str, str]] = {
    ("rapidMode", "1"): {"silentSleepStatus": "0"},
    ("silentSleepStatus", "1"): {"rapidMode": "0", "screenDisplayStatus": "0"},
    ("silentSleepStatus", "0"): {"screenDisplayStatus": "1"},
    ("muteStatus", "1"): {"rapidMode": "0"},
}


def with_flag_companions(appliance, param: str, value: str) -> dict:
    """`{param: value}` plus the flags the app writes with it (AC_FLAG_COMPANIONS).

    Capability-gated as `with_self_clean_off`: a companion the device's settings
    command does not declare is not injected.
    """
    out = {param: value}
    for name, companion in AC_FLAG_COMPANIONS.get((param, value), {}).items():
        if settings_param(appliance, name) is not None:
            out[name] = companion
    return out


def param_allowed_values(param) -> list[str]:
    """Allowed values (as strings) of an enum parameter, or [] if not an enum."""
    values = getattr(param, "values", None)
    if not isinstance(values, list):
        return []
    return [str(v) for v in values]


def fixed_vertical_value(allowed: list[str]) -> str:
    """FIXED (non-swing) vertical position among the allowed ones; never 0."""
    fixed = [v for v in allowed if v != AC_SWING_V_ON]
    if "2" in fixed:
        return "2"
    return fixed[0] if fixed else AC_SWING_V_ON


def sanitize_wind_direction(command_params: dict) -> None:
    """Reset windDirectionVertical/Horizontal to an allowed value if the current
    one is not (e.g. 0 when off). Does not touch already-valid parameters."""
    for key in AC_WIND_DIR_PARAMS:
        param = command_params.get(key)
        if param is None:
            continue
        allowed = param_allowed_values(param)
        if not allowed:
            continue
        current = str(getattr(param, "value", ""))
        if current in allowed:
            continue
        safe = (
            fixed_vertical_value(allowed)
            if key == AC_SWING_V_PARAM
            else next((v for v in allowed if v != "0"), allowed[0])
        )
        try:
            param.value = safe
            _LOGGER.debug(
                "AC settings: sanitized %s from %r to %s (allowed=%s)", key, current, safe, allowed
            )
        except Exception as err:  # pragma: no cover - defensive
            _LOGGER.warning(
                "AC settings: unable to sanitize %s (value %r): %s", key, current, err
            )


async def async_send_settings(hass, client, appliance, params: dict) -> None:
    """Apply `params` to the AC's `settings` command and send it.

    Sanitizes windDirection* before sending (never 0): the requested values win
    anyway. Delegates to the generic sender (hon_commands.async_send_command),
    which handles command/parameter lookup, rollback and execution on the client's
    dedicated loop; the AC sanitization is plugged in as a pre_send hook.

    In turn with the starts and the power off: the whole group goes out, `onOffStatus`
    and `machMode` included where the model has them, so a temperature set while a start
    was awaiting its answer switched the unit off again (PR #162 review).
    """
    await async_send_command(
        hass, client, appliance, "settings", params,
        pre_send=sanitize_wind_direction, in_turn=True,
    )
