# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Haier hOn binary sensors (wash group): door, locks, maintenance alarms.

The entities are CAPABILITY-GATED: a description is created only if the device
actually exposes that attribute (present in coordinator.data[id]["attributes"]),
so no perpetually "unknown" entities show up on models that do not report it
(e.g. doorLockStatus is not guaranteed on the tumble dryer). All the keys used
here are direct 0/1 attributes, confirmed live on HW80 (washer) / HD100 (dryer).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
import logging

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .base_entity import HonAccountCoordinatorEntity, HonBaseEntity, coordinator_data_map
from .const import (
    APPLIANCE_AC,
    APPLIANCE_AP,
    APPLIANCE_AW,
    APPLIANCE_DW,
    APPLIANCE_FR,
    APPLIANCE_FRE,
    APPLIANCE_HO,
    APPLIANCE_HOB,
    APPLIANCE_HW,
    APPLIANCE_IH,
    APPLIANCE_LC,
    APPLIANCE_OV,
    APPLIANCE_REF,
    APPLIANCE_TD,
    APPLIANCE_WC,
    APPLIANCE_WD,
    APPLIANCE_WH,
    APPLIANCE_WM,
    CONF_ENABLE_EXPERIMENTAL,
    DOMAIN,
    WM_ATTR_CHILD_LOCK,
    WM_ATTR_DOOR,
    WM_ATTR_DOOR_OPEN,
    WM_ATTR_DRUM_CLEAN,
    WM_ATTR_DRY_CLEAN_NEEDED,
    WM_ATTR_FILTER_CLEAN,
    WM_ATTR_PROGRAM_PHASE,
    WM_ATTR_STATUS,
)
from .air_purifier import co_alarm, has_problem, is_engaged
from .air_to_water import flag
from .debug_utils import redact_id
from .hpwh import appliance_series, vacation_active
from .hpwh import code as _hpwh_code
from .ref_programs import REF_FLAG_TO_PARAM, flag_codes

