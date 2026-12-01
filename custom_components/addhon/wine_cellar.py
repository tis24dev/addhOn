# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Wine cellar (WC) temperatures and programs, as the hOn app handles them.

The app shows and sets a wine cellar zone in WHOLE degrees: `convertReadWCTemp`
(apk2 decomp.txt:2086362) rounds the shadow value with `Math.round` for display, and
its temperature control steps by 1 within the programme's own bounds
(decomp.txt:2979476-2979560). The cellar's `settings` command declares 5..20 in
tenths, 151 values the app never offers; the HWS77GDAU1 of discussion #62 reports its
setpoints converted back from Fahrenheit (8 reads 7.8, 16 reads 16.1).

A zone is SET by starting a programme for it, as the app does (see below).
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import math

from homeassistant.exceptions import HomeAssistantError

from .client.engine.exceptions import ApiError
from .const import DOMAIN
from .hon_commands import get_command
from .ref_programs import STARTPROGRAM, program_categories

_LOGGER = logging.getLogger(__name__)


def whole_degrees(value) -> int | None:
    """`value` rounded to a whole degree as JavaScript's `Math.round` does, or None.

    `Math.round` rounds a half UP (7.5 -> 8, -7.5 -> -7), not to even as Python's
    `round` does (`round(8.5)` is 8), so the rounding is spelled out. None for a value
    that is missing or not a finite number.
    """
    if value is None:
        return None
    try:
        number = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return math.floor(number + 0.5)


# --- Programmes per zone ------------------------------------------------------------
#
# A wine cellar zone is set the way the app sets it: never through `settings`, which
# the app has no sender for, but by starting a PROGRAMME for that zone. Its
# `useSetPrograms` hook (apk2 decomp.txt:2977911-2979690) builds the body with
# `getZoneCommandPayload` (@2086868-2086988): `startProgram`, `programName` the
# programme's catalogue key, its ancillaries, and its parameters with the zone's pair
# `{prCode, tempSel}` or `{prCodeZ2, tempSelZ2}` and the other zone's keys left out.
# A `settings` write of a temperature outside the running programme is answered True
# by the cloud and refused by the cellar, which keeps its value while the shadow
# reports the refused one (hon-revived PR #90, live on an HWS77GDAU1, 2026-11-25).


@dataclass(frozen=True)
class WineZone:
    """One cellar zone: its setpoint and the programme code it runs."""

    number: int
    temp_param: str
    code_param: str


# The app knows two zones (WCSection UPPER_ZONE / LOWER_ZONE). A third follows the
# same naming and is used only where a catalogue declares its two keys.
WINE_ZONES: tuple[WineZone, ...] = (
    WineZone(1, "tempSel", "prCode"),
    WineZone(2, "tempSelZ2", "prCodeZ2"),
    WineZone(3, "tempSelZ3", "prCodeZ3"),
)
_ZONE_KEYS = frozenset(
    key for zone in WINE_ZONES for key in (zone.temp_param, zone.code_param)
)


def zone_for_param(param: str) -> WineZone | None:
    """The zone whose setpoint is `param`, or None."""
    return next((zone for zone in WINE_ZONES if zone.temp_param == param), None)


@dataclass(frozen=True)
class WineProgram:
    """One `startProgram` programme as the app's `getWcPrograms` reads it (@2086558).

    `code` is the engine's category key (`red`, `iot_whisky`), `name` the catalogue
    key the body carries as `programName` (`PROGRAMS.WC.RED`). The bounds and the
    default are the zone's temperature node, `fixedValue` for all three on a preset.
    `special` is the app's `ProgramType.SPECIAL`: a key holding `IOT`.
    """

    code: str
    name: str
    pr_code: str
    minimum: int
    maximum: int
    default: int
    special: bool

    def accepts(self, temperature: int) -> bool:
        return self.minimum <= temperature <= self.maximum


def _parse_int(value) -> int | None:
    """JavaScript's `parseInt` on a catalogue number: the integer part, or None."""
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return int(number) if math.isfinite(number) else None


