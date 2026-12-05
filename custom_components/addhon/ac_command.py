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

from collections.abc import Iterator, Mapping
import logging

from .client.engine.appliance import shadow_unsynced_keys
from .hon_commands import async_send_command, command_param

_LOGGER = logging.getLogger(__name__)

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


class UnsyncedSettings(Mapping[str, str]):
    """`unsynced_settings` read each time it is walked, with `extra` on top.

    The senders walk their parameters inside the send coroutine, on the client's own
    loop, right before applying them. Read there, a key beep written by the switch
    in the same moment (a scene setting it with the mode) is the value that goes out,
    not the one Home Assistant held when the mode change was asked (review of PR #159).
    """

    def __init__(
        self, appliance, command_name: str | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> None:
        self._appliance = appliance
        self._command_name = command_name
        self._extra = dict(extra or {})

    def _current(self) -> dict[str, str]:
        return {**_unsynced_now(self._appliance, self._command_name), **self._extra}

    def __getitem__(self, key: str) -> str:
        return self._current()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._current())

    def __len__(self) -> int:
        return len(self._current())

    def __repr__(self) -> str:
        return repr(self._current())


def unsynced_settings(
    appliance, command_name: str | None = None, extra: Mapping[str, str] | None = None,
) -> UnsyncedSettings:
    """The `settings` value of each key the shadow never follows, for another command.

    Issue #152: the AC `echoStatus` (the key beep) is kept in `settings`, where Home
    Assistant writes it, while `startProgram` and `stopProgram` declare it too, mandatory
    with default 0, so a mode change, a power on or off went out with the unit beeping
    again. Those sends carry the `settings` value instead: Home Assistant's last write,
    or the default when it never wrote one, so nothing changes for whoever never did.
    With `command_name`, only the keys that command declares (a send through
    `async_send_command` refuses the others); `async_send_program` skips them itself.
    `extra` goes on top (the setpoint of a start, the eco values). The value is read
    when the sender walks it, not here (`UnsyncedSettings`).
    """
    return UnsyncedSettings(appliance, command_name, extra)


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
    """
    await async_send_command(
        hass, client, appliance, "settings", params, pre_send=sanitize_wind_direction
    )
