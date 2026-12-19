# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Writable program-option controls for the programme group, discussion #35.

The group is ``const.APPLIANCE_PROGRAM_GROUP``: washer, dryer and washer-dryer from the
start, the dishwasher since issue #106. Nothing in this module is laundry-specific --
the gate reads the device's ``startProgram`` schema, never its type -- which is why the
dishwasher needed no change here, only a place in the group and rows in the tables.

These appliances expose start/stop + a program select, but no way to tune the
program (spin speed, temperature, dry level, extra rinses, delayed start, ...). Those
options are PARAMETERS of the ``startProgram`` command, not a separate service: the app
picks a program, overlays the chosen option values and sends ONE ``startProgram`` bundle.

This module is the shared core for that feature:

- the GATE: a curated candidate catalog (the decompiled-app / andre0512 superset) is
  filtered by the device's runtime ``startProgram`` schema with a ">= 2 reachable values /
  not fixed" rule. So an entity is created only when the param is genuinely settable on
  THIS model -- improving on andre0512's static per-type list, which renders a wall of
  "No disponible" controls for the params that are fixed on the user's unit. Schema =
  values; the const label maps supply labels only.
- the BUFFER + apply-on-start: option entities write to a pending-options store on the
  coordinator (parallel to PROGRAM_PENDING_STORE) and DO NOT send. The "Start program"
  button applies the buffered options to the post-swap ``startProgram`` command and sends
  once (see button.py). This mirrors the existing program buffer/apply-on-start pattern.
- the shared mixin ``HonProgramOptionEntity`` (pending read/write, live-or-pending read,
  capability gate) reused by the switch/select/number option entities.