def _code_text(value) -> str | None:
    """A programme code as text, "3" whether it reads "3", 3 or 3.0; None if absent."""
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    try:
        number = float(text)
    except ValueError:
        return text
    return str(int(number)) if number.is_integer() else text


def _zone_program(code: str, category, zone: WineZone) -> WineProgram | None:
    params = getattr(category, "parameters", None)
    params = params if isinstance(params, dict) else {}
    code_node = params.get(zone.code_param)
    temp_node = params.get(zone.temp_param)
    if code_node is None or temp_node is None:
        return None
    if str(getattr(code_node, "typology", "")) != "fixed":
        return None
    pr_code = _code_text(code_node.schema_node.get("fixedValue"))
    node = temp_node.schema_node
    typology = str(getattr(temp_node, "typology", ""))
    if typology == "fixed":
        fixed = _parse_int(node.get("fixedValue"))
        bounds = (fixed, fixed, fixed)
    elif typology == "range":
        bounds = (
            _parse_int(node.get("minimumValue")),
            _parse_int(node.get("maximumValue")),
            _parse_int(node.get("defaultValue")),
        )
    else:
        return None
    if pr_code is None or None in bounds:
        return None
    minimum, maximum, default = bounds
    name = str(getattr(category, "category", "") or code)
    return WineProgram(
        code=code,
        name=name,
        pr_code=pr_code,
        minimum=minimum,
        maximum=maximum,
        default=default,
        special="IOT" in name.upper(),
    )


def zone_programs(appliance, zone: WineZone) -> list[WineProgram]:
    """The programmes that can set `zone`, in catalogue order, or [].

    A programme counts when its category declares the zone's pair: a FIXED programme
    code and a fixed or range temperature. A user's favourite is left out, as on the
    fridge (`ref_programs.program_categories`): it is filed under the name the user
    typed. Empty on a cellar whose catalogue has no `startProgram`, which then keeps
    its `settings` setpoint.
    """
    return [
        program
        for code, category in program_categories(appliance).items()
        if (program := _zone_program(code, category, zone)) is not None
    ]


def current_program(programs: list[WineProgram], shadow_code) -> WineProgram | None:
    """The programme the zone runs, from the shadow's programme code, or None.

    The shadow gives the code alone, and the catalogue gives one code to several
    programmes: the demo cellar's RED, WHISKY and FORTIFIED are all 1. The app then
    falls back to `prCodeToCommandWC` (@2086267), which names the STANDARD one
    (3 SPARKLING, 2 WHITE, 1 RED); so does this, and only a code no standard
    programme carries is answered with a preset.
    """
    code = _code_text(shadow_code)
    if code is None:
        return None
    matching = [program for program in programs if program.pr_code == code]
    return next(
        (program for program in matching if not program.special),
        matching[0] if matching else None,
    )


# Volatile store on the coordinator, `{appliance_id: {zone number: entry}}`: the last
# programme Home Assistant sent to each zone, kept in memory only (a restart starts
# again from the shadow alone).
WINE_LAST_PROGRAM_STORE = "wine_last_programs"


def remember_zone_program(
    store: dict, appliance_id: str, zone: WineZone, program: WineProgram
) -> None:
    """Record `program` as the last one Home Assistant sent to `zone`.

    `seen` turns True once the shadow reports the programme's code; see `zone_state`.
    """
    per_appliance = store.get(appliance_id)
    if not isinstance(per_appliance, dict):
        per_appliance = store[appliance_id] = {}
    per_appliance[zone.number] = {"code": program.code, "seen": False}