# The fridge family, named because the mode-reading hiding rule below is its alone.
_COOLING_TYPES: tuple[str, ...] = (APPLIANCE_REF, APPLIANCE_FR, APPLIANCE_FRE)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class HonBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Description of a Haier hOn binary sensor.

    - `key` = unique_id suffix (new, no historic entity uses these suffixes).
    - `attr_key` = key read via HonBaseEntity._get_attr.
    - `on_value` = raw value that corresponds to the "on" state (default "1").
    - `value_fn` optional: derives the state from the raw value instead of
      comparing it to `on_value`. For signals whose "off" is a SET of raw values
      rather than a single one (an error code has several no-error spellings), so
      the rule stays one shared function instead of a literal per description.
      Never called with None: a missing reading stays unknown.
    """

    attr_key: str
    on_value: str = "1"
    value_fn: Callable[[object], bool | None] | None = None
    # When True the binary exists only while the experimental option is on: its
    # meaning is inferred from incomplete evidence.
    experimental: bool = False
    # When True the entity hides instead of reporting a state it cannot interpret
    # (value_fn returned None). For an alarm whose all-clear value is unknown,
    # reporting "off" would assert an absence that no evidence supports.
    unavailable_when_unmapped: bool = False
    # Laundry Centre unit (`"WM"` / `"TD"`) the entity belongs to (#124): it sits on that
    # unit's child device and its unique_id carries the unit. None everywhere else.
    unit: str | None = None


_DOOR_OPEN = HonBinarySensorEntityDescription(
    key="door_open",
    attr_key=WM_ATTR_DOOR_OPEN,           # doorStatus: 1 = open
    device_class=BinarySensorDeviceClass.DOOR,
)
_DOOR_LOCK = HonBinarySensorEntityDescription(
    key="door_lock",
    icon="mdi:lock",
    attr_key=WM_ATTR_DOOR,                # doorLockStatus: 1 = locked
)
_CHILD_LOCK = HonBinarySensorEntityDescription(
    key="child_lock",
    icon="mdi:lock-alert",
    attr_key=WM_ATTR_CHILD_LOCK,         # lockStatus: 1 = active
)
def _counter(value) -> float | None:
    """A maintenance-counter field as a number, or None if it is not one."""
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _maintenance_due(raw) -> bool | None:
    """True when a drum/filter cleaning is due.

    `drumCleaning` / `filterCleaning` come from the statistics endpoint as a counter,
    `{tot, count, remaining, percentage}` (HW80-B14959TU1-S: `{90, 43, 47, 48}`), not as a
    0/1 flag, so the default `== "1"` could never turn on. The hOn app writes "maintenance
    needed" at `remaining <= 0` (apk2 decomp.txt:3191560-3191720) and raises its health
    warning at `count >= tot` (@3172170-3172235) -- the same moment, so the second is the
    fallback for a counter without `remaining`. A value that is not a counter keeps the
    old flag reading; a counter with no usable number is unknown.
    """
    if not isinstance(raw, dict):
        return str(raw) == "1"
    remaining = _counter(raw.get("remaining"))
    if remaining is not None:
        return remaining <= 0
    count, total = _counter(raw.get("count")), _counter(raw.get("tot"))
    if count is not None and total is not None:
        return count >= total
    return None


_DRUM_CLEAN = HonBinarySensorEntityDescription(
    key="drum_clean_needed",
    attr_key=WM_ATTR_DRUM_CLEAN,
    device_class=BinarySensorDeviceClass.PROBLEM,
    value_fn=_maintenance_due,
)
_FILTER_CLEAN = HonBinarySensorEntityDescription(
    key="filter_clean_needed",
    attr_key=WM_ATTR_FILTER_CLEAN,
    device_class=BinarySensorDeviceClass.PROBLEM,
    value_fn=_maintenance_due,
)
_DRY_CLEAN = HonBinarySensorEntityDescription(
    key="dry_clean_needed",
    attr_key=WM_ATTR_DRY_CLEAN_NEEDED,
    device_class=BinarySensorDeviceClass.PROBLEM,
)

# Keep Fresh phase (#112). The switch is the setting for the next Start; the app shows
# the Keep Fresh phase from the shadow's `freshAirStatus`, but only during the
# end-of-cycle tumbling (see `keep_fresh_phase`). Only some models report it.
_KEEP_FRESH = HonBinarySensorEntityDescription(
    key="keep_fresh", attr_key="freshAirStatus", icon="mdi:tshirt-crew-outline",
    device_class=BinarySensorDeviceClass.RUNNING,
)
# `machMode` values the app's phase function answers without reading `prPhase`
# (`getAppliancePhaseFromParameters`, apk2 decomp.txt:1361041): 0 and 1 are READY in
# `machModeToWashingPhase` (@1003985-1004011), 3 PAUSE, 5 SCHEDULED, 6 ERROR.
_PHASE_BLIND_MODES = frozenset({"0", "1", "3", "5", "6"})
# The end-of-cycle tumbling: 20 is TUMBLING_START on the standard table and TUMBLING on
# HQD; 29, new in app 2.33.5, is TUMBLING_START on both (apk3 decomp.txt:986852, 987159).
_TUMBLING_PHASES = frozenset({"20", "29"})


def keep_fresh_phase(fresh_air, phase, mach_mode) -> bool:
    """True while the Keep Fresh phase runs, as the app's `ULTRA_FRESH` title.

    The app shows it when `Number(freshAirStatus) === 1` and the active phase is
    TUMBLING_START (dashboard header decomp.txt:2612411-2612546, `ActivityInfoWashing`
    @3983945-3983990). The flag alone is not enough: a reporter's HQD washer sets it at
    Start and still reports 1 once idle with the door open. On HQD the app's own test
    holds at 29 only, since there `prPhase` 20 maps to TUMBLING (@1003829-1003905); 20
    is read on both tables here all the same. A missing `prPhase` is READY in the app.
    """
    if _hpwh_code(fresh_air) != "1":
        return False
    if _hpwh_code(mach_mode) in _PHASE_BLIND_MODES:
        return False
    return _hpwh_code(phase) in _TUMBLING_PHASES

# Connectivity: UNIVERSAL (every device) and ALWAYS available (it must be able to
# signal 'disconnected'). Reads the `available` flag (from the engine, from
# lastConnEvent.category). on = connected.
_CONNECTIVITY = HonBinarySensorEntityDescription(
    key="connectivity",
    attr_key="available",
    device_class=BinarySensorDeviceClass.CONNECTIVITY,
)

# Universal capability-gated binaries: candidates on ANY appliance type, created
# only where the device reports the attribute (unlike _CONNECTIVITY, which is
# always created so it can signal 'disconnected'). remoteCtrValid = whether remote
# control is currently authorized; distinct from `available` (network reachability).
_REMOTE_CONTROL = HonBinarySensorEntityDescription(
    key="remote_control",
    icon="mdi:remote",
    attr_key="remoteCtrValid",            # "1" = remote control authorized
    device_class=BinarySensorDeviceClass.CONNECTIVITY,
)
_UNIVERSAL_GATED: tuple["HonBinarySensorEntityDescription", ...] = (_REMOTE_CONTROL,)


def _g_running(key: str, attr: str) -> "HonBinarySensorEntityDescription":
    """Gated read-only RUNNING binary for an `option engaged` (0/1) flag."""
    return HonBinarySensorEntityDescription(
        key=key, attr_key=attr, device_class=BinarySensorDeviceClass.RUNNING,
    )


# Per-type sets (candidates; the capability-gate drops those not present on the device).
# The option flags (night_wash/steam/energy_saving) are gvigroux-live-tested 0/1
# params, gated by the universal binary gate so they appear only where reported.
_WASH_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    _DOOR_OPEN, _DOOR_LOCK, _CHILD_LOCK, _DRUM_CLEAN, _FILTER_CLEAN, _DRY_CLEAN,
    _g_running("night_wash", "nightWashStatus"),
    _g_running("steam", "steamStatus"),
    HonBinarySensorEntityDescription(
        key="energy_saving", attr_key="energySavingStatus", icon="mdi:leaf",
    ),
    _KEEP_FRESH,
)
# Dryer water tank full. The app's dryer dashboard (`HDryDashboardView`, apk2
# decomp.txt @2744555) raises its WATER_TANK_FULL popup when the shadow's
# `message.parNewVal === '4'` (@2748665-2748700). Dryer-only: on washers `message`
# takes other values (4, 18) with another meaning, so it is never mapped there. Created
# only on a dryer whose shadow carries `message` (the per-attribute gate below).
_WATER_TANK_FULL = HonBinarySensorEntityDescription(
    key="water_tank_full",
    attr_key="message",
    on_value="4",
    device_class=BinarySensorDeviceClass.PROBLEM,
)
_DRY_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    _DOOR_OPEN, _DOOR_LOCK, _CHILD_LOCK, _WATER_TANK_FULL,
)


# --- Tier 2: binary sensors (capability-gated like all binary sensors) -------
# Inline keys = hOn parameter names (0/1 telemetry) of the types mapped but not
# validated live. The per-attribute gate (already active for all binary sensors)
# automatically drops those that a given model does not report.


def _door(key: str, attr: str, translation_key=None) -> HonBinarySensorEntityDescription:
    return HonBinarySensorEntityDescription(
        key=key, attr_key=attr, translation_key=translation_key,
        device_class=BinarySensorDeviceClass.DOOR,
    )


# Fridge / fridge-freezer / freezer (REF/FR/FRE).
_COOLING_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    _door("door_zone1", "doorStatusZ1"),
    _door("door2_zone1", "door2StatusZ1"),
    _door("door_zone2", "doorStatusZ2"),
    _door("door_zone3", "doorStatusZ3"),
    # Z4 was the one zone the table skipped, and a four-door fridge noticed
    # (discussion #94, HCW58F18EWMP): its shadow publishes `doorStatusZ4` and the
    # diagnostics printed it under `attributes_unmapped` while `doorStatusZ3` sat in
    # `attributes_expected_absent` two lines away -- the dump saying, correctly, that we
    # knew about the third door and not the fourth. The temperature side of that zone
    # has always been here (`temp_zone4`), so the omission was the door alone.
    _door("door_zone4", "doorStatusZ4"),
    HonBinarySensorEntityDescription(
        key="ice_maker",
        icon="mdi:snowflake",
        attr_key="icemakerOnOffStatus",
        device_class=BinarySensorDeviceClass.RUNNING,
    ),
    HonBinarySensorEntityDescription(
        key="ice_box_full",
        attr_key="icemakerIceboxFullStatus",
        device_class=BinarySensorDeviceClass.PROBLEM,
    ),
    HonBinarySensorEntityDescription(
        key="energy_saving",
        icon="mdi:leaf",
        attr_key="energySavingStatus",
    ),
    # Active-mode flags (0/1). Read-only mirrors of the boost/special modes, and the
    # ONLY running-mode signal a fridge shadow carries: the app derives its own per-zone
    # mode from these same four booleans rather than reading a mode field, because no
    # such field exists (issue #93). Live-confirmed present on the real fridge
    # (quickModeZ1/quickModeZ2/intelligenceMode/holidayMode).
    #
    # HIDDEN BY DEFAULT ONLY WHERE A SWITCH REPLACES THEM (issue #93, follow-up), and the
    # decision is made per DEVICE in `async_setup_entry`, never here. `switch.py` now
    # ships a writable switch on each of these four flags, reading the same attribute, so
    # a fresh install would otherwise get two entities per mode -- one that acts and one
    # that only watches. But the switch is gated on the WRITE schema (the program code in
    # the live startProgram enum AND the flag on stopProgram) while these are gated on the
    # shadow, so the two sets do not coincide: a fridge whose `stopProgram` declares only
    # `quickModeZ1` gets one switch, and hiding all four readings there would leave it
    # with a single control and no readings at all. A static flag on the row cannot tell
    # those cases apart, so it is not one.
    #
    # Hidden and not REMOVED, either way: every dashboard, automation and history graph
    # built on them since 5.x would go with them, and history cannot be given back. Home
    # Assistant reads the flag only when an entity is registered for the FIRST time, so an
    # existing user keeps all four enabled regardless.
    HonBinarySensorEntityDescription(
        key="quick_cool",
        icon="mdi:snowflake",
        attr_key="quickModeZ1",
        device_class=BinarySensorDeviceClass.RUNNING,
    ),
    HonBinarySensorEntityDescription(
        key="quick_freeze",
        icon="mdi:snowflake-variant",
        attr_key="quickModeZ2",
        device_class=BinarySensorDeviceClass.RUNNING,
    ),
    HonBinarySensorEntityDescription(
        key="auto_set",
        icon="mdi:auto-mode",
        attr_key="intelligenceMode",
    ),
    HonBinarySensorEntityDescription(
        key="holiday_mode",
        icon="mdi:palm-tree",
        attr_key="holidayMode",
    ),
)

# Oven (OV).
_OVEN_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    _door("door_open", "doorStatus"),
    _door("door_zone1", "doorStatusZ1", translation_key="door_cavity1"),
    _door("door_zone2", "doorStatusZ2", translation_key="door_cavity2"),
    HonBinarySensorEntityDescription(
        key="preheat",
        icon="mdi:thermometer-chevron-up",
        attr_key="preheatStatus",
        # preheatStatus is 0=idle / 1=preheating / 2=ready; on == "1" (heating in
        # progress), matching the app's `=='1'` test. HEAT fits the semantics.
        device_class=BinarySensorDeviceClass.HEAT,
    ),
    # Whether probe 1 is connected. The app's probe connection state reads
    # connectionStatusEmployedProbe1 from the shadow, "1" connected and "0" not
    # (useApplianceProbeConnectionState, APP @2394134-2394310; `=== '1'` @1428002).
    HonBinarySensorEntityDescription(
        key="probe_connected_1",
        icon="mdi:thermometer-probe",
        attr_key="connectionStatusEmployedProbe1",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
    ),
)

# Dishwasher (DW): door + program-option flags (live-confirmed on real DW, gated).
_DISHWASHER_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    _door("door_open", "doorStatus"),
    _g_running("extra_dry", "extraDry"),
    _g_running("half_load", "halfLoad"),
    _g_running("auto_open_door", "openDoor"),
    _g_running("eco_express", "ecoExpress"),
    # Whether dishes can still be added to the running cycle. A shadow key in the
    # app (@1550555), read as !!Number(lastShadow.parameters.addDishStatus)
    # (@2717914-2717946) and passed to the cycle card (@2729454), which then shows
    # DW.ADD_DISH rather than DW.CANT_ADD_DISH (@2608167-2608195). The values seen
    # in the app's shadow history are "0" and "1" (@1545095, @1546429), so the
    # platform's `on_value` "1" gives the same answer.
    HonBinarySensorEntityDescription(
        key="add_dish",
        icon="mdi:silverware-fork-knife",
        attr_key="addDishStatus",
    ),
)

# Wine cellar (WC).
_WINE_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    HonBinarySensorEntityDescription(
        key="light",
        attr_key="lightStatus",
        device_class=BinarySensorDeviceClass.LIGHT,
    ),
    HonBinarySensorEntityDescription(
        key="presence",
        attr_key="humanSensingResult",
        device_class=BinarySensorDeviceClass.OCCUPANCY,
    ),
)

# The zone index the per-zone hob families are generated over. Kept as the six the
# pan sensors have always used: the app's own IH parameter list runs to Z6, and the
# per-attribute gate is what reduces it to the four a HA2MTSJ68MC reports.
_HOB_ZONES = range(1, 7)

# Hob (IH/HOB): everything the shadow says about each cooking zone, plus the
# panel lock.
#
# `child_lock` REUSES the wash group's description object rather than declaring a
# hob-specific twin. It is the same `lockStatus` parameter with the same meaning,
# so it gets the same key, the same icon and the same translation -- and no
# device_class: BinarySensorDeviceClass.LOCK is inverted in Home Assistant (on
# means UNlocked), so a hob reporting lockStatus=1 would display as unlocked.
_HOB_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    *(
        HonBinarySensorEntityDescription(
            key=f"pan_zone{z}",
            icon="mdi:pot-steam",
            attr_key=f"panStatusZ{z}",
        )
        for z in _HOB_ZONES
    ),
    # Whether the zone is switched on at all. Distinct from `pan_zone*`, which
    # says only that the hob can see cookware on the ring.
    *(
        HonBinarySensorEntityDescription(
            key=f"zone_on_zone{z}",
            attr_key=f"onOffStatusZ{z}",
            device_class=BinarySensorDeviceClass.RUNNING,
        )
        for z in _HOB_ZONES
    ),
    # Residual heat: the "H" the panel shows after a zone is switched off. This is
    # the reading issue #84 asks for by name.
    *(
        HonBinarySensorEntityDescription(
            key=f"hot_zone{z}",
            attr_key=f"hotStatusZ{z}",
            device_class=BinarySensorDeviceClass.HEAT,
        )
        for z in _HOB_ZONES
    ),
    # Per-zone fault. `has_problem` and NOT the platform's `on_value`
    # comparison: the hob spells "no error" as 0 AND as the app's zero-padded
    # "00", and the client folds "01" to "1" on the way in, so a comparison
    # against a raw code would light a PROBLEM permanently on all four zones.
    *(
        HonBinarySensorEntityDescription(
            key=f"error_zone{z}",
            attr_key=f"errorZ{z}",
            device_class=BinarySensorDeviceClass.PROBLEM,
            value_fn=has_problem,
        )
        for z in _HOB_ZONES
    ),
    # Flex zones bridged into one cooking surface. Behind the experimental option:
    # the value is 0 on every zone of the only hob we have, and the app reads 1
    # and 2 as two different halves of a bridged pair, a distinction a boolean
    # cannot carry and nothing here can verify.
    *(
        HonBinarySensorEntityDescription(
            key=f"combi_mode_zone{z}",
            icon="mdi:link-variant",
            attr_key=f"combiModeZ{z}",
            value_fn=lambda raw: str(raw).strip() not in ("", "0", "0.0"),
            experimental=True,
        )
        for z in _HOB_ZONES
    ),
    _CHILD_LOCK,
)

def _hood_filter_cleaning(raw) -> bool | None:
    """True while the hood reports a filter-cleaning cycle in progress.

    Its own reader because this is the one hood flag the device spells as a
    TEXTUAL boolean: the reporting HADG6DS46BWIFI publishes the string "false",
    not 0/1, so the platform's default `raw == on_value` comparison would read
    every value -- "true" included -- as off. Both spellings are accepted, and an
    unrecognized one reads as unknown rather than being forced to a side: the
    decompiled app never touches this attribute, so there is no third spelling we
    can claim to know the meaning of.
    """
    text = str(raw).strip().lower()
    if text in ("1", "true", "on", "yes"):
        return True
    if text in ("0", "false", "off", "no"):
        return False
    return None


# Hood (HO). `filter_clean_needed` (filterCleaningAlarmStatus) and `filter_cleaning`
# (filterCleaningStatus) are DELIBERATELY two entities: the first is the alarm flag
# the settings command declares as a fixed "1", the second the cycle-in-progress
# flag, and on the reporting hood they have not moved together since 2023. Folding
# them would assert an equivalence nothing in the app or the dump supports.
_HOOD_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    HonBinarySensorEntityDescription(
        key="light",
        attr_key="lightStatus",
        device_class=BinarySensorDeviceClass.LIGHT,
    ),
    HonBinarySensorEntityDescription(
        key="filter_clean_needed",
        attr_key="filterCleaningAlarmStatus",
        device_class=BinarySensorDeviceClass.PROBLEM,
    ),
    HonBinarySensorEntityDescription(
        key="filter_cleaning",
        icon="mdi:air-filter",
        attr_key="filterCleaningStatus",
        value_fn=_hood_filter_cleaning,
        # An unreadable spelling hides the entity instead of claiming "not
        # cleaning": see _hood_filter_cleaning.
        unavailable_when_unmapped=True,
    ),
    # The appliance's own on/off flag: on this hood `onOffStatus` is the lit-or-dark
    # control panel, which the device treats as its power state -- while it is 0 the
    # hood ignores every speed and light command it receives. Read from there rather
    # than from windSpeed, which the fan entity already publishes and which answers
    # the narrower question "is it extracting right now".
    #
    # The power SWITCH added for the same field is a control, not a duplicate of
    # this reading: it is the entity that writes the flag, and it can be gated away
    # on a hood that declares no startProgram while this sensor still reports.
    HonBinarySensorEntityDescription(
        key="running",
        attr_key="onOffStatus",
        device_class=BinarySensorDeviceClass.RUNNING,
    ),
)

# Air conditioner (AC): status alarms/processes (0/1). Capability-gated like every
# binary sensor. Live-confirmed present on the real AC (filterChangeStatusLocal,
# ch2oCleaningStatus).
_AC_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    HonBinarySensorEntityDescription(
        key="filter_change",
        attr_key="filterChangeStatusLocal",
        device_class=BinarySensorDeviceClass.PROBLEM,
    ),
    HonBinarySensorEntityDescription(
        key="ch2o_cleaning",
        icon="mdi:molecule",
        attr_key="ch2oCleaningStatus",
        device_class=BinarySensorDeviceClass.RUNNING,
    ),
)

# Water heater (WH).
_WATER_HEATER_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    HonBinarySensorEntityDescription(
        key="light",
        translation_key="indicator_light",
        attr_key="lightStatus",
        device_class=BinarySensorDeviceClass.LIGHT,
    ),
    HonBinarySensorEntityDescription(
        key="child_lock",
        icon="mdi:lock-alert",
        attr_key="lockStatus",
    ),
)

# Heat-pump water heater (HW, #113). The two heating sources count as running on
# anything but "0", as the app's energy-source rows do (`getEnergySources`, apk2
# decomp.txt:2331127); boost and sterilization are on at exactly "1", as the app
# compares them (decomp.txt:2327096, 2328821).
def _hpwh_not_zero(raw) -> bool | None:
    value = _hpwh_code(raw)
    return None if value is None else value != "0"


def _hpwh_is_one(raw) -> bool | None:
    value = _hpwh_code(raw)
    return None if value is None else value == "1"


_HPWH_COMPRESSOR = HonBinarySensorEntityDescription(
    key="compressor_heating",
    icon="mdi:heat-pump",
    attr_key="compressorHeatingCurrentStatus",
    device_class=BinarySensorDeviceClass.RUNNING,
    value_fn=_hpwh_not_zero,
)
_HPWH_ELECTRIC = HonBinarySensorEntityDescription(
    key="electric_heating",
    icon="mdi:heating-coil",
    attr_key="electricHeatingCurrentStatus",
    device_class=BinarySensorDeviceClass.RUNNING,
    value_fn=_hpwh_not_zero,
)
# The sources that read off while a vacation is under way. In `getEnergySources` the
# compressor row is `!isVacModeActive && !applianceDisconnected && flag !== '0'`
# (decomp.txt:2331127-2331158, arguments @4492587); the electric row tests the
# disconnection only (2331161-2331182), so the resistance keeps its own flag, as in
# the app. The disconnection needs no rule of its own: a disconnected appliance makes
# the entity unavailable (`HonBaseEntity.available`).
_HPWH_VACATION_MASKED = (_HPWH_COMPRESSOR,)
# Vacation as the app decides it (`hpwh.vacation_active`), from the mode and the two
# dates; built on `machMode`, the one attribute both of its branches read. No device
# class: none of Home Assistant's says "away".
_HPWH_VACATION = HonBinarySensorEntityDescription(
    key="vacation_active",
    icon="mdi:beach",
    attr_key="machMode",
)

_HEAT_PUMP_WATER_HEATER_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    _HPWH_COMPRESSOR,
    _HPWH_ELECTRIC,
    HonBinarySensorEntityDescription(
        key="boost",
        icon="mdi:rocket-launch",
        attr_key="boostStatus",
        value_fn=_hpwh_is_one,
    ),
    HonBinarySensorEntityDescription(
        key="sterilization_running",
        icon="mdi:bacteria-outline",
        attr_key="sterilizationCurrentStatus",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=_hpwh_is_one,
    ),
    _HPWH_VACATION,
    # `autoDefrostStatus` has 0 occurrences in the app (2.27.9 and 2.30.7), so no
    # comparison to copy: on at anything but "0", like the two heating flags, because
    # an unknown non-zero code is more likely a defrost variant than an idle state.
    # Disabled by default for the same lack of evidence; seen to change on #115 only.
    HonBinarySensorEntityDescription(
        key="defrost",
        icon="mdi:snowflake-melt",
        attr_key="autoDefrostStatus",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=_hpwh_not_zero,
        entity_registry_enabled_default=False,
    ),
)


def _aw_flag(
    key: str, attr: str, icon: str, *, running: bool = False, enabled: bool = True
) -> HonBinarySensorEntityDescription:
    return HonBinarySensorEntityDescription(
        key=key,
        attr_key=attr,
        icon=icon,
        device_class=BinarySensorDeviceClass.RUNNING if running else None,
        value_fn=flag,
        entity_registry_enabled_default=enabled,
    )


# Air-to-water heat pump (AW, #158): the state the unit reports, never the setting
# that asks for it (`fastDhwStatus`, not `fastDhw`). The app compares each with '1'
# (apk2 decomp.txt:2317933-2318117 turbo, quiet, eco, sterilization and holiday,
# 2184305-2184314 fast hot water, 3976484-3976573 power).
_AIR_TO_WATER_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    _aw_flag("powered_on", "onOffStatus", "mdi:power"),
    _aw_flag("fast_dhw", "fastDhwStatus", "mdi:water-boiler"),
    _aw_flag(
        "sterilization_running", "sterilizationModeStatus", "mdi:bacteria-outline",
        running=True,
    ),
    _aw_flag("eco_active", "ecoModeStatus", "mdi:leaf"),
    _aw_flag("turbo_active", "turboModeStatus", "mdi:rocket-launch"),
    _aw_flag("quiet_active", "quietModeStatus", "mdi:volume-off"),
    _aw_flag("vacation_active", "holidayActState", "mdi:beach"),
    # Disabled by default: the meaning is inferred from the name only, not proven. The
    # app never reads either key, and they were 0 on both units seen.
    _aw_flag(
        "electric_heater_1", "iduElectricHeaterActState1", "mdi:heating-coil",
        running=True, enabled=False,
    ),
    _aw_flag(
        "electric_heater_2", "iduElectricHeaterActState2", "mdi:heating-coil",
        running=True, enabled=False,
    ),
)

# Air purifier (AP). Both signals are reported and meaningful with the purifier
# stopped, so neither is gated on power (unlike the AP environmental sensors).
_AIR_PURIFIER_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    HonBinarySensorEntityDescription(
        key="eco_active",
        attr_key="ecoModeStatus",       # AP_PARAMS_ENUM; 1 = eco engaged
        icon="mdi:leaf",
        value_fn=is_engaged,
    ),
    # Derived through has_problem() rather than compared to one literal: the
    # device spells "no error" as zero, "00" and "100" interchangeably, so a
    # single on_value would report a healthy purifier as faulty.
    HonBinarySensorEntityDescription(
        key="problem",
        attr_key="errors",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=has_problem,
    ),
    # EXPERIMENTAL interpretation of the raw `coLevel` the AP sensor table already
    # reports. Only the alarming value is known, so this is on for that value and
    # UNAVAILABLE for everything else: it never reports an all-clear. Diagnostic
    # category and deliberately NO device class -- BinarySensorDeviceClass.SAFETY
    # would present it as a certified detector, which it is not.
    HonBinarySensorEntityDescription(
        key="co_alarm",
        attr_key="coLevel",
        icon="mdi:molecule-co",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=co_alarm,
        experimental=True,
        unavailable_when_unmapped=True,
    ),
)

def _lc_binary(
    base: HonBinarySensorEntityDescription, unit: str, attr_key: str
) -> HonBinarySensorEntityDescription:
    """A Laundry Centre row: the washer/dryer description, re-pointed at the LC key (#124)."""
    return replace(base, unit=unit, attr_key=attr_key)


# Laundry Centre (LC, #124): read-only; the unit rows sit on the unit's child device.
# The dosing flags are unprefixed on the shadow: the dosing system is the washer's.
_LC_BINARY: tuple[HonBinarySensorEntityDescription, ...] = (
    _lc_binary(_REMOTE_CONTROL, "WM", "WMremoteCtrValid"),
    _lc_binary(_DOOR_OPEN, "WM", "WMdoorStatus"),
    _lc_binary(_DOOR_LOCK, "WM", "WMdoorLockStatus"),
    HonBinarySensorEntityDescription(
        key="pause", icon="mdi:pause", attr_key="WMpause", unit="WM",
    ),
    HonBinarySensorEntityDescription(
        key="auto_detergent", icon="mdi:cup-water", attr_key="autoDetergentStatus", unit="WM",
    ),
    HonBinarySensorEntityDescription(
        key="auto_softener", icon="mdi:cup-water", attr_key="autoSoftenerStatus", unit="WM",
    ),
    _lc_binary(_REMOTE_CONTROL, "TD", "TDremoteCtrValid"),
    HonBinarySensorEntityDescription(
        key="pause", icon="mdi:pause", attr_key="TDpause", unit="TD",
    ),
)

BINARY_SENSORS: dict[str, tuple[HonBinarySensorEntityDescription, ...]] = {
    APPLIANCE_AP: _AIR_PURIFIER_BINARY,
    APPLIANCE_WM: _WASH_BINARY,
    APPLIANCE_WD: _WASH_BINARY,
    APPLIANCE_TD: _DRY_BINARY,
    APPLIANCE_AC: _AC_BINARY,
    # Tier 2 (read-only). FR/FRE reuse the fridge set, HOB the hob set.
    APPLIANCE_REF: _COOLING_BINARY,
    APPLIANCE_FR: _COOLING_BINARY,
    APPLIANCE_FRE: _COOLING_BINARY,
    APPLIANCE_OV: _OVEN_BINARY,
    APPLIANCE_DW: _DISHWASHER_BINARY,
    APPLIANCE_WC: _WINE_BINARY,
    APPLIANCE_IH: _HOB_BINARY,
    APPLIANCE_HOB: _HOB_BINARY,
    APPLIANCE_HO: _HOOD_BINARY,
    APPLIANCE_WH: _WATER_HEATER_BINARY,
    APPLIANCE_HW: _HEAT_PUMP_WATER_HEATER_BINARY,
    APPLIANCE_AW: _AIR_TO_WATER_BINARY,
    APPLIANCE_LC: _LC_BINARY,
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Create the binary sensors only for the keys actually exposed by the device."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    coordinator = entry_data["coordinator"]
    entities: list[BinarySensorEntity] = []
    data_map = coordinator_data_map(coordinator)
    experimental = bool(entry.options.get(CONF_ENABLE_EXPERIMENTAL, False))
    for appliance_id, data in data_map.items():
        app_type = data.get("type", "")
        attributes = data.get("attributes", {})
        attributes = attributes if isinstance(attributes, dict) else {}
        created: list[str] = []
        # Which fridge mode flags this appliance also exposes as a SWITCH (#93). Resolved
        # once per device from the write schema -- the same `flag_codes` the switch
        # platform gates on, so the two can never disagree about which readings have a
        # control beside them. Empty for every other appliance type.
        replaced_by_switch = (
            {REF_FLAG_TO_PARAM[code] for code in flag_codes(data.get("appliance"))}
            if app_type in _COOLING_TYPES
            else frozenset()
        )
        for description in BINARY_SENSORS.get(app_type, ()):
            # Inferred from incomplete evidence: absent unless explicitly enabled.
            if description.experimental and not experimental:
                continue
            if description.attr_key not in attributes:
                _LOGGER.debug(
                    "Binary debug: skip '%s' on '%s' id=%s (key '%s' absent)",
                    description.key, data.get("name"), redact_id(appliance_id), description.attr_key,
                )
                continue
            # Keep Fresh needs the phase and the machine mode beside its own flag, which
            # a value_fn never sees -- it only gets the flag (#112).
            if description is _KEEP_FRESH:
                entity_class = HonKeepFreshBinarySensor
            elif description is _HPWH_VACATION:
                # Reads the dates beside the mode, and the appliance's series (#113).
                entity_class = HonHeatPumpVacationBinarySensor
            elif description in _HPWH_VACATION_MASKED:
                entity_class = HonHeatPumpSourceBinarySensor
            else:
                entity_class = HonBinarySensor
            entities.append(
                entity_class(
                    coordinator,
                    appliance_id,
                    description,
                    hidden=description.attr_key in replaced_by_switch,
                )
            )
            created.append(description.key)
        # Universal capability-gated binaries (any type that reports the attr).
        for description in _UNIVERSAL_GATED:
            if description.attr_key not in attributes:
                continue
            entities.append(HonBinarySensor(coordinator, appliance_id, description))
            created.append(description.key)
        # Connectivity: universal (every type, even those without a per-type set) and not
        # capability-gated: it must always exist to signal the connection state.
        entities.append(HonConnectivityBinarySensor(coordinator, appliance_id, _CONNECTIVITY))
        created.append(_CONNECTIVITY.key)
        _LOGGER.debug(
            "Binary debug: '%s' (type=%s, id=%s) -> %d binary sensors %s",
            data.get("name"), app_type, redact_id(appliance_id), len(created), created,
        )
    # Account-level diagnostic binary sensor (one per config entry).
    sw_version = entry_data.get("integration_version")
    entities.append(HonUpdateOkBinarySensor(coordinator, entry, sw_version))
    async_add_entities(entities)


class HonBinarySensor(HonBaseEntity, BinarySensorEntity):
    """Haier hOn binary sensor driven by HonBinarySensorEntityDescription."""

    entity_description: HonBinarySensorEntityDescription

    def __init__(
        self,
        coordinator,
        appliance_id: str,
        description: HonBinarySensorEntityDescription,
        hidden: bool = False,
    ) -> None:
        super().__init__(coordinator, appliance_id)
        self.entity_description = description
        self._attr_translation_key = description.translation_key or description.key
        self._attr_unique_id = f"{appliance_id}_{description.key}"
        if description.unit is not None:
            # A Laundry Centre unit: its own child device and a unique_id that names it,
            # since the washer and the dryer share every key (#124).
            self._unit = description.unit
            self._attr_unique_id = f"{appliance_id}_{description.unit}_{description.key}"
        # Set only when this DEVICE also got a control for the same register (#93).
        # Assigned on the instance rather than declared on the description because the
        # answer is per appliance: the same row is a duplicate on a fridge whose
        # `stopProgram` can clear the flag and the only reading there is on one whose
        # cannot. Home Assistant reads this at FIRST registration only, so it never
        # removes anything from a user who already has the entity.
        if hidden:
            self._attr_entity_registry_enabled_default = False

    @property
    def available(self) -> bool:
        """Base rules first; an uninterpretable reading then hides the entity.

        Only descriptions that opt in are affected (the flag defaults off), so no
        existing binary changes behavior.
        """
        if not super().available:
            return False
        if self.entity_description.unavailable_when_unmapped and self.is_on is None:
            return False
        return True

    @property
    def is_on(self) -> bool | None:
        raw = self._get_attr(self.entity_description.attr_key)
        if raw is None:
            return None
        value_fn = self.entity_description.value_fn
        if value_fn is not None:
            return value_fn(raw)
        return str(raw) == self.entity_description.on_value


class HonKeepFreshBinarySensor(HonBinarySensor):
    """Keep Fresh phase: the flag read together with the phase and the mode (#112)."""

    @property
    def is_on(self) -> bool | None:
        fresh_air = self._get_attr(self.entity_description.attr_key)
        if fresh_air is None:
            return None
        return keep_fresh_phase(
            fresh_air,
            self._get_attr(WM_ATTR_PROGRAM_PHASE),
            self._get_attr(WM_ATTR_STATUS),
        )


class HonHeatPumpVacationBinarySensor(HonBinarySensor):
    """Heat-pump water heater vacation, by the app's rule for the appliance's series."""

    @property
    def is_on(self) -> bool | None:
        if self._get_attr(self.entity_description.attr_key) is None:
            return None
        return vacation_active(self._get_attr, appliance_series(self._appliance))


class HonHeatPumpSourceBinarySensor(HonBinarySensor):
    """A heating source of the heat-pump water heater: off during a vacation."""

    @property
    def is_on(self) -> bool | None:
        running = super().is_on
        if running is None:
            return None
        if vacation_active(self._get_attr, appliance_series(self._appliance)):
            return False
        return running


class HonConnectivityBinarySensor(HonBinarySensor):
    """Device connectivity. ALWAYS available (even if the device is offline): it must
    be able to signal 'disconnected'. `on` = connected. Bypasses the availability gate
    of base_entity (which would mark it unavailable exactly when it is needed)."""

    @property
    def available(self) -> bool:
        # no connectivity gate: it is enough that the coordinator is ok and the appliance present
        return self._present

    @property
    def is_on(self) -> bool | None:
        # `available` is a bool (from the engine), not a raw "1"/"0": read it directly
        val = self._attributes.get("available")
        return None if val is None else bool(val)


class HonUpdateOkBinarySensor(HonAccountCoordinatorEntity, BinarySensorEntity):
    """Whether the last coordinator refresh succeeded (account diagnostics)."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_translation_key = "update_ok"

    def __init__(self, coordinator, entry, sw_version: str | None = None) -> None:
        super().__init__(coordinator, entry, "update_ok", sw_version)

    @property
    def is_on(self) -> bool:
        return bool(getattr(self.coordinator, "last_update_success", True))