CRITICAL gate detail: check ``option_range`` FIRST and never call ``.values`` on a
``HonParameterRange`` to count it -- the range ``.values`` enumerates min..max and a
malformed range can loop. A ``HonParameterFixed`` (or a single-value enum) fails the gate,
so the entity is never created (auto-removes the fixed toggles on the user's models).
"""
from __future__ import annotations

import logging
import time
from collections.abc import Mapping

from homeassistant.exceptions import HomeAssistantError

from .base_entity import HonBaseEntity
from .client.engine.parameter.range import HonParameterRange
from .const import (
    APPLIANCE_TD,
    APPLIANCE_WD,
    APPLIANCE_WM,
    DOMAIN,
    PROGRAM_OPTION_SOURCES,
    PROGRAM_PARAM_NAMES,
    PROGRAM_PENDING_OPTIONS,
    PROGRAM_PENDING_STORE,
)
from .client.engine.energy_label import ancillary_values
from .client.engine.exceptions import ApiError
from .debug_utils import redact_id
from .hon_commands import (
    SYNTHETIC_CATEGORY,
    action_turn,
    get_command,
    get_commands,
    in_program_turn,
    param_range,
    param_values,
)
from .param_rollback import restore_params, snapshot_params

_LOGGER = logging.getLogger(__name__)

# The single runtime command that carries the program + its options. Selecting a program
# swaps the active category (program.py / commands.py), but the command name is stable.
STARTPROGRAM_COMMAND = "startProgram"

# Safety cap when materializing the reachable values of a range parameter: a malformed
# range (huge max / tiny step) must never loop unbounded while building a select's options.
_MAX_RANGE_CHOICES = 1000


def startprogram_command(appliance):
    """The device's ``startProgram`` command, or None if absent."""
    return get_command(appliance, STARTPROGRAM_COMMAND)


# Coordinator attribute: {appliance id: the engine's `followed_starts` seen last poll}.
_FOLLOWED_STARTS_SEEN = "addhon_followed_starts_seen"
# {appliance id: {store name: monotonic instant of the last choice made in HA}}.
_PENDING_CHOICE_AT = "addhon_pending_choice_at"


def mark_pending_choice(
    coordinator, appliance_id, store_name: str, at: float | None = None
) -> None:
    """Stamp a choice buffered in HA in `store_name` for `appliance_id`.

    PR #127 review (S9): a start followed during a poll must not drop a choice the user
    made after that poll began, which is newer than the start it saw. One instant per
    store: an option chosen after the poll began says nothing about a programme chosen
    before it.
    """
    stamps = getattr(coordinator, _PENDING_CHOICE_AT, None)
    if not isinstance(stamps, dict):
        stamps = {}
        setattr(coordinator, _PENDING_CHOICE_AT, stamps)
    per = stamps.get(appliance_id)
    if not isinstance(per, dict):
        per = stamps[appliance_id] = {}
    per[store_name] = time.monotonic() if at is None else at


def forget_choices_after_followed_starts(
    coordinator, data, poll_started: float | None = None
) -> None:
    """Drop the programme and options chosen in HA once a start made elsewhere is followed.

    Issue #112, decision D2 of 2026-10-06: when the engine follows a cycle started from
    the app, another phone or the panel (``HonAppliance.followed_starts`` moves), the
    programme select and the option entities show that start, as after a reload. A
    choice buffered in Home Assistant and never started would otherwise hide it, and
    a reload drops it anyway. The first poll only takes note of the count.

    `poll_started` is the monotonic instant the poll that saw the start began: a choice
    stamped since (`mark_pending_choice`) is newer than that start and stays (PR #127
    review, S9).
    """
    stamps = getattr(coordinator, _PENDING_CHOICE_AT, None)
    stamps = stamps if isinstance(stamps, dict) else {}
    seen = getattr(coordinator, _FOLLOWED_STARTS_SEEN, None)
    if not isinstance(seen, dict):
        seen = {}
        setattr(coordinator, _FOLLOWED_STARTS_SEEN, seen)
    for appliance_id, entry in (data or {}).items():
        appliance = entry.get("appliance") if isinstance(entry, dict) else None
        count = getattr(appliance, "followed_starts", None)
        if not isinstance(count, int):
            continue
        previous = seen.get(appliance_id)
        seen[appliance_id] = count
        if previous is None or previous == count:
            continue
        chosen = stamps.get(appliance_id)
        chosen = chosen if isinstance(chosen, dict) else {}
        for name in (PROGRAM_PENDING_STORE, PROGRAM_PENDING_OPTIONS):
            chosen_at = chosen.get(name)
            if (
                poll_started is not None
                and isinstance(chosen_at, (int, float))
                and chosen_at >= poll_started
            ):
                _LOGGER.debug(
                    "Program options: a start made elsewhere was followed for %s; "
                    "the %s chosen in HA since the poll began are kept",
                    redact_id(appliance_id),
                    name,
                )
                continue
            chosen.pop(name, None)
            store = getattr(coordinator, name, None)
            if isinstance(store, dict) and store.pop(appliance_id, None) is not None:
                _LOGGER.debug(
                    "Program options: a start made elsewhere was followed for %s; "
                    "dropped the %s chosen in HA",
                    redact_id(appliance_id),
                    name,
                )


async def async_send_program(
    hass, client, appliance, program_code: str, overrides: Mapping[str, str] | None = None
) -> None:
    """Apply ``program_code`` to the ``startProgram`` command and send it, SWAP-AWARE.

    Setting the ``program``/``prCode`` parameter SWAPS the active startProgram command in
    ``appliance.commands`` (a ``HonParameterProgram`` setter does ``command.category =
    value`` -> ``appliance.commands["startProgram"] = categories[code]``, replacing the
    object), so we re-read the now-active command and send THAT, not the stale pre-swap
    object. Mirrors the proven washer flow (button.py:200-251); used by the fridge program
    select for an IMMEDIATE send (no buffer/Start-button cycle). The per-program fixed
    ancillaries (programFamily/zone/holidayMode/quickMode*/remoteActionable/remoteVisible)
    ride along in the swapped category's own schema and are serialized by ``command.send()``
    -- we never set them by hand.

    ``overrides`` ({parameter name: value}, ancillaries included) are written on the
    selected program's command for this send only: its parameters are put back as they
    were afterwards, sent or not, so the next start of that program carries none of them
    (the AC's Eco switch, `ac_eco.py`). A name the program does not declare is skipped.

    Sends to one appliance go one at a time (`in_program_turn`): the values put back here
    would otherwise be another start's, still in flight.
    """
    if not appliance or not client:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="appliance_or_client_unavailable",
        )

    def _do():
        @in_program_turn(appliance)
        async def _inner():
            commands = get_commands(appliance)
            command = commands.get(STARTPROGRAM_COMMAND)
            if command is None:
                raise RuntimeError(
                    f"Command '{STARTPROGRAM_COMMAND}' not found on the device"
                )
            params = getattr(command, "parameters", None)
            params = params if isinstance(params, dict) else {}
            # Snapshot for rollback (mirrors async_send_command). Applying the program
            # SWAPS appliance.commands[startProgram] to the selected category (a
            # HonParameterProgram setter does command.category=code; the param's own
            # __dict__ is untouched). A prCode/enum-typed program param instead mutates its
            # own value. If send() then fails we must undo BOTH possibilities, otherwise
            # select.py (which skips the refresh on error) would keep running against a
            # local command/category the cloud never accepted, until the next coordinator
            # poll. The command-pointer reset below is the load-bearing undo for the swap;
            # the param-__dict__ restore covers the value-mutating (prCode) case.
            original_command = command
            snapshots = snapshot_params(params)
            try:
                applied = False
                for pname in PROGRAM_PARAM_NAMES:
                    if pname in params:
                        params[pname].value = program_code
                        applied = True
                        break
                if not applied:
                    raise RuntimeError(
                        f"startProgram has no program parameter {PROGRAM_PARAM_NAMES} "
                        f"among {sorted(params)}"
                    )
                # Re-read after the category swap so send() targets the SELECTED program's
                # command (carrying its fixed ancillaries), not the stale pre-swap object.
                refreshed = commands.get(STARTPROGRAM_COMMAND)
                if refreshed is not None and refreshed is not command:
                    _LOGGER.debug(
                        "ProgramSend debug: startProgram swapped after program apply (%s)",
                        program_code,
                    )
                    command = refreshed
                selected = getattr(command, "parameters", None) if overrides else None
                selected = selected if isinstance(selected, dict) else {}
                selected_snapshots = snapshot_params(selected)
                try:
                    for name, value in (overrides or {}).items():
                        if name in selected:
                            selected[name].value = value
                    await command.send()
                finally:
                    restore_params(selected, selected_snapshots)
            except Exception:
                # Restore the pre-swap parameter state (shared helper copies __dict__
                # directly, so a value-mutating param does not re-fire its rules) and
                # reset the swapped command pointer to the original.
                restore_params(params, snapshots)
                commands[STARTPROGRAM_COMMAND] = original_command
                raise
            _LOGGER.debug(
                "ProgramSend debug: startProgram '%s' send completed id=%s",
                program_code,
                redact_id(getattr(appliance, "id", None)),
            )

        client.run_command_sync(_inner())

    try:
        async with action_turn(appliance):
            await hass.async_add_executor_job(_do)
    except ApiError as error:
        # The REACHABLE refusal, translated here so every program sender answers it the
        # same way the sparse dispatcher already does (`async_dispatch_patch`).
        # `HonCommand._send_parameters` raises `ApiError` on a falsy api result and its
        # message is the untranslated literal "Can't send command", which reached the
        # user as "Comando non riuscito: Can't send command" -- the exact failure the
        # dispatcher's own branch was written to remove. Without this the two halves of
        # one fridge switch answered a single cloud refusal with two different messages:
        # `command_rejected` on the off, this literal on the on.
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_rejected",
        ) from error


def startprogram_option_param(appliance, name: str):
    """Resolve option parameter ``name`` across the ``startProgram`` program categories.

    Prefers ``HonCommand.available_settings`` (the richest, non-fixed variant of the
    param across program categories -- stable across program swaps), falling back to the
    active command's ``parameters`` (and to None) so it also works with the lightweight
    fake commands used by the tests."""
    command = startprogram_command(appliance)
    if command is None:
        return None
    settings = getattr(command, "available_settings", None)
    if isinstance(settings, dict) and name in settings:
        return settings[name]
    params = getattr(command, "parameters", None)
    if isinstance(params, dict):
        return params.get(name)
    return None


def dry_time_mm_not_a_parameter(appliance) -> bool:
    """True where `dryTimeMM` is not one of the `startProgram` parameters (issue #142).

    On a Haier HQD dryer it is the timer, a parameter the user picks in minutes. On a CHG
    dryer it is an ancillary parameter that only mirrors the `dryTime` index (through the
    catalogue's `programRules`), and the app's new screen never shows it: it builds its
    controls from the category's `parameters` alone (`dictionaryParameters`, apk2
    decomp.txt @3387857-3387870). The minutes select is offered only in the first case."""
    param = startprogram_option_param(appliance, "dryTimeMM")
    return param is None or getattr(param, "group", "parameters") != "parameters"