def zone_state(
    programs: list[WineProgram],
    shadow_code,
    store: dict,
    appliance_id: str,
    zone: WineZone,
) -> WineProgram | None:
    """The programme a zone shows: the last one sent from HA, else `current_program`.

    The app keeps the last programme it sent per zone (`lastPrograms`, apk2
    decomp.txt:2085310) and shows it rather than the code's standard programme, so
    a preset it started reads as that preset. So does this, for as long as the
    shadow's code stays the one of that programme. Once the shadow has shown that
    code and then reports another one (the programme was changed from the panel or
    from the app), the record is dropped and the zone reads as `current_program`
    again. A record whose code the shadow has not shown yet is kept: the shadow may
    simply not have caught up with the send.
    """
    code = _code_text(shadow_code)
    per_appliance = store.get(appliance_id)
    entry = per_appliance.get(zone.number) if isinstance(per_appliance, dict) else None
    last = None
    if isinstance(entry, dict):
        last = next((p for p in programs if p.code == entry.get("code")), None)
    if last is not None and code is not None and last.pr_code == code:
        entry["seen"] = True
        return last
    if isinstance(entry, dict) and (last is None or entry.get("seen")):
        per_appliance.pop(zone.number, None)
    return current_program(programs, shadow_code)


def program_for_target(
    programs: list[WineProgram], current: WineProgram | None, temperature: int
) -> WineProgram | None:
    """The programme to send `temperature` with, or None when none accepts it.

    The app's rule (@2979351-2979432, `getSuitableProgram` @2087203): the running
    programme if its bounds hold the target, otherwise the first STANDARD programme
    that does. Where none does, the app sends it with the running programme anyway;
    here the caller refuses it before anything is sent.
    """
    if current is not None and current.accepts(temperature):
        return current
    return next(
        (p for p in programs if not p.special and p.accepts(temperature)), None
    )


def accepted_ranges(programs: list[WineProgram]) -> str:
    """The temperatures a zone accepts, as "5-8, 9-12, 13-20", for an error."""
    seen: list[str] = []
    for program in programs:
        if program.special:
            continue
        text = (
            str(program.minimum)
            if program.minimum == program.maximum
            else f"{program.minimum}-{program.maximum}"
        )
        if text not in seen:
            seen.append(text)
    return ", ".join(seen)


def zone_payload(category, zone: WineZone, program: WineProgram, temperature: int) -> dict:
    """The `parameters` of a zone's start, as `getZoneCommandPayload` builds them.

    The programme's own parameters as its schema gives them (`getMappedCommand`), the
    zone's code and temperature over them, and every OTHER zone's keys dropped: the
    app sets them to `undefined`, which its JSON body leaves out.
    """
    params: dict[str, str] = {}
    for name, parameter in getattr(category, "parameters", {}).items():
        if parameter.group != "parameters" or name in _ZONE_KEYS:
            continue
        declared = parameter.schema_value
        if declared is not None:
            params[name] = str(declared)
    params[zone.code_param] = program.pr_code
    params[zone.temp_param] = str(temperature)
    return params


async def async_send_zone_program(
    hass, client, appliance, zone: WineZone, program: WineProgram, temperature: int
) -> None:
    """Start `program` on `zone` at `temperature`, as the app's body does.

    Sent from the programme's own category, so `programName` and the ancillaries are
    that programme's. The engine mirrors the sent pair into the shadow once the cloud
    accepts it, and the programme becomes the active `startProgram` category, as a
    programme started from the app does after a history recovery.
    """
    if not appliance or not client:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="appliance_or_client_unavailable",
        )

    def _do():
        async def _inner():
            command = get_command(appliance, STARTPROGRAM)
            categories = getattr(command, "categories", None) if command else None
            category = (
                categories.get(program.code) if isinstance(categories, dict) else None
            )
            if category is None:
                raise RuntimeError(
                    f"startProgram has no programme '{program.code}' on the device"
                )
            payload = zone_payload(category, zone, program, temperature)
            _LOGGER.debug(
                "WineCellar debug: zone %d -> %s %s",
                zone.number,
                program.name,
                payload,
            )
            await category.send_parameters(payload)
            active = get_command(appliance, STARTPROGRAM)
            if active is not None:
                active.category = program.code

        client.run_command_sync(_inner())

    try:
        await hass.async_add_executor_job(_do)
    except ApiError as error:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_rejected",
        ) from error
