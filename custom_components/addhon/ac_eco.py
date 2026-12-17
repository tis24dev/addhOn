# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The air conditioner's Eco mode, as the hOn app 2.30.7 drives it (apk2 decomp.txt).

Eco is not a parameter of the unit. It is `ancillaryParameters.ecoMode` of the current
programme's `startProgram`, and it travels only with that start: the programme screen
(`AirConditionerProgramDetail`, @4537870) merges it into the ancillaries it sends
(@4542790-4542793), never into `settings`.

Turning it on (@4540682-4540721) writes `ecoMode` '1', puts `rapidMode`,
`silentSleepStatus` and `muteStatus` to '0' and sets the fan to the first value the
programme's own `windSpeed` lists (`String(parameters.windSpeed.enumValues[0])` of the
programme `getProgramByName` returns, @4539345-4539389). Turning it off writes '0' and
gives back the programme's default temperature (`defaultCommandParameters.tempSel`,
@4538103) and the fan chosen before (`useState(windSpeed)` @4539027, moved by a fan
change @4544940). On send, with `ecoMode` '1', `tempSel` and the two
louvres come from the programme's eco rule (`getEcoMode` OBJECT, @2243862-2244273,
written over the body at @4542735-4542843); its `windSpeed` is the one chosen, which
the rule only bounds. The cloud does not apply a rule echoed in the body (live AC,
2026-11-26, apk2/analysis/issue150-programrules-ac-mik.md): the values go in clear.

The unit reports nothing back: the app shows Eco on when the last command carried
`ecoMode` '1' (@4538645) and the shadow still matches the rule (`getEcoMode` VALUE).
"""
from __future__ import annotations

from collections.abc import Mapping
import json
import re
from typing import Any

from .const import AC_MODE_MAP, AC_PROGRAM_MAP
from .hon_commands import get_command

ECO_MODE_PARAM = "ecoMode"
# What Eco sets and turning it off gives back to the programme's own values rather
# than to the unit's current ones (issue #160, owner's decision of 2026-12-17): the
# app restores the programme's setpoint and the fan chosen before (@4538103,
# @4539027); the louvres follow the rule, so they go back with it.
ECO_VALUE_KEYS = ("tempSel", "windSpeed", "windDirectionHorizontal", "windDirectionVertical")
ECO_ON = "1"
ECO_OFF = "0"
STARTPROGRAM_COMMAND = "startProgram"
# What turning Eco on also puts to '0' (@4540682-4540721).
ECO_CLEARED_FLAGS = ("rapidMode", "silentSleepStatus", "muteStatus")
# `getEcoMode` reads the louvre and fan rules under the key "1|4" when machMode is
# cool ('1') or heat ('4'), and under "" (no rule) otherwise (@2243862, ip 476-496).
_LOUVRE_FAN_MODES = ("1", "4")
_LOUVRE_FAN_KEY = "1|4"
_LEADING_INT = re.compile(r"\s*([+-]?\d+)")


def _text(value: Any) -> str | None:
    """`value` as the wire text, None for a missing one."""
    value = getattr(value, "value", value)
    if value is None or value == "":
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def _js_int(value: Any) -> int | None:
    """JavaScript's `parseInt(value)`: the leading integer, None for NaN."""
    match = _LEADING_INT.match(str(value))
    return int(match.group(1)) if match else None