def has_stain_rules(appliance) -> bool:
    """True when a programme of the appliance ties a stain to a temperature or a wash time.

    The catalogue says so in a category's `ancillaryParameters.programRules`: a
    `temp.stainType` or `addWashDefaultTime.stainType` map, or a `stainType` key, in its
    `enumValues` or `fixedValue` node, or straight under `programRules` (the same nodes the app's `checkStainConditions` and
    `getStainsElement` read, apk2 decomp.txt @1390611, @1391736). Where they exist the
    stain is not a free option, because the order of the choices decides whether the start
    is valid, so no stain select is offered there (issue #138). Never raises: any odd
    shape reads as False."""
    try:
        command = startprogram_command(appliance)
        categories = getattr(command, "categories", None)
        if not isinstance(categories, dict):
            return False
        for category in categories.values():
            group = getattr(category, "ancillary_group", None)
            rules = group.get("programRules") if isinstance(group, dict) else None
            if not isinstance(rules, dict):
                continue
            # The wrapped shape (`enumValues`/`fixedValue`) and the unwrapped one
            # (`programRules.<target>.<trigger>`) both appear in catalogues.
            for branch in (rules.get("enumValues"), rules.get("fixedValue"), rules):
                if not isinstance(branch, dict):
                    continue
                if "stainType" in branch:
                    return True
                for target in ("temp", "addWashDefaultTime"):
                    node = branch.get(target)
                    if isinstance(node, dict) and "stainType" in node:
                        return True
    except Exception:  # noqa: BLE001 - a gate must never take the setup down
        return False
    return False


# Issue #138, decision D5: the options read from the running cycle's activity, the two a
# washer's shadow does not report during a cycle (it keeps the 0 of rest).
CYCLE_OPTION_PARAMS = frozenset({"permanentPressStatus", "stainType"})
# Decision C2: washers and washer-dryers only. A tumble dryer has a Keep Fresh switch too,
# with no sample of its activity, and the app reads `tumblingStatus` and `antiCreaseTime`
# there instead.
_CYCLE_OPTION_TYPES = frozenset({APPLIANCE_WM, APPLIANCE_WD})


def cycle_option_raw(appliance_data: Mapping, param: str) -> str | None:
    """What the running cycle was started with for `param`, or None (issue #138).

    `appliance_data` is the appliance's coordinator entry. None for a parameter outside
    ``CYCLE_OPTION_PARAMS``, a type outside WM/WD, and an appliance without the engine's
    ``cycle_option``; otherwise its answer, which is None outside a cycle started from
    Home Assistant or the app (``HonAppliance.cycle_option``)."""
    if param not in CYCLE_OPTION_PARAMS or not isinstance(appliance_data, Mapping):
        return None
    if appliance_data.get("type") not in _CYCLE_OPTION_TYPES:
        return None
    reader = getattr(appliance_data.get("appliance"), "cycle_option", None)
    if not callable(reader):
        return None
    try:
        value = reader(param)
    except Exception:  # noqa: BLE001 - the state path falls back to the shadow
        return None
    return value if isinstance(value, str) else None


# A programme is under way in these machMode values: running, paused, delayed start
# and its running variant (MACHINE_MODE_MAP). Its catalogue values are then the ones
# of the programme it was started with, whatever is selected for the next start.
_PROGRAMME_UNDER_WAY_MODES = frozenset({"2", "3", "4", "5"})


def _ancillary_node(category, key: str):
    group = getattr(category, "ancillary_group", None)
    return group.get(key) if isinstance(group, Mapping) else None


def catalog_declares_ancillary(appliance, key: str) -> bool:
    """True when at least one `startProgram` programme declares ancillary `key`.

    The catalogue is the gate for a value the app reads off a programme's
    `ancillaryParameters` rather than off the shadow. Never raises: any odd shape
    reads as False."""
    try:
        command = startprogram_command(appliance)
        categories = getattr(command, "categories", None)
        if not isinstance(categories, Mapping):
            return False
        return any(
            isinstance(_ancillary_node(category, key), Mapping)
            for category in categories.values()
        )
    except Exception:  # noqa: BLE001 - a gate must never take the setup down
        return False


def programme_ancillary_raw(
    appliance, key: str, mach_mode, pending_code
) -> object | None:
    """The catalogue value of ancillary `key` for the programme the app would show.

    The app reads these off `command.ancillaryParameters` of the programme in front
    of the user (ProgramDetailHaier @4862438-4862442, the options view @4311864-4311878,
    the scheduled command @4897909-4897925), with `fixedValue`. Here that is:

    - while a programme is under way, the one it was started with: the active
      `startProgram` category, which the command loader points at the last start;
      None when that category is only the schema's default, never chosen, because its
      value would describe a programme nobody picked;
    - otherwise the programme selected in Home Assistant (`pending_code`), and without
      a selection the active category, under the same rule.

    The value is read as ``energy_label.ancillary_values`` reads the catalogue: a fixed
    node's `fixedValue` (its `suggestedValue` when blank), an enum or range node's
    `defaultValue`. None when the programme does not declare the key."""
    command = startprogram_command(appliance)
    if command is None:
        return None
    category = None
    if str(mach_mode) not in _PROGRAMME_UNDER_WAY_MODES and pending_code is not None:
        code = str(pending_code)
        categories = getattr(command, "categories", None)
        if code not in ("", SYNTHETIC_CATEGORY) and isinstance(categories, Mapping):
            category = categories.get(code)
    if category is None:
        if not getattr(command, "selected_explicitly", False):
            return None
        category = command
    node = _ancillary_node(category, key)
    if not isinstance(node, Mapping):
        return None
    return ancillary_values({key: node}).get(key)


def option_range(param) -> tuple[float, float, float] | None:
    """(min, max, step) of a range parameter, or None if it is not a range.

    Thin wrapper over ``hon_commands.param_range`` (duck-types on min/max/step); kept as a
    named helper so the gate reads as the design-of-record."""
    return param_range(param)


def _num_str(value) -> str:
    """Format a numeric value as a clean string: '12' not '12.0', '22.5' kept."""
    number = float(value)
    return str(int(number)) if number.is_integer() else str(number)


def normalize_code(value) -> str | None:
    """Normalize a raw device/schema value to its canonical option code.

    Collapses a numeric value to a clean integer/float string ("13.0"/"13"/13 -> "13",
    "360.0" -> "360"), accepting a decimal comma ("4,5" -> "4.5"); a non-numeric value
    (an enum key like "iot_smart") passes through as ``str(value)``; None stays None.
    Used so a device reading and a schema-derived code compare/serialize consistently
    (the range/enum setters reject "13.0" against an enum/range that expects "13")."""
    if value is None:
        return None
    try:
        return _num_str(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return str(value)


def option_value_set(param, drop: tuple[str, ...] = ()) -> list[str]:
    """Distinct ENUM values (clean string codes) of ``param`` minus ``drop``; [] for a range.

    Range is detected FIRST (via ``option_range``) and returns [] -- this never touches
    the range ``.values`` (which would enumerate min..max). For an enum (or a fixed param,
    whose base ``.values`` is the single fixed value) it returns the distinct, normalized
    values (so "12.0"/"12" collapse and a sentinel in ``drop`` matches the clean form)."""
    if param is None:
        return []
    if option_range(param) is not None:
        return []
    out: list[str] = []
    for value in param_values(param):
        code = normalize_code(value)
        if code is None or code in drop or code in out:
            continue
        out.append(code)
    return out


def option_choices(param, drop: tuple[str, ...] = ()) -> list[str]:
    """Selectable values (clean strings) of an option param, enum OR range, minus ``drop``.

    For an enum: its distinct values. For a range: the reachable values min..max step
    (so a range-typed categorical like the dryer's dryLevel[12,13,14] still yields a
    select's options). Range is checked FIRST and bounded by ``_MAX_RANGE_CHOICES`` so a
    malformed range can never loop unbounded."""
    if param is None:
        return []
    rng = option_range(param)
    if rng is not None:
        lo, hi, step = rng
        if step <= 0:
            return []
        out: list[str] = []
        # Index-based enumeration (lo + i*step), NOT a `+= step` accumulator: the
        # accumulator compounds float error on decimal steps and can DROP the final grid
        # point -- the exact defect range.py.values was rewritten to avoid. Each point is
        # rounded to the lo/step precision so a decimal step renders "20.7", not
        # "20.700000000000003". The +1e-9 only absorbs the i*step rounding drift; a step
        # that overshoots the max (e.g. 0..10 step 20) still emits a single value, never
        # one beyond hi. Bounded by _MAX_RANGE_CHOICES so a malformed range cannot loop.
        # Reuse HonParameterRange._decimals (single source of truth for grid precision)
        # so this matches range.py.values' rounding and the tokens keep round-tripping.
        ndigits = max(HonParameterRange._decimals(lo), HonParameterRange._decimals(step))
        for index in range(_MAX_RANGE_CHOICES):
            current = round(lo + index * step, ndigits)
            if current > hi + 1e-9:
                break
            token = _num_str(current)
            if token not in drop and token not in out:
                out.append(token)
        return out
    return option_value_set(param, drop)


def is_settable_option(param, drop: tuple[str, ...] = ()) -> bool:
    """True if ``param`` is genuinely settable on this model (>= 2 reachable / not fixed).

    ``option_range`` is checked FIRST (never ``.values`` on a range). For a range with no
    sentinels to drop this is the cheap ``max > min``; with sentinels it counts the
    reachable NON-sentinel members (so a sentinel-dominated dryLevel range gates OFF).
    An enum needs >= 2 distinct non-sentinel values. A fixed param (or a 1-value enum, or
    a sentinel-only range/enum, or None) -> False -> the entity is never created."""
    if param is None:
        return False
    rng = option_range(param)
    if rng is not None:
        lo, hi, step = rng
        if step <= 0:
            return False
        if not drop:
            # >= 2 reachable values: lo AND lo+step must both fall within [lo, hi]. A range
            # whose step overshoots the max (e.g. 0..10 step 20) has ONE real value -> not a
            # control (max > min alone would wrongly accept it).
            return lo + step <= hi + 1e-9
        return len(option_choices(param, drop)) >= 2
    return len(option_value_set(param, drop)) >= 2


# Programme options the app makes mutually exclusive (issue #112): its `MainOptions`
# press handler, apk2 decomp.txt:4829001-4829094. Turning one ON puts to "0" every other
# member the programme has with a value other than "0"; turning one OFF touches nothing.
# The option manager has the same rule over four of these keys (@2638035-2638071); the
# handler's five are the superset, and it never rewrites a sibling already at "0".
#
# Anti-crease and Best Ironing (issue #142): the option manager's `update` turns
# `anticrease` to "0" when Best Ironing goes on (`checkAndApplyBestIroningRules`,
# @2638397) and `bestIroning` to "0" when anti-crease goes on
# (`checkAndApplyAnticreaseRules`, @2638510), on any appliance type.
EXCLUSIVE_OPTION_GROUPS: tuple[frozenset[str], ...] = (
    frozenset(
        {"fastMode", "intensiveMode", "energySavingStatus", "strongStatus", "speedUpStatus"}
    ),
    frozenset({"anticrease", "bestIroning"}),
)

# Best Ironing and the dry level (issue #142). The same `checkAndApplyBestIroningRules`
# puts `dryLevel` to "1" (iron dry) when Best Ironing goes on and back to the programme's
# `originalValue` when it goes off. The other way round is the catalogue's: on the CHG
# dryers `programRules` turns Best Ironing ("opt3") to "0" for a dry level of 2, 3 or 4.
# Anti-crease turning Best Ironing off leaves the level alone, as in the app, whose
# exclusion writes the value without going through these rules.
_BEST_IRONING_PARAM = "bestIroning"
_DRY_LEVEL_PARAM = "dryLevel"
_BEST_IRONING_DRY_LEVEL = "1"
# A dryer dries to a level or for a time, never both (issue #142). The app's drying page
# writes one of the two and `checkAndApplyDryingRules` (apk2 decomp.txt:2638175) puts the
# other to "0": a time leaves with `dryLevel '0'`, below the schema's range, and a level
# picked after a time with `dryTime '0'`. Best Ironing, which needs a level, ends a time.
_DRY_TIME_PARAM = "dryTime"
_DRY_TIME_MM_PARAM = "dryTimeMM"
# The dry level of a dryer drying for a time: "0" on a CHG one, "11" on a Haier HQD one
# (its timed programmes pin it; the Haier page writes it with a time, @4867269).
_TIMED_DRY_LEVELS = ("0", "11")

# Where the app hides Keep Fresh on a washer (issue #112), so a Start must not send the
# user's buffered choice there: on the HQD platform in the check-up and drum-clean
# programmes (`isCheckUpDrumCleaningCycle`, apk2 decomp.txt:1390244-1390254 and constants
# @1005478-1005505), and wherever `freshAirStatus` is shown (@1390231-1390243, @1390491).
_KEEP_FRESH_PARAM = "permanentPressStatus"
_KEEP_FRESH_HIDDEN_HQD_PROGRAMS = frozenset(
    {"iot_checkup", "autoclean", "hqd_autoclean", "hqd_checkup"}
)


def keep_fresh_hidden(appliance, command, params: dict) -> bool:
    """True where the app hides Keep Fresh for the programme `command` carries."""
    fresh_air = params.get("freshAirStatus") if isinstance(params, dict) else None
    if fresh_air is not None:
        # Shown unless it is a fixed "0" (`setVisibility`, apk2 decomp.txt:1394296).
        if getattr(fresh_air, "typology", None) != "fixed":
            return True
        if normalize_code(getattr(fresh_air, "value", None)) not in (None, "0"):
            return True
    model = getattr(appliance, "model_attributes", None)
    platform = model.get("platform") if isinstance(model, dict) else None
    if str(platform or "").upper() != "HQD":
        return False
    name = str(getattr(command, "category", "") or "").rsplit(".", 1)[-1].lower()
    return name in _KEEP_FRESH_HIDDEN_HQD_PROGRAMS


def drop_hidden_keep_fresh(appliance, command, params: dict, options: dict) -> dict:
    """`options` without Keep Fresh where the app hides it, the parameter back at default.

    The app sends the programme's own value when the option is hidden, so the buffered
    choice is dropped and a value an earlier Start or the history recovery left on the
    parameter goes back to the schema's (`reset`)."""
    if not keep_fresh_hidden(appliance, command, params):
        return options
    param = params.get(_KEEP_FRESH_PARAM)
    reset = getattr(param, "reset", None)
    if callable(reset):
        reset()
    if _KEEP_FRESH_PARAM in options:
        _LOGGER.debug(
            "Keep Fresh is hidden by the app in this programme; buffered value dropped"
        )
        return {k: v for k, v in options.items() if k != _KEEP_FRESH_PARAM}
    return options


def apply_pending_options(
    params: dict, options: dict, lowered: dict[str, float] | None = None
) -> list[str]:
    """Apply buffered option values to a command's parameters (the apply-on-start step).

    For each ``(name, value)`` in ``options``: if ``name`` is a parameter of ``params``,
    set ``params[name].value = value`` (the engine setter validates it); skip-with-debug
    if the param is absent for the SELECTED program (a different program may not expose it).
    MUST be called on the POST-SWAP command (see button.py): selecting the program swaps
    the active startProgram command, and the options have to land on the new one.

    A drying value of "0" goes below its range (issue #142, see below): the range's
    minimum is lowered for it, and ``lowered``, when given, receives ``{name: the
    minimum replaced}`` so the caller can give it back after the send.

    Returns the list of names actually applied."""
    applied: list[str] = []
    if not isinstance(params, dict):
        return applied
    for name, value in options.items():
        param = params.get(name)
        if param is None:
            _LOGGER.debug(
                "apply_pending_options: option '%s' absent in the selected program "
                "command; skipped",
                name,
            )
            continue
        if name in (_DRY_LEVEL_PARAM, _DRY_TIME_PARAM) and normalize_code(value) == "0":
            # Drying for a time, or to a level after a time (issue #142): the app sends
            # `dryLevel '0'` or `dryTime '0'` although the schema's range starts at 1 or
            # at 4 (`resetParamsValue`, apk2 decomp.txt:2637654, writes without
            # validating). The range takes it from here on. The Start puts the bound
            # back once the send is over: its rollback snapshot if the send fails, and
            # `lowered` on success, as the select enumerates its choices from the bound
            # and the category lives on with the "0" in it.
            minimum = getattr(param, "min", None)
            if isinstance(minimum, (int, float)) and minimum > 0:
                param.min = 0
                if lowered is not None:
                    lowered[name] = minimum
        param.value = value
        applied.append(name)
        _LOGGER.debug("apply_pending_options: applied option '%s'=%s", name, value)
    return applied


# The legacy names whose presence in the model `option` makes a dishwasher H-type when the
# model carries no `optCompatibility` (second branch of `isHType`, decomp.txt:597621).
_H_TYPE_OPTION_NAMES = ("express", "tabStatus", "extraDry", "hygiene", "intensive")


def is_half_load_with_diverter(appliance) -> bool:
    """True where the hOn app turns the half load into a basket choice (issue #106).

    Mirrors `isHalfLoadWithDiverter` (decomp.txt:4493117-4493162): the model is H-type
    (`optCompatibility` among its attributes, or all of `_H_TYPE_OPTION_NAMES` in its
    `option`) AND `hasHalfLoadProOption` (decomp.txt:1762713), i.e. `option` contains
    "halfLoadPro". The app tests `option` with a substring `includes`, and so does this.
    There the half-load key opens the basket drawer and the drawer writes both keys
    (decomp.txt:4518160-4518202), so `halfLoad` is never chosen on its own."""
    attributes = getattr(appliance, "model_attributes", None)
    if not isinstance(attributes, dict):
        return False
    option = str(attributes.get("option") or "")
    if "halfLoadPro" not in option:
        return False
    if "optCompatibility" in attributes:
        return True
    return all(name in option for name in _H_TYPE_OPTION_NAMES)


def couple_half_load_to_basket(params) -> str | None:
    """Set ``halfLoad`` from ``diverterLevel`` the way the app's basket drawer does.

    A basket picked (any code but "0") -> "1", no basket -> "0" (decomp.txt:4518193-4518202;
    the app sends "1" for "6", both baskets, too). Only for a model where
    `is_half_load_with_diverter` holds: the caller checks that. Leaves ``params`` alone and
    returns None when either parameter is missing or when the programme pins ``halfLoad``
    (a fixed parameter keeps its prescription). Returns the value written otherwise."""
    if not isinstance(params, dict):
        return None
    half_load = params.get("halfLoad")
    basket = params.get("diverterLevel")
    if half_load is None or basket is None or not is_settable_option(half_load):
        return None
    code = normalize_code(getattr(basket, "value", None))
    value = "0" if code in (None, "", "0") else "1"
    half_load.value = value
    _LOGGER.debug("couple_half_load_to_basket: diverterLevel=%s -> halfLoad=%s", code, value)
    return value


class HonProgramOptionEntity(HonBaseEntity):
    """Shared mixin for the writable program-option entities (switch/select/number).

    Read = pending (the buffered, not-yet-started choice) else the live device value.
    Write = to the coordinator pending-options store ONLY (no send); the real send happens
    in button.py on "Start program". ``available`` is the base connection+present check with
    NO ``remoteCtrValid`` gate: an option is only buffered, and the "0" refusal belongs to
    the Start itself (remote_control.py); the control is never hidden. Subclasses pass the
    hOn ``param_name`` they buffer/read up to ``__init__``."""

    def __init__(self, coordinator, appliance_id: str, param_name: str, client=None) -> None:
        super().__init__(coordinator, appliance_id, client)
        self._param = param_name
        # Resolve the startProgram option parameter ONCE. ``available_settings`` merges the
        # parameter across ALL program categories and measures each range by its ``.values``
        # (which enumerates min..max) -- expensive on a 100-program washer. Caching the
        # resolved param here keeps the per-read available/value/range access off that hot
        # path (the live min/max/step are still read fresh off this cached object).
        self._option_param = startprogram_option_param(self._appliance, param_name)

    def _options_store(self) -> dict:
        """The top-level pending-options store {appliance_id: {param: value}}."""
        return self._coordinator_store(PROGRAM_PENDING_OPTIONS)

    def _pending(self) -> dict:
        """The buffered option map for THIS appliance ({param: value}), or {}."""
        per = self._options_store().get(self._appliance_id)
        return per if isinstance(per, dict) else {}

    def _buffer(self, value: str) -> None:
        """Store the chosen value WITHOUT sending; the start button applies it later."""
        store = self._options_store()
        per = store.get(self._appliance_id)
        if not isinstance(per, dict):
            per = {}
            store[self._appliance_id] = per
        # What the switch showed before this write: only turning Best Ironing OFF from ON
        # gives the dry level back to the programme (issue #142).
        was_on = self._param == _BEST_IRONING_PARAM and normalize_code(
            self._current_raw()
        ) not in (None, "0")
        before = dict(per)
        per[self._param] = value
        mark_pending_choice(self.coordinator, self._appliance_id, PROGRAM_PENDING_OPTIONS)
        cleared = self._clear_exclusive_siblings(per, value)
        coupled = self._couple_dry_level(per, before, value, was_on)
        _LOGGER.debug(
            "ProgramOption debug: buffered '%s'=%s id=%s param=%s cleared=%s coupled=%s",
            redact_id(getattr(self, "_attr_unique_id", None), self._appliance_id)
            or self.__class__.__name__,
            value,
            redact_id(self._appliance_id),
            self._param,
            cleared,
            coupled,
        )
        if cleared or coupled:
            # The other entities show their new value too; this entity rides along.
            self.coordinator.async_update_listeners()
        else:
            self.async_write_ha_state()

    def _option_command(self):
        """The SELECTED program's category command, else the active startProgram one."""
        category = self._selected_category()
        return category if category is not None else startprogram_command(self._appliance)

    def _clear_exclusive_siblings(self, per: dict, value) -> list[str]:
        """Buffer "0" for the siblings of an exclusive group this ON turns off."""
        if normalize_code(value) != "1":
            return []
        command = self._option_command()
        params = getattr(command, "parameters", None) if command is not None else None
        if not isinstance(params, dict):
            return []
        cleared: list[str] = []
        for group in EXCLUSIVE_OPTION_GROUPS:
            if self._param not in group:
                continue
            for name in sorted(group - {self._param}):
                param = params.get(name)
                if param is None:
                    continue
                raw = per.get(name, getattr(param, "value", None))
                if normalize_code(raw) in (None, "0"):
                    continue
                per[name] = "0"
                cleared.append(name)
        return cleared

    def _dry_time_inactive(self) -> bool:
        """True for a dryer's drying-time control while the dryer dries to a level.

        Issue #142: the app's drying page shows a level or a time, never both. Here the
        time reads as unknown unless the dry level the programme leaves with is the timed
        one (`_TIMED_DRY_LEVELS`): the buffered level, else what the SELECTED programme
        prescribes (as `_couple_dry_level` reads it: a timed Start leaves "0" in the
        category's live value, and the programme picked again is rebuilt only at Start),
        else the live value, the running cycle's own when no programme is picked."""
        if (
            self._param not in (_DRY_TIME_PARAM, _DRY_TIME_MM_PARAM)
            or self._appliance_data.get("type") != APPLIANCE_TD
        ):
            return False
        command = self._option_command()
        params = getattr(command, "parameters", None) if command is not None else None
        level = params.get(_DRY_LEVEL_PARAM) if isinstance(params, dict) else None
        if level is None:
            return False
        held = self._pending().get(_DRY_LEVEL_PARAM)
        if held is None and self._selected_category() is not None:
            held = self._prescribed_for(command, params, _DRY_LEVEL_PARAM)
        if held is None:
            held = getattr(level, "value", None)
        return normalize_code(held) not in _TIMED_DRY_LEVELS

    def _couple_dry_level(self, per: dict, before: dict, value, was_on: bool) -> list[str]:
        """Buffer what the dry level, the drying time and Best Ironing bring each other.

        Best Ironing ON buffers dry level "1" where the programme offers it, and on a dryer
        drying for a time ends the time; OFF, after being ON, buffers the programme's own
        level. A dry level for which the programme's `programRules` prescribe a Best
        Ironing value buffers that value. On a dryer, a drying time buffers dry level "0",
        and a level picked while drying for a time buffers drying time "0". On a
        washer-dryer, dry level "0" (wash-only) buffers drying time "0" and another level
        takes it back. `before` is the buffer as it stood before this write. Where the
        other parameter is absent or pinned, nothing else is buffered."""
        if self._param not in (_BEST_IRONING_PARAM, _DRY_LEVEL_PARAM, _DRY_TIME_PARAM):
            return []
        command = self._option_command()
        params = getattr(command, "parameters", None) if command is not None else None
        if not isinstance(params, dict):
            return []
        code = normalize_code(value)
        dryer = self._appliance_data.get("type") == APPLIANCE_TD

        def held(name):
            # The buffer, else what the programme prescribes (as `_prescribed_raw`), else
            # the parameter's live value. NOT the live value first: a timed Start leaves
            # `dryLevel` "0" in the category and keeps it on success, while the programme,
            # picked again, is rebuilt from its schema only at Start -- the coupling would
            # then skip the "0" the time needs, and the Start send the schema's level.
            if name in before:
                return normalize_code(before[name])
            raw = self._prescribed_for(command, params, name)
            if raw is None:
                raw = getattr(params.get(name), "value", None)
            return normalize_code(raw)

        timed = (
            dryer
            and _DRY_TIME_PARAM in params
            and held(_DRY_LEVEL_PARAM) == "0"
            and held(_DRY_TIME_PARAM) not in (None, "0")
        )
        changed: list[str] = []
        if self._param == _DRY_TIME_PARAM:
            time = params.get(_DRY_TIME_PARAM)
            if (
                dryer
                and code not in (None, "0")
                and time is not None
                and is_settable_option(time)
                and _DRY_LEVEL_PARAM in params
                and held(_DRY_LEVEL_PARAM) != "0"
            ):
                per[_DRY_LEVEL_PARAM] = "0"
                changed.append(_DRY_LEVEL_PARAM)
            return changed
        if self._param == _BEST_IRONING_PARAM:
            level = params.get(_DRY_LEVEL_PARAM)
            if level is None or not is_settable_option(level):
                return []
            if code == "1":
                if _BEST_IRONING_DRY_LEVEL not in option_choices(level):
                    return []
                target = _BEST_IRONING_DRY_LEVEL
            elif was_on:
                # The app's `originalValue`: what the programme prescribes.
                target = normalize_code(self._prescribed_for(command, params, _DRY_LEVEL_PARAM))
                if target is None:
                    return []
            else:
                return []
            per[_DRY_LEVEL_PARAM] = target
            changed.append(_DRY_LEVEL_PARAM)
            if code == "1" and timed:
                per[_DRY_TIME_PARAM] = "0"
                changed.append(_DRY_TIME_PARAM)
            return changed
        # The dry level.
        best = params.get(_BEST_IRONING_PARAM)
        rule = getattr(command, "rule_fixed_value", None)
        if best is not None and callable(rule) and code is not None:
            fixed = rule(_DRY_LEVEL_PARAM, code, _BEST_IRONING_PARAM)
            raw = per.get(_BEST_IRONING_PARAM, getattr(best, "value", None))
            if fixed is not None and normalize_code(raw) != normalize_code(fixed):
                per[_BEST_IRONING_PARAM] = fixed
                changed.append(_BEST_IRONING_PARAM)
        if timed and code not in (None, "0"):
            per[_DRY_TIME_PARAM] = "0"
            changed.append(_DRY_TIME_PARAM)
        if self._appliance_data.get("type") == APPLIANCE_WD and _DRY_TIME_PARAM in params:
            # Wash-only on a washer-dryer (issue #150): the app sends `dryTime '0'` beside
            # `dryLevel '0'` (apk2 decomp.txt:1363091-1363107). A washer-dryer has no
            # drying-time control, so a buffered "0" is this one's and goes with a level.
            if code == "0":
                per[_DRY_TIME_PARAM] = "0"
                changed.append(_DRY_TIME_PARAM)
            elif normalize_code(per.get(_DRY_TIME_PARAM)) == "0":
                del per[_DRY_TIME_PARAM]
                changed.append(_DRY_TIME_PARAM)
        return changed

    @staticmethod
    def _prescribed_for(command, params: dict, name: str):
        """What `command` prescribes for its parameter `name`, or None.

        A favourite's saved value, else the schema's `schema_value`, as `_prescribed_raw`
        reads this entity's own option (and for the same reasons: the live `value` is
        the user's past choice, kept there by the Start). None where the parameter is
        absent or the schema prescribes nothing."""
        param = params.get(name)
        if param is None:
            return None
        if getattr(command, "is_favourite", False):
            return getattr(param, "value", None)
        return getattr(param, "schema_value", None)

    def _selected_category(self):
        """The SELECTED program's category command, or None."""
        code = self._selected_program_code()
        if code is None:
            return None
        command = startprogram_command(self._appliance)
        categories = getattr(command, "categories", None) if command is not None else None
        if not isinstance(categories, dict):
            return None
        return categories.get(code)

    def _prescribed_raw(self):
        """What the SELECTED program prescribes for this option, or None.

        The hOn app shows exactly this: with a program freshly picked from the catalogue
        its `setValue` falls through to `dictionaryParameter.fixedValue || defaultValue`
        of the selected category (apk2 decomp.txt:1393685-1393703), which is
        ``HonParameter.schema_value``. Reading the category's ``value`` instead would
        report the user's own past choice as the program's prescription -- three writers
        leave one in there and nothing resets it (see `schema_value`'s own docstring).

        Three cases answer None, each falling the caller back to the device reading:

        - the program is a FAVOURITE. It IS a saved user configuration, so its VALUE is
          the prescription and its schema node belongs to the base program. The app
          agrees: opening a favourite fills `setValue`'s highest-precedence slot
          (@3617979) instead of reading the schema.
        - a RULE can write this parameter. The cascade fires when the options are applied
          at Start, so the wire would carry something else and the display would be a
          promise the payload does not keep. Measured: rule `spinSpeed <- temp==20 -> 400`
          with a schema default of 1400. No washing-group catalogue on disk carries a
          `programRules`, so this is a guard, not a live path (analysis section 9.8).
        - the schema prescribes nothing, or the category does not declare the option.
        """
        category = self._selected_category()
        if category is None:
            return None
        param = self._category_option_param()
        if param is None:
            return None
        if getattr(category, "is_favourite", False):
            return getattr(param, "value", None)
        if self._param in (getattr(category, "rule_targets", None) or ()):
            return None
        return getattr(param, "schema_value", None)

    def _renderable(self, raw) -> bool:
        """True if THIS control can display ``raw``; the base control always can.

        A switch is a boolean by construction and never refuses. The select and the number
        override this: a prescription outside the option map or off the live grid would
        blank the entity, and an honest device reading beats a blank (analysis 8.5.2 --
        on the reporter's own dump 34 programs pin `temp` and 93 pin `dirtyLevel`, several
        to codes the merged control does not offer)."""
        return True

    def _current_raw(self):
        """Pending value if buffered, else what the selected program prescribes, else what
        the running cycle was started with, else the live device value.

        The running cycle's value (issue #138) answers for Keep Fresh and the stain alone,
        which the shadow does not report during a cycle (``cycle_option_raw``); a choice
        buffered or prescribed during the cycle is for the next start and comes first.
        Then ``_get_attr(param)`` (the direct attribute the device reports) and
        ``_get_attr("startProgram." + param)`` (startProgram is not shadow-synced into
        attributes, unlike ``settings``)."""
        pending = self._pending().get(self._param)
        if pending is not None:
            return self._record_source("pending", pending)
        prescribed = self._prescribed_raw()
        if prescribed is not None and self._renderable(prescribed):
            return self._record_source("prescribed", prescribed)
        cycle = cycle_option_raw(self._appliance_data, self._param)
        if cycle is not None and self._renderable(cycle):
            return self._record_source("cycle", cycle)
        raw = self._get_attr(self._param)
        if raw is not None:
            return self._record_source("shadow", raw)
        raw = self._get_attr(f"{STARTPROGRAM_COMMAND}.{self._param}")
        return self._record_source("command" if raw is not None else "none", raw)

    def _record_source(self, source: str, raw):
        """Note which link of `_current_raw` answered, for the dump (issue #138); returns
        ``raw`` untouched. A dict write that never raises into a read."""
        try:
            self._coordinator_store(PROGRAM_OPTION_SOURCES).setdefault(
                self._appliance_id, {}
            )[self._param] = source
        except Exception:  # noqa: BLE001 - diagnostics must not break a state read
            pass
        return raw

    def _active_option_param(self):
        """Resolve this param off the ACTIVE startProgram command's parameters only.

        The ACTIVE command is the LAST STARTED program, not the selected one: the category
        swap happens in button.py at Start, and `HonCommandLoader._set_last_category`
        re-points it from the command history on every load. Selecting a program in the
        select writes the pending store and nothing else, so this reflects the user's
        choice only after they have actually started it. `_selected_option_param` is the
        program-accurate resolver; this stays as its second-best fallback (it IS the right
        answer while a cycle runs, when no program is pending).

        Never calls ``available_settings`` (no range enumeration). Returns None if the
        command/param is absent."""
        command = startprogram_command(self._appliance)
        params = getattr(command, "parameters", None) if command is not None else None
        if isinstance(params, dict):
            return params.get(self._param)
        return None

    def _selected_program_code(self) -> str | None:
        """The BUFFERED program code -- the one the user has actually picked -- or None.

        ``select.async_select_option`` writes ONLY ``PROGRAM_PENDING_STORE`` (no send, no
        category swap), so this store is the only place the current choice exists before
        Start. ``SYNTHETIC_CATEGORY`` is refused: it is the ``{"_": self}`` placeholder a
        category-less command reports and never a program code."""
        code = self._coordinator_store(PROGRAM_PENDING_STORE).get(self._appliance_id)
        if code is None or str(code) in ("", SYNTHETIC_CATEGORY):
            return None
        return str(code)

    def _category_option_param(self):
        """Resolve this param off the SELECTED program's startProgram CATEGORY, or None.

        ``HonCommand.categories`` holds one command object per program, each with its OWN
        ``parameters`` -- the schema the hOn app itself rebuilds its option set from
        (``normalize`` @decomp.txt:1773682, see apk/analysis/issue98-99-program-options-
        and-wd-dry.md). A program that does not expose this option simply has no such key,
        and one that pins it carries a ``HonParameterFixed``. Cheap: one dict lookup per
        read, no ``available_settings``, no range enumeration.

        Returns None when nothing is pending, when the program parameter is not
        category-backed (a ``prCode``-typed enum keys the store by code, not by category
        name, so the lookup misses), or when the category omits the param."""
        category = self._selected_category()
        params = getattr(category, "parameters", None) if category is not None else None
        if isinstance(params, dict):
            return params.get(self._param)
        return None

    def _selected_option_param(self, drop: tuple[str, ...] = ()):
        """This param as the SELECTED program declares it, else the widest fallback.

        A program IS pending -> its own category, and on failure the merged superset. The
        active command is deliberately NOT consulted in this branch: it describes the last
        program STARTED (see ``_active_option_param``), so preferring it over the merged
        param would answer a question about the selected program with a different
        program's narrower value set -- the very substitution this resolver exists to
        remove (PR #103 review, sourcery-ai + greptile).

        NOTHING is pending -> the active command, then the merged superset. Here the
        active command is the right answer rather than a stale one: with no selection to
        honour, the program whose category is loaded is what the machine last ran or is
        running, which is the PR #38 behaviour this preserves.

        A candidate is taken only when it is genuinely SETTABLE there
        (``is_settable_option``); otherwise the walk falls through to the merged param.
        That clause is load-bearing and deliberate: a program that pins or omits the
        option leaves the control on the merged param, keeping the value set it has today
        instead of degenerating into an empty select or a zero-width number. It does mean
        the control stays writable with values that program will not take -- HIDING it is
        issue #98's own request and belongs to the ``available`` gate, a separate and
        user-visible decision (an unavailable entity breaks the automations that write it)
        and not something to smuggle in through a resolver. Until then the two outcomes
        are the documented ones: an absent option is skipped by
        ``apply_pending_options`` at Start, and a pinned one is refused by the engine
        setter with ``command_error``. The select narrows a pinned option to its value on
        top of this (``HonProgramOptionSelect._pinned_choice``, #112), as the app shows it
        locked; the switch and the number still read this resolver as is.

        ``drop`` is the description's sentinel tuple, passed through so a sentinel-only
        candidate is not mistaken for a usable one."""
        if self._selected_program_code() is not None:
            candidate = self._category_option_param()
        else:
            candidate = self._active_option_param()
        if candidate is not None and is_settable_option(candidate, drop):
            return candidate
        return self._option_param

    @property
    def available(self) -> bool:
        # Base connection+present check, NO remoteCtrValid gate (see class docstring).
        return super().available

    @classmethod
    def supports(cls, appliance, param_name: str, drop: tuple[str, ...] = ()) -> bool:
        """Capability gate: the device declares ``param_name`` in startProgram AND it is
        genuinely settable (>= 2 reachable values / not fixed)."""
        param = startprogram_option_param(appliance, param_name)
        if param is None:
            return False
        return is_settable_option(param, drop)