def rule_tree(value: Any) -> Mapping[str, Any] | None:
    """The `programRules` tree, parsed as the app does when it is a JSON string."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, Mapping) else None


def _rule_node(tree: Mapping[str, Any], target: str, key: str) -> Mapping[str, Any]:
    """`tree[target].ecoMode[1].machMode[key]`, {} where a step is missing."""
    node: Any = tree.get(target)
    for step in ("ecoMode", ECO_ON, "machMode", key):
        node = node.get(step) if isinstance(node, Mapping) else None
    return node if isinstance(node, Mapping) else {}


def eco_rule(rules: Any, mach_mode: Any) -> dict[str, Any] | None:
    """The eco rule for `mach_mode`, None when there is no rule tree.

    `tempSel` and the louvres are the rule's fixed values (None where the rule has
    none); `windSpeed` is the list of fan speeds the rule allows, None without one.
    """
    tree = rule_tree(rules)
    if tree is None:
        return None
    mode = _text(mach_mode) or ""
    louvre_key = _LOUVRE_FAN_KEY if mode in _LOUVRE_FAN_MODES else ""
    fan = _rule_node(tree, "windSpeed", louvre_key).get("enumValues")
    if isinstance(fan, str):
        fan = fan.split("|")
    return {
        "tempSel": _text(_rule_node(tree, "tempSel", mode).get("fixedValue")),
        "windDirectionHorizontal": _text(
            _rule_node(tree, "windDirectionHorizontal", louvre_key).get("fixedValue")
        ),
        "windDirectionVertical": _text(
            _rule_node(tree, "windDirectionVertical", louvre_key).get("fixedValue")
        ),
        "windSpeed": [str(v) for v in fan] if isinstance(fan, list) else None,
    }


def shadow_matches_rule(rules: Any, shadow: Mapping[str, Any]) -> bool:
    """`getEcoMode` VALUE once the last command said '1' (@2243862, ip 975-1064).

    The setpoint compared as `parseInt` (a missing one is 0, a rule without one 1), both
    louvres equal to the rule's (a missing value equals a missing rule), and the fan
    among the ones the rule allows. The app also skips the louvres on a ducted unit
    (`a5 === 'duct'`); nothing here tells one apart, so they are always compared.
    """
    rule = eco_rule(rules, shadow.get("machMode"))
    if rule is None or rule["windSpeed"] is None:
        return False
    if _js_int(_text(shadow.get("tempSel")) or "0") != _js_int(rule["tempSel"] or ECO_ON):
        return False
    for louvre in ("windDirectionHorizontal", "windDirectionVertical"):
        if _text(shadow.get(louvre)) != rule[louvre]:
            return False
    return _text(shadow.get("windSpeed")) in rule["windSpeed"]


def _row_command(row: Any) -> Mapping[str, Any] | None:
    command = row.get("command") if isinstance(row, Mapping) else None
    return command if isinstance(command, Mapping) else None


def last_start(appliance: Any) -> Mapping[str, Any] | None:
    """The newest `startProgram` body known: `/history`'s, the context's, or ours.

    `/history` lists the newest first and is read at load and for a new cycle only (an
    air conditioner has no new-cycle read); the context's `commandHistory` slot, read
    on every poll, holds the last command the cloud accepted, from any client, so a
    start sent elsewhere since is found there without another request, while a
    settings command in the slot is no start and is skipped;
    `HonAppliance.last_sent_start` holds a start sent from here. The later `timestamp`
    wins (all are the body's own, same format); on a tie, the one sent from here.
    """
    candidates = []
    history = getattr(appliance, "command_history", None)
    for row in history if isinstance(history, list) else ():
        command = _row_command(row)
        if command is not None and command.get("commandName") == STARTPROGRAM_COMMAND:
            candidates.append(command)
            break
    context = getattr(appliance, "attributes", None)
    slot = _row_command(context.get("commandHistory")) if isinstance(context, Mapping) else None
    if slot is not None and slot.get("commandName") == STARTPROGRAM_COMMAND:
        candidates.append(slot)
    sent = _row_command(getattr(appliance, "last_sent_start", None))
    if sent is not None:
        candidates.append(sent)
    if not candidates:
        return None
    return max(reversed(candidates), key=lambda c: str(c.get("timestamp") or ""))


def program_category(appliance: Any, program_code: str | None) -> Any:
    """The `startProgram` category of `program_code`, None when the device has none."""
    command = get_command(appliance, STARTPROGRAM_COMMAND)
    categories = getattr(command, "categories", None) if command is not None else None
    if not program_code or not isinstance(categories, Mapping):
        return None
    return categories.get(program_code)


def declares_eco(category: Any) -> bool:
    """True when the programme lists `ecoMode` among its ancillaries."""
    params = getattr(category, "parameters", None)
    param = params.get(ECO_MODE_PARAM) if isinstance(params, Mapping) else None
    return param is not None and getattr(param, "group", None) == "ancillaryParameters"


def any_program_declares_eco(appliance: Any) -> bool:
    """True when one `startProgram` programme of the device lists `ecoMode`."""
    command = get_command(appliance, STARTPROGRAM_COMMAND)
    categories = getattr(command, "categories", None) if command is not None else None
    if not isinstance(categories, Mapping):
        return False
    return any(declares_eco(category) for category in categories.values())


def current_program(appliance: Any, mach_mode: Any) -> str | None:
    """The programme the unit runs, from its shadow `machMode`, when it lists Eco.

    The same `iot_<mode>` the climate entity starts for that mode (AC_PROGRAM_MAP).
    """
    mode = AC_MODE_MAP.get(_text(mach_mode) or "")
    program = AC_PROGRAM_MAP.get(mode) if mode else None
    return program if declares_eco(program_category(appliance, program)) else None


def _program_rules(category: Any) -> Any:
    params = getattr(category, "parameters", None)
    param = params.get("programRules") if isinstance(params, Mapping) else None
    return getattr(param, "value", None) if param is not None else None


def eco_overrides(category: Any, on: bool) -> dict[str, str]:
    """What the programme's start carries on top of its own values to turn Eco on/off.

    Off: `ecoMode` '0', the programme's values otherwise. On: `ecoMode` '1' first (the
    engine's own rules then fire, as they do on the app's screen), the three flags at
    '0', the fan at the first speed the programme lists, the setpoint and louvres the
    eco rule fixes for the programme's `machMode`. Only names the programme declares.
    """
    if not on:
        return {ECO_MODE_PARAM: ECO_OFF}
    params = getattr(category, "parameters", None)
    params = params if isinstance(params, Mapping) else {}
    out = {ECO_MODE_PARAM: ECO_ON}
    for flag in ECO_CLEARED_FLAGS:
        if flag in params:
            out[flag] = ECO_OFF
    fan = params.get("windSpeed")
    fan_values = getattr(fan, "values", None) if fan is not None else None
    if isinstance(fan_values, list) and fan_values:
        out["windSpeed"] = str(fan_values[0])
    rule = eco_rule(_program_rules(category), getattr(params.get("machMode"), "value", None))
    for name in ("tempSel", "windDirectionHorizontal", "windDirectionVertical"):
        if rule is not None and rule[name] is not None and name in params:
            out[name] = rule[name]
    return out


def eco_shown(appliance: Any, shadow: Mapping[str, Any]) -> bool:
    """Eco as the app shows it: the last start carried `ecoMode` '1' and the shadow
    still matches that programme's rule (its echoed `programRules`, else the catalog's).
    """
    command = last_start(appliance)
    if command is None:
        return False
    ancillaries = command.get("ancillaryParameters")
    ancillaries = ancillaries if isinstance(ancillaries, Mapping) else {}
    if _text(ancillaries.get(ECO_MODE_PARAM)) != ECO_ON:
        return False
    rules = ancillaries.get("programRules")
    if rule_tree(rules) is None:
        program = str(command.get("programName") or "").split(".")[-1].lower()
        rules = _program_rules(program_category(appliance, program))
    return shadow_matches_rule(rules, shadow)
