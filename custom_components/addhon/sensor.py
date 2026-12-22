# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Haier hOn sensors, defined per appliance type via a description table.

The sensor set depends on the type (AC / WM / WD / TD): the washing machine (WM)
and the washer-dryer (WD) have the water + energy sensors; the tumble dryer (TD)
does NOT use water and does not expose those counters, so it only gets state,
remaining time and cycles (from programsCounter). The air conditioner (AC) has
temperatures, humidity, compressor frequency and energy.

CONSTRAINT: the `key` of each description matches the SUFFIX of the historic
unique_id (e.g. "temp_indoor", "total_energy", "state", "total_washes"): it must
NOT be changed, otherwise already-registered entities would be duplicated/orphaned.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
import logging
import math
import time

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EntityCategory,
    UnitOfEnergy,
    UnitOfMass,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .base_entity import (
    HonAccountCoordinatorEntity,
    HonAccountEntity,
    HonBaseEntity,
    coordinator_data_map,
)
from .client.engine.hqd_duration import delay_counts_to_end, started_programme_duration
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
    APPLIANCE_LC,
    APPLIANCE_IH,
    APPLIANCE_KT,
    APPLIANCE_OV,
    APPLIANCE_REF,
    APPLIANCE_RVC,
    APPLIANCE_TD,
    APPLIANCE_WC,
    APPLIANCE_WD,
    APPLIANCE_WH,
    APPLIANCE_WM,
    AC_ATTR_CH2O,
    CONF_ENABLE_DEBUG,
    CONF_ENABLE_EXPERIMENTAL,
    CONF_ENABLE_MQTT_DEBUG,
    AC_ATTR_CO2,
    AC_ATTR_COMPRESSOR_FREQ,
    AC_ATTR_CURRENT_TEMP,
    AC_ATTR_HUMIDITY_INDOOR,
    AC_ATTR_OUTDOOR_TEMP,
    AC_ATTR_PM25,
    AC_ATTR_POWER,
    AC_ATTR_TOTAL_ENERGY,
    DOMAIN,
    DW_LEVEL_MAP,
    MACHINE_MODE_MAP,
    PROGRAM_PENDING_STORE,
    RVC_POWER_MAP,
    RVC_STATE_MAP,
    STAIN_TYPE_MAP,
    TD_ATTR_CYCLES,
    LC_TUMBLE_DRYER_PHASE_MAP,
    LC_WASHING_PHASE_MAP,
    TUMBLE_DRYER_PHASE_MAP,
    WASHING_PHASE_MAP,
    WASHING_PHASE_MAP_HQD,
    WH_PHASE_MAP,
    WM_ATTR_CURRENT_ENERGY,
    WM_ATTR_CURRENT_WATER,
    WM_ATTR_DELAY,
    WM_ATTR_DELAY_STATUS,
    WM_ATTR_DIRT_LEVEL,
    WM_ATTR_DRY_LEVEL,
    WM_ATTR_ERRORS,
    WM_ATTR_LOADING,
    WM_ATTR_PROGRAM,
    WM_ATTR_PROGRAM_NAME,
    WM_ATTR_PROGRAM_PHASE,
    WM_ATTR_REMAINING,
    WM_ATTR_SPIN_SPEED,
    WM_ATTR_STATUS,
    WM_ATTR_TEMP,
    WM_ATTR_TOTAL_ENERGY,
    WM_ATTR_TOTAL_WASH,
    WM_ATTR_TOTAL_WATER,
    WM_STATE_MAP,
)
from .air_purifier import (
    AP_AIR_QUALITY_LABELS,
    air_quality_label,
    environment_available,
    filter_remaining,
    normalize_error,
)
from .air_to_water import (
    MODES as AW_MODES,
    OPERATIONS as AW_OPERATIONS,
    error_code as aw_error_code,
    mode_key as aw_mode_key,
    operation_key as aw_operation_key,
    water_temperature,
)
from .appliance_errors import (
    error_codes,
    error_state,
    is_no_error,
    troubleshooting_params,
    troubleshooting_text,
)
from .debug_utils import redact_id
from .hpwh import (
    HPWH_DATE,
    HPWH_ENERGY_COUNTERS,
    HPWH_ENERGY_STORE,
    HPWH_MODE_MAP,
    HPWH_STATES,
    Lifetime,
    appliance_series,
    device_year,
    eco_window_attributes,
    eco_window_text,
    heat_pump_state,
    lifetime_as_dict,
    lifetime_from_dict,
    lifetime_step,
    mode_key,
    water_level_percent,
    year_windows,
)
from .hon_commands import (
    find_settings_param,
    param_range,
    param_values,
)
from .program_labels import for_coordinator, lc_label_target
from .program_options import (
    catalog_declares_ancillary,
    cycle_option_raw,
    programme_ancillary_raw,
)
from .ref_programs import model_zones as _model_zones, my_zone_code_for_value, my_zone_codes

_LOGGER = logging.getLogger(__name__)


def _wm_state(raw) -> str | None:
    """Map machMode to the washer/dryer ENUM state key (None if missing/unknown)."""
    if raw is None:
        return None
    return WM_STATE_MAP.get(str(raw))


@dataclass(frozen=True, kw_only=True)
class HonSensorEntityDescription(SensorEntityDescription):
    """Description of a Haier hOn sensor.

    - `key` = historic unique_id suffix (do NOT modify).
    - `attr_key` = the attribute key read via HonBaseEntity._get_attr.
    - `value_fn` optional, transforms the raw value (e.g. a textual state map);
      without value_fn the value is converted to float (None if not numeric).
    - `gated` = if True the sensor is CAPABILITY-GATED: it is created only if the
      device actually exposes `attr_key` (present in coordinator.data[id]
      ["attributes"]). Used for the Tier 2 types, mapped from the app but not
      validated live, so a missing parameter does not produce an "unknown" entity.
      The historic types (AC/WM/WD/TD) stay gated=False (always created).
    """

    attr_key: str
    value_fn: Callable[[object], object] | None = None
    gated: bool = False
    # Alternative attribute names to try (in order) when `attr_key` is absent.
    # Used for params reported under different names across models (e.g. a
    # dishwasher wash temperature under `temp` or `temperature`).
    attr_fallbacks: tuple[str, ...] = ()
    # When True, a zero/empty primary value is treated as a placeholder MISS so the
    # attr_fallbacks chain keeps looking (e.g. actualWeight=0 -> weight=3). Opt-in:
    # other sensors may legitimately report 0, so this never changes their behavior.
    zero_is_missing: bool = False
    # When True the entity is unavailable unless the appliance confirms it is
    # powered on. Declared per description rather than as a key list inside
    # `available`, so which readings are live telemetry stays visible in the table
    # itself. Defaults off: no existing entity changes behavior.
    requires_power: bool = False
    # When True the sensor exists only while the experimental option is on: its
    # meaning is inferred from incomplete evidence.
    experimental: bool = False
    # When True the entity hides instead of reporting a value it cannot interpret
    # (value_fn returned None). For an experimental mapping that covers a single
    # confirmed raw value, an unconfirmed reading is not knowledge.
    unavailable_when_unmapped: bool = False
    # Zone the MODEL CATALOGUE must declare for this entity to exist, on top of the
    # `gated` shadow test. The shadow is not the criterion the app uses for a fridge: it
    # splits `applianceModel.attributes.zones` on "|" and filters its zone cards on that
    # alone. The distinction is not academic -- the app's own abandoned helper derived
    # zones from the truthiness of `tempSelZ*` instead, and would have dropped a My Zone
    # whose setpoint reads 0, which is a legitimate mode (#93). Defaults to None: no
    # existing entity changes behaviour.
    requires_zone: str | None = None
    # Laundry Centre unit (`"WM"` / `"TD"`) the entity belongs to (#124): it sits on that
    # unit's child device and its unique_id carries the unit. None everywhere else.
    unit: str | None = None
    # When True, what the running cycle was started with comes first, then the shadow
    # (`program_options.cycle_option_raw`, issue #138): for a value the shadow does not
    # report during a cycle. Defaults off: no existing entity changes behaviour.
    cycle_option: bool = False
    # When True `attr_key` is an ancillary key of the programme catalogue, not a shadow
    # key: a `gated` entity then exists where at least one programme declares it (the
    # catalogue replaces the shadow as the gate's source), and reads it
    # off the programme under way, else the one selected (`programme_ancillary_raw`).
    # Defaults off: no existing entity changes behaviour.
    catalog_ancillary: bool = False


# State + remaining time: identical for washer/washer-dryer/tumble dryer.
_STATE = HonSensorEntityDescription(
    key="state",
    icon="mdi:washing-machine",
    attr_key=WM_ATTR_STATUS,
    device_class=SensorDeviceClass.ENUM,
    options=sorted(set(WM_STATE_MAP.values())),
    value_fn=_wm_state,
)
_REMAINING = HonSensorEntityDescription(
    key="remaining_time",
    attr_key=WM_ATTR_REMAINING,
    native_unit_of_measurement=UnitOfTime.MINUTES,
    device_class=SensorDeviceClass.DURATION,
)

# Consumption sensors for washer/washer-dryer (they use water + energy).
_WASH_CONSUMPTION: tuple[HonSensorEntityDescription, ...] = (
    HonSensorEntityDescription(
        key="total_washes",
        attr_key=WM_ATTR_TOTAL_WASH,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    HonSensorEntityDescription(
        key="total_water",
        attr_key=WM_ATTR_TOTAL_WATER,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    HonSensorEntityDescription(
        key="total_energy",
        attr_key=WM_ATTR_TOTAL_ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    HonSensorEntityDescription(
        key="current_energy",
        attr_key=WM_ATTR_CURRENT_ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
    ),
    HonSensorEntityDescription(
        key="current_water",
        attr_key=WM_ATTR_CURRENT_WATER,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL,
    ),
)

# Extra sensors for the wash group (keys confirmed live on HW80 / HD100).
# `program_name` is text (no float conversion); the dirt/dry levels are raw
# integer values (labels deferred to a later step).
def _as_text(raw) -> str | None:
    return None if raw is None else str(raw)


# The app's SKIP_PHASE marker in both washer tables (const.WASHING_PHASE_MAP*).
_PHASE_SKIP = "phase_skip"


def wash_phase(raw, hqd: bool = False) -> str | None:
    """prPhase -> washing-phase ENUM key, as the app's `getAppliancePhaseFromParameters`.

    `hqd` picks the HQD-platform table (#112). A SKIP_PHASE entry shows the phase of the
    previous number, one step back and no further, as the app does (apk2
    decomp.txt:1361214-1361228). None if missing or unknown.
    """
    if raw is None:
        return None
    try:
        number = int(float(raw))
    except (TypeError, ValueError):
        return None
    table = WASHING_PHASE_MAP_HQD if hqd else WASHING_PHASE_MAP
    key = table.get(str(number))
    if key == _PHASE_SKIP:
        key = table.get(str(number - 1))
    return None if key == _PHASE_SKIP else key


def _phase_wash(raw) -> str | None:
    """prPhase -> washing-phase ENUM key on the standard table (None if missing/unknown)."""
    return wash_phase(raw)


def _phase_dry(raw) -> str | None:
    """prPhase -> tumble-dryer phase ENUM key (None if missing/unknown)."""
    if raw is None:
        return None
    return TUMBLE_DRYER_PHASE_MAP.get(str(raw))


def _lc_phase(raw, table: dict[str, str]) -> str | None:
    """Look a phase number up in an LC table: None if missing, garbage or unlisted.

    The LC tables carry no SKIP entry, so there is nothing to step back over (#124).
    """
    if raw is None:
        return None
    try:
        return table.get(str(int(float(raw))))
    except (TypeError, ValueError, OverflowError):
        return None


def lc_wash_phase(raw) -> str | None:
    """`WMprPhase` -> washing-phase ENUM key, on the Laundry Centre washer table."""
    return _lc_phase(raw, LC_WASHING_PHASE_MAP)


def lc_dry_phase(raw) -> str | None:
    """`TDprPhase` -> dryer-phase ENUM key, on the Laundry Centre dryer table."""
    return _lc_phase(raw, LC_TUMBLE_DRYER_PHASE_MAP)


def _stain(raw) -> str | None:
    """stainType -> stain ENUM key (None if missing/unknown)."""
    if raw is None:
        return None
    return STAIN_TYPE_MAP.get(str(raw))


def _loading_pct(raw) -> float | None:
    """Average drum-load percentage from the loadingPercentage attribute.

    Laundry devices report loadingPercentage as a history LIST of
    {"current", "max", "date"} records (load vs drum capacity over past cycles),
    not a scalar, so the generic float() path would raise on the list and the
    sensor would stay unknown. Following the official app's "Loading Percentage"
    statistic, a record whose own max is 0/missing borrows the largest max in the
    list, each record's current is clamped to its max, and the load percent
    (current / max * 100) is averaged across the records. The clamp keeps the
    result within 0..100. A plain scalar / numeric string is passed through
    unchanged for forward/backward compatibility.

    The app limits the average to the five most recent records by `date`. We
    deliberately average ALL records instead and ignore `date`: its serialization
    is not verified against a live washer (the only known sample is the app's mock
    of JS Date objects), so any ordering would be unreliable, and the app's own
    backfill reducer is buggy. Real statistics lists observed so far are short
    (<= 5), where averaging all and "the most recent five" are identical. Revisit
    the windowing once a washer is available to validate the `date` shape live.

    Returns None (sensor "unknown", not a crash) when the value is missing, the
    list is empty/malformed, or no usable max can be derived (e.g. a device with
    no completed cycle yet, whose records all report max == 0 so drum capacity is
    unknown).
    """
    if raw is None:
        return None
    # Scalar / numeric-string passthrough (a model that ever reports a plain value).
    if not isinstance(raw, (list, tuple)):
        try:
            value = float(raw)
        except (ValueError, TypeError):
            return None
        return value if math.isfinite(value) else None
    records = [r for r in raw if isinstance(r, dict) and r.get("current") is not None]
    if not records:
        return None
    # Fleet-wide fallback for records whose own max is 0/missing: borrow the
    # largest known drum capacity (a clean global max, unlike the app's reducer).
    valid_maxes = []
    for record in records:
        try:
            candidate = float(record["max"])
        except (KeyError, ValueError, TypeError):
            continue
        if math.isfinite(candidate) and candidate > 0:
            valid_maxes.append(candidate)
    fallback_max = max(valid_maxes) if valid_maxes else None
    ratios = []
    for record in records:
        try:
            current = float(record["current"])
        except (ValueError, TypeError):
            continue
        try:
            maximum = float(record.get("max"))
        except (ValueError, TypeError):
            maximum = 0.0
        # A non-finite/non-positive own max is unusable; borrow the fleet capacity.
        usable_max = maximum if (math.isfinite(maximum) and maximum > 0) else None
        denom = usable_max if usable_max else fallback_max
        if not denom or denom <= 0:
            continue
        current = min(current, denom)  # clamp like the app's Math.min(current, max)
        ratio = current / denom * 100.0
        if math.isfinite(ratio) and ratio >= 0:
            ratios.append(ratio)
    if not ratios:
        return None
    return round(sum(ratios) / len(ratios), 1)


def _g_grams(key: str, attr: str) -> "HonSensorEntityDescription":
    """Gated mass sensor in grams (e.g. auto-dosed detergent/softener weight)."""
    return HonSensorEntityDescription(
        key=key,
        attr_key=attr,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    )


def _g_int(key: str, attr: str, icon: str | None = None) -> "HonSensorEntityDescription":
    """Gated plain-integer sensor: no device_class/unit, default float() render."""
    return HonSensorEntityDescription(key=key, attr_key=attr, icon=icon, gated=True)


# Every description with this key is built as a HonProgramNameSensor (see
# async_setup_entry), so the raw hOn i18n key gets resolved to a readable label. The
# per-type generic rows below (`_g_text("program_name", ...)`) share the key on purpose:
# a dishwasher's or oven's program name needs exactly the same treatment.
PROGRAM_NAME_KEY = "program_name"

_PROGRAM_NAME = HonSensorEntityDescription(
    key=PROGRAM_NAME_KEY,
    icon="mdi:format-list-bulleted",
    attr_key=WM_ATTR_PROGRAM_NAME,
    value_fn=_as_text,
)
_PHASE_WASH = HonSensorEntityDescription(
    key="program_phase",
    icon="mdi:washing-machine",
    attr_key=WM_ATTR_PROGRAM_PHASE,
    device_class=SensorDeviceClass.ENUM,
    # Both tables: the platform is per appliance, the options per description.
    options=sorted(
        (set(WASHING_PHASE_MAP.values()) | set(WASHING_PHASE_MAP_HQD.values())) - {_PHASE_SKIP}
    ),
    value_fn=_phase_wash,
)
_PHASE_DRY = HonSensorEntityDescription(
    key="program_phase",
    translation_key="dryer_phase",
    icon="mdi:tumble-dryer",
    attr_key=WM_ATTR_PROGRAM_PHASE,
    device_class=SensorDeviceClass.ENUM,
    options=sorted(set(TUMBLE_DRYER_PHASE_MAP.values())),
    value_fn=_phase_dry,
)
# The washer, washer-dryer and dryer fault register, shown as the app shows it: the
# raw value is a hex bitmask and the app keeps the code of its lowest set bit
# (`errorBitmask`, apk2 decomp.txt @1551402-1551498; see appliance_errors). Every
# code goes in the `codes` attribute (HonErrorsSensor).
_ERRORS = HonSensorEntityDescription(
    key="errors",
    icon="mdi:alert-circle-outline",
    attr_key=WM_ATTR_ERRORS,
    value_fn=error_state,
)
_DELAY = HonSensorEntityDescription(
    key="delay_time",
    icon="mdi:timer-sand",
    attr_key=WM_ATTR_DELAY,
    native_unit_of_measurement=UnitOfTime.MINUTES,
    device_class=SensorDeviceClass.DURATION,
)
_LOADING = HonSensorEntityDescription(
    key="loading_percentage",
    icon="mdi:weight",
    attr_key=WM_ATTR_LOADING,
    native_unit_of_measurement="%",
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_loading_pct,
)
_DRY_LEVEL = HonSensorEntityDescription(
    key="dry_level",
    icon="mdi:tumble-dryer",
    attr_key=WM_ATTR_DRY_LEVEL,
)
# Washer/washer-dryer only (wash side).
_WASH_EXTRA: tuple[HonSensorEntityDescription, ...] = (
    HonSensorEntityDescription(
        key="spin_speed",
        icon="mdi:rotate-3d-variant",
        attr_key=WM_ATTR_SPIN_SPEED,
        native_unit_of_measurement="rpm",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HonSensorEntityDescription(
        key="wash_temperature",
        attr_key=WM_ATTR_TEMP,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HonSensorEntityDescription(
        key="dirty_level",
        icon="mdi:liquid-spot",
        attr_key=WM_ATTR_DIRT_LEVEL,
    ),
    HonSensorEntityDescription(
        key="stain_type",
        icon="mdi:liquid-spot",
        attr_key="stainType",
        device_class=SensorDeviceClass.ENUM,
        options=sorted(set(STAIN_TYPE_MAP.values())),
        value_fn=_stain,
        cycle_option=True,
    ),
)

# Auto-dose / cycle telemetry (premium features, not on every model). gated=True so
# they self-suppress where absent. currentWashCycle/remainingRinseIterations are
# gvigroux-live-tested bare params (the decomp has only the WM-prefixed statistics
# form), so gating is essential.
_WASH_DOSE: tuple[HonSensorEntityDescription, ...] = (
    _g_int("current_wash_cycle", "currentWashCycle", icon="mdi:counter"),
    _g_int("remaining_rinses", "remainingRinseIterations", icon="mdi:water-sync"),
    HonSensorEntityDescription(
        # Auto-dose strength relative to a standard dose (0=off/70=eco/100=std/
        # 120=boost), not a continuous tank level: keep the "%" but no state_class
        # (it is a stepped setpoint, not a quantity to graph).
        key="detergent_level",
        attr_key="detergentPercent",
        native_unit_of_measurement="%",
        icon="mdi:cup-water",
        gated=True,
    ),
    _g_grams("detergent_weight", "haier_DetergentWeight"),
    _g_grams("softener_weight", "haier_SoftenerWeight"),
    # The detergent dose the programme suggests, in quarters, read off the programme
    # catalogue (`catalog_ancillary`). The app reads both from the programme's
    # ancillaryParameters fixedValue (the options view @4311864-4311878, the detail
    # screen @4865565-4865580) and shows each as "<value>/4" under
    # DETERGENT_DOSE_SUGGESTIONS (@4312790-4312894), on every washing screen but the
    # dryer's (@4311752). Off by default as secondary readings. The app has no
    # softener dose.
    HonSensorEntityDescription(
        key="liquid_detergent_dose",
        attr_key="liquidDetergentDose",
        icon="mdi:cup-water",
        gated=True,
        catalog_ancillary=True,
        entity_registry_enabled_default=False,
    ),
    HonSensorEntityDescription(
        key="powder_detergent_dose",
        attr_key="powderDetergentDose",
        icon="mdi:cup",
        gated=True,
        catalog_ancillary=True,
        entity_registry_enabled_default=False,
    ),
)
# Drum-load estimate (kg) the machine derives before/after a cycle. gvigroux-live
# on WM/WD; gated (not every model auto-weighs). `weight` is the cross-model
# fallback attribute name (gvigroux sensor.py:181 reads `weight` when `actualWeight`
# is absent).
_ESTIMATED_WEIGHT = HonSensorEntityDescription(
    key="estimated_weight",
    icon="mdi:weight-kilogram",
    attr_key="actualWeight",
    attr_fallbacks=("weight",),
    zero_is_missing=True,  # actualWeight=0 is a placeholder -> fall back to weight
    native_unit_of_measurement=UnitOfMass.KILOGRAMS,
    device_class=SensorDeviceClass.WEIGHT,
    state_class=SensorStateClass.MEASUREMENT,
    gated=True,
)
# Washer (WM): state/time + program + wash extras + load/delay + consumption + dose.
_WASHER: tuple[HonSensorEntityDescription, ...] = (
    _STATE, _REMAINING, _PROGRAM_NAME, _PHASE_WASH, *_WASH_EXTRA, _LOADING, _DELAY,
    _ERRORS, *_WASH_CONSUMPTION, *_WASH_DOSE, _ESTIMATED_WEIGHT,
)
# Washer-dryer (WD = WM + drying): like the washer + dry level.
_WASHER_DRYER: tuple[HonSensorEntityDescription, ...] = (
    _STATE, _REMAINING, _PROGRAM_NAME, _PHASE_WASH, *_WASH_EXTRA, _DRY_LEVEL, _LOADING,
    _DELAY, _ERRORS, *_WASH_CONSUMPTION, *_WASH_DOSE, _ESTIMATED_WEIGHT,
)

# Tumble dryer: no water/energy (hOn does not expose them for the TD). The cycles
# reuse the "total_washes" suffix but read programsCounter, so the already-
# registered entity (previously always empty on totalWashCycle) is re-pointed to a
# real value without changing entity_id. No loading_percentage: the app gates the
# Loading Percentage statistic to WM/WD only (TD uses loadEfficiency instead), so
# the sensor would be perpetually unknown on a dryer.
_DRYER: tuple[HonSensorEntityDescription, ...] = (
    _STATE,
    _REMAINING,
    _PROGRAM_NAME,
    _PHASE_DRY,
    _DRY_LEVEL,
    _DELAY,
    _ERRORS,
    HonSensorEntityDescription(
        key="temp_level",
        icon="mdi:thermometer-lines",
        attr_key="tempLevel",
    ),
    HonSensorEntityDescription(
        key="total_washes",
        attr_key=TD_ATTR_CYCLES,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
)

# Air conditioner. ENERGY NOTE (#147): `totalElectricityUsed` is a counter in Wh on
# the ACs that meter (AS35SBBHRA-MB: 16-minute steps worth 289-660 W as Wh, with
# `acInput` reading 682 W in the same dump), and 0 from the device itself on the
# ones that do not -- it is not a placeholder of ours. Declared in Wh and shown in
# kWh: the state stays the number the device sent and Home Assistant converts it.
# The washer publishes the SAME key in kWh, so the unit belongs to this row and
# to no shared code. The hOn app never reads the counter: its consumption screen
# is a cloud series already in kWh.
#
# The power row lives only where the device reports `acInput`.
AC_POWER_KEY = "power"
# Seconds between two published power readings: the device pushes a new one about
# every 2 s while it runs (#126), some 1,800 recorder rows an hour unthrottled.
AC_POWER_MIN_INTERVAL = 30.0
_AC: tuple[HonSensorEntityDescription, ...] = (
    HonSensorEntityDescription(
        key="temp_indoor",
        attr_key=AC_ATTR_CURRENT_TEMP,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HonSensorEntityDescription(
        key="temp_outdoor",
        attr_key=AC_ATTR_OUTDOOR_TEMP,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HonSensorEntityDescription(
        key="humidity_indoor",
        attr_key=AC_ATTR_HUMIDITY_INDOOR,
        native_unit_of_measurement="%",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HonSensorEntityDescription(
        key="compressor_freq",
        attr_key=AC_ATTR_COMPRESSOR_FREQ,
        native_unit_of_measurement="Hz",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HonSensorEntityDescription(
        key="total_energy",
        translation_key="ac_total_energy",
        attr_key=AC_ATTR_TOTAL_ENERGY,
        # Wh for every air conditioner, by decision (2026-11-11): no model has been
        # seen counting in kWh. The -MB units are proven in Wh; read as kWh the -PA
        # units of #73 exceed 5.8 times what the appliance can draw; the others
        # report 0, which is 0 in either unit.
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,  # was kWh until v5.29.0
        # Upgrade path, by decision too: same unique_id, no statistics migration. An
        # entity registered in kWh keeps showing kWh; its value drops 1000 times, the
        # recorder reads that as a meter reset, and the statistics recorded before
        # stay 1000 times too high. The CHANGELOG says so and how to correct them.
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,  # the display unit
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.ENERGY,
    ),
    HonSensorEntityDescription(
        key=AC_POWER_KEY,
        translation_key="ac_power",
        attr_key=AC_ATTR_POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        # Created at setup from the attributes the device reports then, as every
        # gated row is: an `acInput` that first shows up later gets its entity at
        # the next reload of the integration. The three dumps that carry it have it
        # from the first shadow, 0 with the unit off.
        gated=True,  # no late creation, for this row as for the others
    ),
    HonSensorEntityDescription(
        key="pm25",
        attr_key=AC_ATTR_PM25,
        native_unit_of_measurement="µg/m³",
        device_class=SensorDeviceClass.PM25,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HonSensorEntityDescription(
        key="co2",
        attr_key=AC_ATTR_CO2,
        native_unit_of_measurement="ppm",
        device_class=SensorDeviceClass.CO2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HonSensorEntityDescription(
        key="ch2o",
        icon="mdi:molecule",
        attr_key=AC_ATTR_CH2O,
        native_unit_of_measurement="mg/m³",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    # Air-quality sensors on air-quality-capable AC / air-sensor units (gvigroux
    # live). gated=True (unlike the always-present AC sensors) so a model without
    # them shows nothing. pm10 is a real mass concentration (ug/m3, like pm25);
    # voc/coLevel/airQuality are small LEVEL indexes in the app (L1..L4 / 0..3),
    # NOT ppb/ppm/0-500 AQI, so they are bare integers (class-less AND unit-less)
    # to avoid asserting a concentration the device does not report.
    HonSensorEntityDescription(
        key="pm10",
        attr_key="pm10ValueIndoor",
        native_unit_of_measurement="µg/m³",
        device_class=SensorDeviceClass.PM10,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    ),
    _g_int("voc", "vocValueIndoor", icon="mdi:molecule"),
    _g_int("co", "coLevel", icon="mdi:molecule"),
    _g_int("air_quality", "airQuality", icon="mdi:air-filter"),
)

# --- Tier 2: read-only sensors (capability-gated) ----------------------------
# Types mapped from the official app but not validated on real devices. Each
# description has gated=True: the entity is created only if the device exposes
# the attribute (see async_setup_entry). The `attr_key` values are the hOn
# parameter names (direct telemetry), used only once here, so they stay inline
# strings (unlike the historic types, which share keys across several platforms).


def _mapped(mapping: dict[str, str]) -> Callable[[object], object]:
    """Build a value_fn that maps the raw value to an ENUM key via `mapping`.

    None / unknown value -> None (the sensor reports "unknown" rather than an
    out-of-options value)."""

    def _fn(raw):
        if raw is None:
            return None
        return mapping.get(str(raw))

    return _fn


def _g_temp(key: str, attr: str) -> HonSensorEntityDescription:
    return HonSensorEntityDescription(
        key=key,
        attr_key=attr,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    )


def _g_minutes(key: str, attr: str) -> HonSensorEntityDescription:
    return HonSensorEntityDescription(
        key=key,
        attr_key=attr,
        icon="mdi:timer-outline",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        gated=True,
    )


def _g_humidity(key: str, attr: str) -> HonSensorEntityDescription:
    return HonSensorEntityDescription(
        key=key,
        attr_key=attr,
        native_unit_of_measurement="%",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    )


def _g_text(key: str, attr: str, icon: str | None = None,
            value_fn: Callable[[object], object] | None = _as_text) -> HonSensorEntityDescription:
    return HonSensorEntityDescription(
        key=key, attr_key=attr, icon=icon, value_fn=value_fn, gated=True,
    )


def _experimental_text(key: str, attr: str) -> HonSensorEntityDescription:
    """Gated RAW reading behind the experimental option.

    For a family whose meaning is documented in the app but whose values this
    integration has never seen move on any real device: the raw code is true, a
    rendered label would not be, and the option keeps it out of everyone's way
    until someone with the hardware can report what it does.
    """
    return HonSensorEntityDescription(
        key=key,
        attr_key=attr,
        icon="mdi:tag-outline",
        value_fn=_as_text,
        gated=True,
        experimental=True,
    )


def _g_enum(key: str, attr: str, mapping: dict[str, str], *,
            translation_key: str | None = None,
            icon: str | None = None,
            requires_zone: str | None = None,
            extra_options: tuple[str, ...] = ()) -> HonSensorEntityDescription:
    """Capability-gated ENUM sensor: native_value is a machine key from `mapping`,
    rendered per-language via the entity state translations.

    `extra_options` declares states a SUBCLASS can report that the mapping alone cannot
    produce. Options and state translations must match exactly, so a state reachable
    only through a subclass still has to be declared here or it would surface as a raw
    key in the UI."""
    return HonSensorEntityDescription(
        key=key,
        translation_key=translation_key,
        attr_key=attr,
        icon=icon,
        device_class=SensorDeviceClass.ENUM,
        options=sorted(set(mapping.values()) | set(extra_options)),
        value_fn=_mapped(mapping),
        gated=True,
        requires_zone=requires_zone,
    )


# --- My Zone drawer mode (issue #93) ------------------------------------------
#
# `tempSelZ3` is the vtRoom1 drawer's MODE register, not a temperature. For the `myZone`
# role -- the default for slot 1 when the model catalogue declares no `vtRoom1`
# attribute -- the app builds a MODE_SELECTION card over it and never a temperature one.
# A temperature spinner on `tempSelZ3` exists only behind a remote feature flag
# ("My Zone Pro"), on Casarte Invista, and on the single-compartment uprights where Z3 is
# the only setpoint there is. Reading it as degrees on a multidoor -- which is what the
# reporter of #93 asked for -- would publish "0 °C" for a drawer that is simply set to
# its Zero Fresh preset.
MY_ZONE_MODE_KEY = "my_zone_mode"
MY_ZONE_MODE_PARAM = "tempSelZ3"
MY_ZONE_MODE_ZONE = "vtRoom1"

# FALLBACK ONLY. The app resolves the value against the DEVICE'S OWN program catalogue
# first and reaches its static table just for numbers no program explains; so does
# `HonMyZoneModeSensor` below. This table is the second answer, not the first.
#
# "2" is `chiller` rather than `quick_cool` on purpose: the app's own 2-branch returns
# QUICK_COOL only when it is running in demo mode, and COOL_DRINK only on Casarte and
# one cube90 series. A real fridge that offers a Quick Cool program still reads
# `quick_cool` here -- through the catalogue lookup, which is where that answer belongs.
#
# No entry for 17: the Holiday program's rules pin `tempSelZ3` (and `tempSelZ1`) to it,
# and while Holiday runs the drawer is in none of its own modes. It falls through to
# `unknown`, which is what the app shows too (NO_MODE_SELECTED).
MY_ZONE_MODE_MAP: dict[str, str] = {
    "0": "zero_fresh",
    "2": "chiller",
    "3": "cool_drink",
    "4": "cheese",
    "5": "fruit_and_veg",
}

# States only the catalogue lookup can produce, declared so they have a label. An ENUM
# sensor may report nothing outside `options`, and options must match the state
# translations exactly, so a state reachable only through the subclass still has to be
# named here. `quick_cool` is the one the fallback table cannot reach: it is what a
# fridge that OFFERS a Quick Cool program means by `tempSelZ3 = 2`, where the table --
# correctly, for a fridge that does not -- says `chiller`.
#
# A model declaring some other drawer program would report its slug untranslated. That
# is the visible, self-announcing kind of gap, and preferable to guessing at a
# vocabulary: every drawer program seen so far is one of these.
MY_ZONE_MODE_PROGRAM_ONLY: tuple[str, ...] = ("quick_cool",)

# Fridge / fridge-freezer / freezer (REF/FR/FRE): per-zone temperatures +
# ambient. Doors / ice-maker / eco are binary sensors (binary_sensor.py).
_COOLING: tuple[HonSensorEntityDescription, ...] = (
    _g_temp("temp_zone1", "tempZ1"),
    _g_temp("temp_zone2", "tempZ2"),
    _g_temp("temp_zone3", "tempZ3"),
    _g_temp("temp_zone4", "tempZ4"),
    _g_temp("temp_upper", "tempUZ"),
    _g_temp("temp_lower", "tempLZ"),
    _g_temp("temp_ambient", "tempEnv"),
    HonSensorEntityDescription(
        key="humidity_ambient",
        attr_key="humidityEnv",
        native_unit_of_measurement="%",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    ),
    # Fault register (issue #93). Two deliberate differences from the `errors` row the
    # oven, dishwasher, wine cooler, hood and vacuum already carry:
    #
    # `normalize_error` and NOT the raw `_as_text` those five use. A fridge spells "no
    # fault" four ways at once, and the app accepts all of them: its shared predicate
    # returns false for '00', '100' and undefined, and the selector behind the fridge
    # dashboard banner is `errors !== '00' && Number(errors) !== 0`. Publishing the bare
    # value would give the same healthy appliance four different states depending on how
    # its firmware spells zero.
    #
    # DIAGNOSTIC and not a headline reading, because a set bit alone is not a verdict
    # here. The app decodes `errors` as a HEX BITMASK and then asks the cloud what each
    # bit means (`config/troubleshooting`, keyed by brand, model and language); its own
    # error banner stays dark until that round trip answers. There is no offline table to
    # copy -- the whole `REF.` namespace holds exactly one error string, a generic status
    # label -- and Haier ships no REF error push notification at all, while it does for
    # the oven, washer, dryer, wine cooler, vacuum and water heater.
    #
    # The value is NOT decoded into per-bit codes on purpose. REF is the one type the app
    # exempts from its own bitmask reduction on the REST path, precisely because the
    # fridge Smart Check-Up wants every bit -- so what arrives here can carry several
    # simultaneous faults, and rendering it as a single code would be a lie.
    # Evidence: apk/analysis/issue93-ref-unmapped-values.md section 3.
    HonSensorEntityDescription(
        key="errors",
        attr_key="errors",
        # The app falls back to the singular `error` when `errors` is absent, and
        # `COMMON_PARAMS_ENUM` declares both spellings for every appliance type.
        attr_fallbacks=("error",),
        icon="mdi:alert-circle-outline",
        value_fn=normalize_error,
        entity_category=EntityCategory.DIAGNOSTIC,
        gated=True,
    ),
    # Doubly gated: the shadow has to carry the register AND the model catalogue has to
    # declare the drawer. See MY_ZONE_MODE_MAP above and HonMyZoneModeSensor below.
    _g_enum(
        MY_ZONE_MODE_KEY,
        MY_ZONE_MODE_PARAM,
        MY_ZONE_MODE_MAP,
        icon="mdi:food-apple-outline",
        requires_zone=MY_ZONE_MODE_ZONE,
        extra_options=MY_ZONE_MODE_PROGRAM_ONLY,
    ),
)

# The three types that share _COOLING. Named because the My Zone correction below
# is REF-shaped and must not reach a hob, which publishes `tempZ{N}` too.
_COOLING_TYPES: tuple[str, ...] = (APPLIANCE_REF, APPLIANCE_FR, APPLIANCE_FRE)

# --- My Zone measured temperature, corrected for the cloud bias of issue #75 ----
#
# Some fridges publish the My Zone drawer's MEASURED temperature 38 °C below
# reality while its setpoint stays correct: HFW7918ENMP reports tempZ3 = -43 with
# tempSelZ4 = -5, HCW58F18EWMP reports tempZ4 = -56 with tempSelZ4 = -18. The
# other zones of the same appliances are exact, so this is not a device-wide scale.
#
# The reading is a real measurement and not the setpoint echoed back. In the debug
# trace of #75 the setpoint stepped 2 -> -5 in a single push and the reading did
# NOT follow: it stayed at -36 for seven more minutes, then walked -37, -38, -39,
# -40, one degree every seven minutes, on its way to -43. Slope 1, offset -38.
# Corrected, that curve starts at +2 -- the setpoint it had been resting at -- and
# cools towards -5, which is what a drawer pulling down actually does.
#
# Nothing in the hOn app compensates it, because the app never displays tempZ* for
# a My Zone: it reads tempSel* and only falls back to tempZ* when the setpoint is
# missing. The bias is upstream, in the model's cloud parameter dictionary, and
# the integration can correct it only downstream (apk/analysis/issue75-*.md).
MY_ZONE_TEMP_KEYS: frozenset[str] = frozenset({"temp_zone3", "temp_zone4"})
MY_ZONE_TEMP_BIAS = 38.0
# The reading is judged against the WHOLE band its setpoint declares, not just its
# lower edge: it has to be impossible as a temperature, AND adding the bias has to
# land it back on a temperature that drawer could really be at.
#
# Testing only the lower edge is not enough, and the failure is not academic. The
# span of a switch zone (-18..+5 on HCW58F18EWMP) is smaller than the bias, so a
# floor-only threshold wide enough to spare a cold-but-healthy drawer stops
# recognising the biased one over the warm half of its own range: the same -38 °C
# error would be corrected with the drawer set to -5 and left alone with it set to
# +2, and the state would step ~35 °C on the crossing. The upper half of the test
# closes that, and costs nothing on the models that never needed it.
#
# How far below its floor a reading must sit to be impossible rather than merely
# cold. A drawer overshooting a super-freeze pull-down can sit several degrees
# under the coldest setpoint it accepts; it does not sit fifteen.
MY_ZONE_BIAS_MARGIN = 15.0
# ...and how far above its ceiling the CORRECTED reading may still land and pass:
# a drawer left open, or an appliance switched off in a warm room, really is above
# its own maximum for a while.
MY_ZONE_BIAS_HEADROOM = 10.0
# My Zone setpoint parameters. A drawer's measure and its setpoint need not share
# an index -- HFW7918ENMP measures on Z3 and is written on Z4 -- and the app itself
# resolves the zones from the WRITE command this way (getAvailableRefrigeratorZones
# maps tempSelZ3 -> MY_ZONE_1 and tempSelZ4 -> MY_ZONE_2).
_MY_ZONE_SETPOINTS: tuple[str, ...] = ("tempSelZ4", "tempSelZ3")
# Coordinator-held store for the latch (see HonMyZoneTempSensor).
_MY_ZONE_BIAS_STORE = "_my_zone_temp_bias"


def _my_zone_setpoint(appliance, key: str):
    """The writable setpoint that governs the drawer whose measure is `key`.

    Its own index first, so a fridge with two My Zones pairs Z3 with Z3 and Z4
    with Z4; then the other My Zone indices, because HFW7918ENMP exposes no
    writable tempSelZ3 at all and its Z3 drawer is written through tempSelZ4.
    Returns the parameter object, or None when the appliance exposes no My Zone
    setpoint (in which case nothing here can judge the reading).
    """
    own = f"tempSelZ{key[-1]}"
    for name in (own, *_MY_ZONE_SETPOINTS):
        found = find_settings_param(appliance, name)
        if found is not None:
            return found[1]
    return None


def _setpoint_bounds(param) -> tuple[float, float] | None:
    """(coldest, warmest) value the setpoint accepts, or None if it declares none.

    A range on both appliances of #75, but the app's own fixtures carry enum My
    Zone setpoints too (HTW7720ENMP: tempSelZ3 enumValues ["0", "2", "5"]), and an
    enum bounds the drawer just as well as a range does.

    The enum branch is entered on the duck-type, never on `param_range` returning
    None: a range whose bounds are inconsistent (max < min, step <= 0) is refused
    by param_range too, and reading `.values` off a RANGE materialises its whole
    grid -- on a malformed one, without end. Same rule as number._is_enum_param,
    and the same reason.

    Both bounds are the public ones, which a rule can widen at runtime
    (rules._apply_fixed moves `min` down or `max` up when a fixed value falls
    outside them). A colder floor only makes the caller judge less, and a warmer
    ceiling only loosens the half of the test that is not the one deciding a
    reading is impossible. The pristine schema values live in a private dict on
    the parameter, and are not worth reaching into for that.
    """
    bounds = param_range(param)
    if bounds is not None:
        return bounds[0], bounds[1]
    if all(hasattr(param, attr) for attr in ("min", "max", "step")):
        return None
    numeric: list[float] = []
    for raw in param_values(param):
        try:
            numeric.append(float(raw))
        except (TypeError, ValueError):
            continue
    return (min(numeric), max(numeric)) if numeric else None


# Oven (OV): state, cavity temperature, remaining time, meat probes.
_OVEN: tuple[HonSensorEntityDescription, ...] = (
    _g_enum("state", "machMode", MACHINE_MODE_MAP,
            translation_key="machine_mode", icon="mdi:stove"),
    _g_text("program_name", "programName", icon="mdi:format-list-bulleted"),
    _g_temp("temp_cavity", "temp"),
    _g_minutes("remaining_time", "remainingTimeMM"),
    _g_minutes("delay_time", "delayTime"),
    # prTime is the configured cook duration in SECONDS (range 1..86395), not
    # minutes; map it as a seconds duration so the magnitude is correct.
    HonSensorEntityDescription(
        key="program_duration",
        attr_key="prTime",
        icon="mdi:timer-outline",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        gated=True,
    ),
    _g_temp("probe_temp_1", "tempEmployedProbe1"),
    _g_temp("probe_temp_2", "tempEmployedProbe2"),
    # The temperature the probe cook is driven to. The app lists it among the oven
    # shadow keys (OV_PARAMS_ENUM, APP @1549034) and divides the probe reading by it
    # for the cook progress (tempEmployedProbe1 * 100 / tempSelEmployedProbe1,
    # @2271186-2271250). A setpoint, not a measurement: no state_class.
    HonSensorEntityDescription(
        key="probe_target_temp_1",
        attr_key="tempSelEmployedProbe1",
        icon="mdi:thermometer-probe",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        gated=True,
    ),
    _g_text("errors", "errors", icon="mdi:alert-circle-outline"),
)

# Dishwasher (DW): state, program, time, salt/rinse-aid levels,
# temperature, errors. The door is a binary sensor.
_DISHWASHER: tuple[HonSensorEntityDescription, ...] = (
    _g_enum("state", "machMode", MACHINE_MODE_MAP,
            translation_key="machine_mode", icon="mdi:dishwasher"),
    _g_text("program_name", "programName", icon="mdi:format-list-bulleted"),
    _g_minutes("remaining_time", "remainingTimeMM"),
    _g_minutes("delay_time", "delayTime"),
    _g_enum("salt_level", "saltStatus", DW_LEVEL_MAP, icon="mdi:shaker-outline"),
    _g_enum("rinse_aid_level", "rinseAidStatus", DW_LEVEL_MAP,
            icon="mdi:water-opacity"),
    _g_int("water_hardness", "waterHard", icon="mdi:water-opacity"),
    HonSensorEntityDescription(
        key="wash_temperature",
        # Dishwashers report the wash temperature under `temp` (live-confirmed on
        # real DW) on some models and `temperature` on others; gate/read both.
        attr_key="temp",
        attr_fallbacks=("temperature",),
        zero_is_missing=True,  # temp=0 is an idle placeholder -> fall back to temperature
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    ),
    _g_text("errors", "errors", icon="mdi:alert-circle-outline"),
    # Programme ratings, read off the programme catalogue (`catalog_ancillary`), off
    # by default as secondary readings.
    # ecoIndex: the eco level, 1 to 5 in half steps. The app reads its fixedValue
    # (getEcoIndexLevel, APP @1379367-1379404), maps the scheduled programme's to the
    # expected energy (getExpectedEnergyConsumptionDW, @4897909-4897925) and draws
    # five icons under DW.DETAIL_SCHEDULE.ECO_LEVEL (@4899313-4899334).
    HonSensorEntityDescription(
        key="eco_index",
        attr_key="ecoIndex",
        icon="mdi:leaf",
        gated=True,
        catalog_ancillary=True,
        entity_registry_enabled_default=False,
    ),
    # waterEfficiency: a 1 to 5 rating. The app reads the programme's fixedValue
    # (@1397294-1397304, Number() @1398772-1398787) and labels it
    # WASH.COMMONS.EFFICIENCY.MIN..MAX through ceil(value) - 1 (@2202505-2202508).
    HonSensorEntityDescription(
        key="water_efficiency",
        attr_key="waterEfficiency",
        icon="mdi:water-check",
        gated=True,
        catalog_ancillary=True,
        entity_registry_enabled_default=False,
    ),
    # waterSaving: the water saved against washing by hand, in percent. Declared by
    # the catalogue (fixedValue 78 on our XS6B0S3FSB fixture); the app's statistics
    # read it off a completed cycle instead, as parseInt(waterSaving) / 100
    # (getWaterEfficiencyValue, APP @4217159-4217185).
    HonSensorEntityDescription(
        key="water_saving",
        attr_key="waterSaving",
        icon="mdi:water-percent",
        native_unit_of_measurement="%",
        gated=True,
        catalog_ancillary=True,
        entity_registry_enabled_default=False,
    ),
)

# Wine cellar (WC): ambient + per-zone temperature + per-zone humidity. Zone 1
# actual temperature is reported under `temp` (live-confirmed on HWS42/HWS77).
# Light/presence are binary.
_WINE: tuple[HonSensorEntityDescription, ...] = (
    _g_enum("state", "machMode", MACHINE_MODE_MAP,
            translation_key="machine_mode", icon="mdi:thermometer-wine"),
    _g_text("program_name", "programName", icon="mdi:format-list-bulleted"),
    _g_temp("temp_ambient", "tempEnv"),
    _g_temp("temp_zone1", "temp"),
    _g_temp("temp_zone2", "tempZ2"),
    _g_humidity("humidity_zone1", "humidityZ1"),
    _g_humidity("humidity_zone2", "humidityZ2"),
    _g_minutes("remaining_time", "remainingTimeMM"),
    _g_text("errors", "errors", icon="mdi:alert-circle-outline"),
)

# The zone index every per-zone hob family is generated over. Six, not the four a
# HA2MTSJ68MC has: the app's own IH parameter list runs to Z6 and `_HOB_BINARY`
# has always generated six pan sensors, so the ceiling is the model's and the
# per-attribute gate decides how many actually exist on a given hob.
_HOB_ZONES = range(1, 7)

# Attributes the DERIVED per-zone remaining-time sensors read (hours and minutes,
# combined into one figure). Exported because `diagnostics._mapped_sets` cannot see
# an entity that has no description row, and without these names its coverage block
# reports twelve live readings as unmapped on every hob dump.
HOB_ZONE_TIME_ATTRS: frozenset[str] = frozenset(
    f"remainingTime{unit}Z{zone}" for zone in _HOB_ZONES for unit in ("HH", "MM")
)


# Induction hob (IH/HOB). Pan detection, zone power state, residual heat and
# errors are binary sensors; the remaining time per zone is derived from two
# attributes and so lives in its own class below.
#
# `temp_zone{N}` reads `sensorTempZ{N}` and is DELIBERATELY left alone. The hob of
# issue #84 does not publish those names -- it publishes `tempZ{N}`, which arrives
# below under the distinct key `plate_temp_zone{N}` -- but other models do publish
# them, and re-pointing an existing key at a different attribute would silently
# change what a shipped entity reports.
_HOB: tuple[HonSensorEntityDescription, ...] = (
    _g_temp("temp_zone1", "sensorTempZ1"),
    _g_temp("temp_zone2", "sensorTempZ2"),
    _g_temp("temp_zone3", "sensorTempZ3"),
    _g_temp("temp_zone4", "sensorTempZ4"),
    _g_temp("temp_zone5", "sensorTempZ5"),
    _g_temp("temp_zone6", "sensorTempZ6"),
    # The power LEVEL of each zone, 0..`model_attributes.power` (15 on the
    # reporting hob). No device_class and no unit: these are panel steps, not
    # watts, and POWER would make Home Assistant render "15 W" for a zone drawing
    # a couple of kilowatts.
    *(
        HonSensorEntityDescription(
            key=f"power_zone{zone}",
            attr_key=f"powerZ{zone}",
            icon="mdi:fire",
            state_class=SensorStateClass.MEASUREMENT,
            gated=True,
        )
        for zone in _HOB_ZONES
    ),
    # --- families this hob has never moved ------------------------------------
    # Present in the shadow, unchanged since 2022, and the device declares
    # `probe = 0`. `experimental` is the mechanism the platforms already have for
    # exactly this: deterministic, opt-in per config entry, and invisible to
    # anyone who has not asked for it. It is NOT a liveness heuristic on
    # `last_update`, which would be non-deterministic across restarts and would
    # also delete `temp_zone*` from hobs that report it.
    #
    # NO device_class, NO unit and NO state_class, unlike every other temperature
    # in this file. All three are CLAIMS: `device_class=TEMPERATURE` plus `°C`
    # tells Home Assistant the number is a temperature in Celsius, and
    # `state_class=MEASUREMENT` records it into long-term statistics under that
    # unit. On the one hob anyone has, `tempZ{N}` has not moved since 2022 and the
    # model declares `probe = "0"` -- no temperature probe at all -- so the whole
    # reading is an inference from a parameter NAME in the decompiled app. The
    # value is shipped raw, like every other experimental hob family, and a user
    # with the hardware can report what it turns out to be. Promoting it later is
    # additive; unpicking a year of statistics recorded in the wrong unit is not.
    *(
        HonSensorEntityDescription(
            key=f"plate_temp_zone{zone}",
            attr_key=f"tempZ{zone}",
            icon="mdi:thermometer",
            gated=True,
            experimental=True,
        )
        for zone in _HOB_ZONES
    ),
    # Program code and phase per zone, shipped RAW. The app does carry enums for
    # both, but the only hob we have has never reported anything other than 0, so
    # a rendered label would be a claim no observation supports -- and the one
    # program code this hob does report (212, a residue of the command-history
    # recovery) already proves the mapping is not the straightforward one it looks.
    *(
        _experimental_text(f"program_code_zone{zone}", f"prCodeZ{zone}")
        for zone in _HOB_ZONES
    ),
    *(
        _experimental_text(f"program_phase_zone{zone}", f"prPhaseZ{zone}")
        for zone in _HOB_ZONES
    ),
    # The hob-wide timer, in two halves as the device reports it. `timerMM` has
    # moved on the reporting device and `timerHH` never has, but they are one
    # reading and splitting their gating would ship half a clock.
    _experimental_text("timer_hh", "timerHH"),
    _experimental_text("timer_mm", "timerMM"),
)

# Hood (HO): fan speed, errors, cumulative work time. Light / filter alarm /
# running are binary sensors, and the SPEED is also a fan entity -- this read-only
# mirror predates it and stays for the entity_id its users already reference.
_HOOD: tuple[HonSensorEntityDescription, ...] = (
    HonSensorEntityDescription(
        key="fan_speed",
        attr_key="windSpeed",
        icon="mdi:fan",
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    ),
    # Same treatment the oven, dishwasher and wine cooler already give `errors`:
    # a raw code, not a number. `air_purifier.normalize_error` already folds every
    # healthy spelling the hood uses (0 and the app's "00") onto one value, so the
    # optional problem binary below reads correctly without a hood-specific map.
    _g_text("errors", "errors", icon="mdi:alert-circle-outline"),
    # No unit, no device_class, no state_class, and DIAGNOSTIC on purpose. The
    # hood reports 11147 on the device of issue #83 and the decompiled app never
    # reads the value at all, so whether it counts minutes of lifetime use (~186 h,
    # credible for a 2022 install) or seconds of the last session (~3.1 h, equally
    # credible) is unknown. A DURATION class would have to pick one, and a
    # state_class would start recording long-term statistics in the wrong unit.
    HonSensorEntityDescription(
        key="last_work_time",
        attr_key="lastWorkTime",
        icon="mdi:timer-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        gated=True,
    ),
)

# Coffee machine / kettle (KT): instantaneous power + cycle counters.
_COFFEE: tuple[HonSensorEntityDescription, ...] = (
    HonSensorEntityDescription(
        key="current_power",
        attr_key="currentPower",
        native_unit_of_measurement="W",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    ),
    HonSensorEntityDescription(
        key="descaling_cycles",
        attr_key="descalingCycleCounter",
        icon="mdi:counter",
        gated=True,
    ),
    HonSensorEntityDescription(
        key="lifetime_cycles",
        attr_key="lifetimeCycleCounter",
        icon="mdi:counter",
        state_class=SensorStateClass.TOTAL_INCREASING,
        gated=True,
    ),
)

# Water heater (WH): water/inlet/outlet temperatures, power, available
# volume, time to target, phase. Light/lock are binary sensors.
_WATER_HEATER: tuple[HonSensorEntityDescription, ...] = (
    _g_temp("water_temp", "temp"),
    _g_temp("temp_inlet", "tempIn"),
    _g_temp("temp_outlet", "tempOut"),
    HonSensorEntityDescription(
        key="power",
        attr_key="power",
        native_unit_of_measurement="W",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    ),
    HonSensorEntityDescription(
        key="water_volume",
        attr_key="waterVolume",
        icon="mdi:water",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    ),
    _g_minutes("heating_remaining", "remainingTimeMMHeating"),
    _g_enum("program_phase", "prPhase", WH_PHASE_MAP,
            translation_key="heater_phase", icon="mdi:water-boiler"),
)

# Heat-pump water heater (HW, the app's HPWH; issue #113). Read-only: the write side
# waits for a send that carries only the changed keys, as the app's does (hpwh.py).
# The state is derived from several attributes, so it is a class of its own
# (HonHeatPumpStateSensor), created in async_setup_entry.
_HEAT_PUMP_WATER_HEATER: tuple[HonSensorEntityDescription, ...] = (
    _g_temp("water_temp", "temp"),
    _g_temp("target_temp", "tempSel"),
    HonSensorEntityDescription(
        key="hot_water_available",
        attr_key="remainingWaterLevel",
        icon="mdi:water-percent",
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=water_level_percent,
        gated=True,
    ),
    # Not `_g_enum`: its shared value_fn reads 1.0 as "1.0", and this mode has to go
    # through `hpwh.code` like every other HW reading.
    HonSensorEntityDescription(
        key="heat_pump_mode",
        attr_key="machMode",
        icon="mdi:water-boiler",
        device_class=SensorDeviceClass.ENUM,
        options=sorted(set(HPWH_MODE_MAP.values())),
        value_fn=mode_key,
        gated=True,
    ),
    # The raw code: the app has no table for it and asks the cloud for the text
    # (`ApplianceHelp`, apk2 decomp.txt:2325610-2325717).
    HonSensorEntityDescription(
        key="errors",
        attr_key="errors",
        attr_fallbacks=("error",),
        icon="mdi:alert-circle-outline",
        value_fn=_as_text,
        entity_category=EntityCategory.DIAGNOSTIC,
        gated=True,
    ),
    # The anti-legionella start time is the `time` entity of time.py (block 5).
)

# Its energy (#115): key, whether it is a consumption (the ENERGY device class, the
# one the Energy dashboard takes) rather than the heat produced, and whether it is
# enabled by default. The series each key adds up are `hpwh.HPWH_ENERGY_COUNTERS`.
# Counters, not readings: each needs its own past, which no description row can
# hold, so they are HonHeatPumpEnergySensor, created in async_setup_entry. The app
# never shows the compressor or the element alone, only their sum (doc 5 section 3), so
# those two ship disabled.
_HPWH_ENERGY: tuple[tuple[str, bool, bool], ...] = (
    ("total_energy", True, True),
    ("compressor_energy", True, False),
    ("heater_energy", True, False),
    ("heat_produced", False, True),
)


def _aw_water(key: str, attr: str, state_class=None) -> HonSensorEntityDescription:
    return HonSensorEntityDescription(
        key=key,
        attr_key=attr,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=state_class,
        value_fn=water_temperature,
        gated=True,
    )


# Air-to-water heat pump (AW, the app's ATW; issue #158). Read-only. `tempZ1` is the
# temperature of the zone's WATER (read at apk2 decomp.txt:4600862, titled
# CURRENT_WATER_TEMP @4603038), not of the room, so it does not reuse `temp_zone1`. The
# two targets are settings, not measurements: no state class.
_AIR_TO_WATER: tuple[HonSensorEntityDescription, ...] = (
    _aw_water("zone1_water_temp", "tempZ1", SensorStateClass.MEASUREMENT),
    _aw_water("zone1_water_target", "tempSelZ1"),
    _aw_water("dhw_temp", "tempDhw", SensorStateClass.MEASUREMENT),
    _aw_water("dhw_target_temp", "tempSelDhw"),
    _g_temp("temp_outdoor", "tempOutdoor"),
    HonSensorEntityDescription(
        key="air_to_water_mode",
        attr_key="machMode",
        icon="mdi:heat-pump-outline",
        device_class=SensorDeviceClass.ENUM,
        options=sorted(set(AW_MODES.values())),
        value_fn=aw_mode_key,
        gated=True,
    ),
    HonSensorEntityDescription(
        key="air_to_water_operation",
        attr_key="workingMode",
        icon="mdi:heat-pump",
        device_class=SensorDeviceClass.ENUM,
        options=sorted(set(AW_OPERATIONS.values())),
        value_fn=aw_operation_key,
        gated=True,
    ),
    # The raw code: the app has no table for an AW and reads the text from the cloud's
    # error log (`OutdoorError`, decomp.txt:2666258).
    HonSensorEntityDescription(
        key="errors",
        attr_key="errors",
        icon="mdi:alert-circle-outline",
        value_fn=aw_error_code,
        entity_category=EntityCategory.DIAGNOSTIC,
        gated=True,
    ),
)

# Robot vacuum (RVC): battery, state, time, power, areas, errors.
_VACUUM: tuple[HonSensorEntityDescription, ...] = (
    HonSensorEntityDescription(
        key="battery",
        attr_key="batteryStatus",
        native_unit_of_measurement="%",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    ),
    _g_enum("state", "prPhase", RVC_STATE_MAP,
            translation_key="vacuum_state", icon="mdi:robot-vacuum"),
    _g_minutes("remaining_time", "remainingTimeMM"),
    _g_enum("power_mode", "power", RVC_POWER_MAP, icon="mdi:fan"),
    HonSensorEntityDescription(
        key="last_work_area",
        attr_key="lastWorkArea",
        icon="mdi:ruler-square",
        native_unit_of_measurement="m²",
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
    ),
    HonSensorEntityDescription(
        key="total_work_area",
        attr_key="totalWorkArea",
        icon="mdi:ruler-square",
        native_unit_of_measurement="m²",
        state_class=SensorStateClass.TOTAL_INCREASING,
        gated=True,
    ),
    _g_text("errors", "errors", icon="mdi:alert-circle-outline"),
)

# --- Air purifier (AP) -------------------------------------------------------
# Capability-gated like Tier 2, but AP is a WRITABLE type (see fan/light/switch/
# select). This table is the read-only half.
#
# `requires_power=True` marks the live-telemetry readings: at power-off the device
# publishes zero sentinels for temperature/humidity/PM and retains stale VOC /
# air-quality / wind values, so those entities hide instead of presenting a
# sentinel as a measurement. Filter, work-time, error and raw diagnostic readings
# stay available while off.
#
# VOC, air quality, wind speed, CO and pollen are small LEVEL indexes in the
# official app, not concentrations and not a 0-500 AQI, so they stay bare integers
# (class-less AND unit-less), matching the AC air-quality convention above.
_AIR_PURIFIER: tuple[HonSensorEntityDescription, ...] = (
    HonSensorEntityDescription(
        key="temp_indoor",
        attr_key="temp",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
        requires_power=True,
    ),
    HonSensorEntityDescription(
        key="humidity_indoor",
        attr_key=AC_ATTR_HUMIDITY_INDOOR,
        native_unit_of_measurement="%",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
        requires_power=True,
    ),
    HonSensorEntityDescription(
        key="pm25",
        attr_key=AC_ATTR_PM25,
        native_unit_of_measurement="µg/m³",
        device_class=SensorDeviceClass.PM25,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
        requires_power=True,
    ),
    HonSensorEntityDescription(
        key="pm10",
        attr_key="pm10ValueIndoor",
        native_unit_of_measurement="µg/m³",
        device_class=SensorDeviceClass.PM10,
        state_class=SensorStateClass.MEASUREMENT,
        gated=True,
        requires_power=True,
    ),
    HonSensorEntityDescription(
        key="voc", attr_key="vocValueIndoor", icon="mdi:molecule",
        gated=True, requires_power=True,
    ),
    HonSensorEntityDescription(
        key="air_quality", attr_key="airQuality", icon="mdi:air-filter",
        gated=True, requires_power=True,
    ),
    HonSensorEntityDescription(
        key="fan_speed", attr_key="windSpeed", icon="mdi:fan",
        gated=True, requires_power=True,
    ),
    # Raw filter values are CONSUMED percentages; the entities report what is
    # left. `%` + measurement + no device class on purpose: a BATTERY class here
    # would let Home Assistant treat a dirty filter as a low battery.
    HonSensorEntityDescription(
        key="filter_life",
        attr_key="mainFilterStatus",
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:air-filter",
        value_fn=filter_remaining,
        gated=True,
    ),
    HonSensorEntityDescription(
        key="filter_cleaning",
        attr_key="preFilterStatus",
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:air-filter",
        value_fn=filter_remaining,
        gated=True,
    ),
    # Minute counter that only grows; it may flush accumulated minutes at
    # power-off, which TOTAL_INCREASING already tolerates.
    HonSensorEntityDescription(
        key="total_work_time",
        attr_key="totalWorkTime",
        icon="mdi:timer-outline",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        gated=True,
    ),
    HonSensorEntityDescription(
        key="errors",
        attr_key="errors",
        icon="mdi:alert-circle-outline",
        value_fn=normalize_error,
        gated=True,
    ),
    HonSensorEntityDescription(
        key="co", attr_key="coLevel", icon="mdi:molecule", gated=True,
    ),
    # Read-only diagnostic state. The observed devices declare no allergen mode,
    # so this drives no control (see air_purifier.AP_WRITABLE_MODES).
    HonSensorEntityDescription(
        key="pollen_level", attr_key="pollenLevel", icon="mdi:flower", gated=True,
    ),
    # EXPERIMENTAL. The named label for the same ordinal the `air_quality` sensor
    # reports raw. Only one value of the scale has been observed together with its
    # label, so every other reading leaves the entity unavailable instead of
    # publishing a guess next to the raw number that is already correct.
    HonSensorEntityDescription(
        key="air_quality_label",
        attr_key="airQuality",
        icon="mdi:air-filter",
        device_class=SensorDeviceClass.ENUM,
        options=sorted(set(AP_AIR_QUALITY_LABELS.values())),
        value_fn=air_quality_label,
        gated=True,
        requires_power=True,
        experimental=True,
        unavailable_when_unmapped=True,
    ),
)

def _by_key(
    rows: tuple[HonSensorEntityDescription, ...], key: str
) -> HonSensorEntityDescription:
    return next(row for row in rows if row.key == key)


def _lc_row(
    base: HonSensorEntityDescription, unit: str | None, attr_key: str, **changes
) -> HonSensorEntityDescription:
    """A Laundry Centre row: the washer/dryer description, re-pointed at the LC key.

    Everything but the attribute, the unit and the gate stays the existing row's, so
    the translation key, the classes and the ENUM options are the WM / TD ones (#124).
    """
    return replace(base, unit=unit, attr_key=attr_key, gated=True, **changes)


# Laundry Centre (LC, #124): one MAC carrying a washer and a dryer, read-only. The unit
# rows sit on the unit's child device; the two energy totals are the machine's and stay
# on the LC. Every row is created only where the shadow carries its key.
_LC: tuple[HonSensorEntityDescription, ...] = (
    _lc_row(_by_key(_WASH_CONSUMPTION, "total_energy"), None, "totalElectricityUsed"),
    _lc_row(_by_key(_WASH_CONSUMPTION, "current_energy"), None, "currentElectricityUsed"),
    _lc_row(_STATE, "WM", "WMmachMode"),
    # The hour half is a fallback for the creation gate only, so a unit reporting just
    # the hours still gets its remaining time: the class itself reads both halves.
    _lc_row(_REMAINING, "WM", "WMremainingTimeMM", attr_fallbacks=("WMremainingTimeHH",)),
    _lc_row(_PROGRAM_NAME, "WM", "WMprogramName"),
    _lc_row(_PHASE_WASH, "WM", "WMprPhase", value_fn=lc_wash_phase),
    # Raw, as before: the app decodes only the `errors` key itself (@1529284-1529300,
    # @3398700-3398775), never the unit-prefixed ones of a Laundry Centre.
    _lc_row(_ERRORS, "WM", "WMerrors", value_fn=_as_text),
    _lc_row(_by_key(_WASH_CONSUMPTION, "total_washes"), "WM", "WMtotalWashCycle"),
    _lc_row(_by_key(_WASH_CONSUMPTION, "total_water"), "WM", "WMtotalWaterUsed"),
    _lc_row(_by_key(_WASH_CONSUMPTION, "current_water"), "WM", "WMcurrentWaterUsed"),
    _lc_row(_by_key(_WASH_DOSE, "current_wash_cycle"), "WM", "WMcurrentWashCycle"),
    # Unprefixed on the shadow: the dosing system belongs to the machine's washer.
    _lc_row(_by_key(_WASH_DOSE, "detergent_level"), "WM", "detergentPercent"),
    _lc_row(_by_key(_WASH_DOSE, "detergent_weight"), "WM", "haier_DetergentWeight"),
    _lc_row(_by_key(_WASH_DOSE, "softener_weight"), "WM", "haier_SoftenerWeight"),
    _lc_row(_STATE, "TD", "TDmachMode"),
    _lc_row(_REMAINING, "TD", "TDremainingTimeMM", attr_fallbacks=("TDremainingTimeHH",)),
    _lc_row(_PROGRAM_NAME, "TD", "TDprogramName"),
    _lc_row(_PHASE_DRY, "TD", "TDprPhase", value_fn=lc_dry_phase),
    _lc_row(_ERRORS, "TD", "TDerrors", value_fn=_as_text),
    # Neutral name on purpose: whether this is the time left or the set duration is not
    # known (117 on the dump, during the anti-crease); the app never reads it.
    HonSensorEntityDescription(
        key="anti_crease_time",
        attr_key="TDantiCreaseTime",
        unit="TD",
        gated=True,
        icon="mdi:tshirt-crew",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
    ),
)

SENSORS: dict[str, tuple[HonSensorEntityDescription, ...]] = {
    APPLIANCE_AC: _AC,
    APPLIANCE_AP: _AIR_PURIFIER,
    APPLIANCE_WM: _WASHER,
    APPLIANCE_WD: _WASHER_DRYER,
    APPLIANCE_TD: _DRYER,
    # Tier 2 (read-only, capability-gated). FR/FRE reuse the fridge set, HOB
    # reuses the hob set (alias codes for the same device).
    APPLIANCE_REF: _COOLING,
    APPLIANCE_FR: _COOLING,
    APPLIANCE_FRE: _COOLING,
    APPLIANCE_OV: _OVEN,
    APPLIANCE_DW: _DISHWASHER,
    APPLIANCE_WC: _WINE,
    APPLIANCE_IH: _HOB,
    APPLIANCE_HOB: _HOB,
    APPLIANCE_HO: _HOOD,
    APPLIANCE_KT: _COFFEE,
    APPLIANCE_WH: _WATER_HEATER,
    APPLIANCE_HW: _HEAT_PUMP_WATER_HEATER,
    APPLIANCE_AW: _AIR_TO_WATER,
    APPLIANCE_RVC: _VACUUM,
    APPLIANCE_LC: _LC,
}


# `_model_zones` now lives in `ref_programs.model_zones`, imported above under its old
# name. It moved because `select.my_zone_mode` gates on the same catalogue field, and
# two copies of that rule could disagree about which drawers a fridge has (#93).


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Create the sensors based on the type of each appliance."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    coordinator = entry_data["coordinator"]
    entities: list[SensorEntity] = []
    data_map = coordinator_data_map(coordinator)
    experimental = bool(entry.options.get(CONF_ENABLE_EXPERIMENTAL, False))
    for appliance_id, data in data_map.items():
        app_type = data.get("type", "")
        attributes = data.get("attributes", {})
        attributes = attributes if isinstance(attributes, dict) else {}
        descriptions = SENSORS.get(app_type, ())
        created: list[str] = []
        # Resolved once per appliance, and only when a description actually asks for it:
        # every type but the fridge has no `requires_zone` row at all.
        zones: frozenset[str] | None = None
        # Per APPLIANCE, never per description row: the same reading is a duplicate on a
        # fridge whose catalogue carries drawer programs and the only thing to watch on
        # one whose does not. Answered where the row is gated, used where it is built.
        my_zone_hidden = False
        for description in descriptions:
            # Inferred from incomplete evidence: absent unless explicitly enabled.
            if description.experimental and not experimental:
                continue
            # Model-catalogue gate, on top of the shadow one below: the compartment has
            # to be declared by the MODEL, not merely hinted at by a parameter value.
            if description.requires_zone is not None:
                if zones is None:
                    zones = _model_zones(data.get("appliance"))
                if description.requires_zone not in zones:
                    continue
                # The drawer's mode became WRITABLE where its programs exist (#93), so
                # on those fridges `select.my_zone_mode` reports the same register. The
                # reading is still BUILT there -- it is hidden, exactly like the four
                # flag readings the mode switches duplicate (`binary_sensor`, same
                # issue). 5.21.0 suppressed and then purged it instead, which was the
                # one place this repo answered the question with a deletion, and it
                # costs the two things this class can say and a select cannot: the
                # static table's `chiller` / `cool_drink` / `cheese`, i.e. the modes set
                # from the fridge's own panel, for which the select must report unknown.
                if description.key == MY_ZONE_MODE_KEY:
                    my_zone_hidden = bool(my_zone_codes(data.get("appliance")))
            # Capability-gating (Tier 2 only): skip the sensors whose attribute
            # is not exposed by the device. The historic types (gated=False) stay
            # always created, as before.
            if description.catalog_ancillary:
                # Gated on the catalogue instead of the shadow: the app reads these
                # off a programme's `ancillaryParameters`.
                if not catalog_declares_ancillary(data.get("appliance"), description.attr_key):
                    continue
            elif (
                description.gated
                and description.attr_key not in attributes
                and not any(k in attributes for k in description.attr_fallbacks)
            ):
                continue
            if description.unit is not None and description.key == PROGRAM_NAME_KEY:
                # A Laundry Centre unit's name is an engine slug in the LC namespace
                # scheme, which only the LC remap can turn into a label (#124).
                entity_class = HonLcProgramNameSensor
            elif description.unit is not None and description.key == "remaining_time":
                # The LC reports the time as an hour half and a minute half (#124).
                entity_class = HonLcRemainingTimeSensor
            elif description.unit is not None:
                entity_class = HonSensor
            elif description.key == PROGRAM_NAME_KEY:
                # Needs the appliance type + the coordinator's catalog to resolve the
                # i18n key, neither of which a value_fn can see (#71).
                entity_class = HonProgramNameSensor
            elif app_type in _COOLING_TYPES and description.key == MY_ZONE_MODE_KEY:
                # Resolving the drawer's mode needs the appliance's own program
                # catalogue, which a value_fn cannot see -- it only ever gets the
                # number (#93, same reason as the two classes below).
                entity_class = HonMyZoneModeSensor
            elif app_type in _COOLING_TYPES and description.key in MY_ZONE_TEMP_KEYS:
                # The drawer's measure can arrive with a constant cloud bias, and
                # spotting it needs the appliance's write command -- a value_fn only
                # ever sees the number itself (#75).
                entity_class = HonMyZoneTempSensor
            elif description is _PHASE_WASH:
                # The table depends on the model's platform, which a value_fn cannot
                # see (#112).
                entity_class = HonWashPhaseSensor
            elif description is _ERRORS:
                # Every code of the register, which a value_fn cannot publish.
                entity_class = HonErrorsSensor
            elif description is _DELAY and app_type in (APPLIANCE_WM, APPLIANCE_WD):
                # A model that counts the delay to the end of the cycle needs the
                # programme's duration and the start history (#131).
                entity_class = HonWashDelaySensor
            elif description.catalog_ancillary:
                # The programme's value needs the appliance's catalogue and the
                # selection store, which a value_fn cannot see.
                entity_class = HonProgrammeAncillarySensor
            elif app_type == APPLIANCE_AP:
                entity_class = HonAirPurifierSensor
            elif app_type == APPLIANCE_AC and description.key == AC_POWER_KEY:
                # Rate-limited, which needs the last published value: a value_fn
                # only ever sees the number (#147).
                entity_class = HonAcPowerSensor
            else:
                entity_class = HonSensor
            if entity_class is HonMyZoneModeSensor:
                entities.append(
                    entity_class(
                        coordinator, appliance_id, description, hidden=my_zone_hidden
                    )
                )
            else:
                entities.append(entity_class(coordinator, appliance_id, description))
            created.append(description.key)
        # Derived sensors combine MULTIPLE attributes, so they cannot be a
        # description-table row (those read a single attr_key). Mean water per
        # cycle: WM/WD only (the dryer has no water), gated on both source attrs.
        if (
            app_type in (APPLIANCE_WM, APPLIANCE_WD)
            and "totalWaterUsed" in attributes
            and "totalWashCycle" in attributes
        ):
            entities.append(HonMeanWaterConsumption(coordinator, appliance_id))
            created.append("mean_water_consumption")
        # Per-zone remaining cooking time: the hob reports it as an hour half and
        # a minute half, and neither alone is a duration anyone can read. Gated on
        # BOTH halves, per zone, so a hob reporting three zones gets three.
        if app_type in (APPLIANCE_IH, APPLIANCE_HOB):
            for zone in _HOB_ZONES:
                hours, minutes = f"remainingTimeHHZ{zone}", f"remainingTimeMMZ{zone}"
                if hours not in attributes or minutes not in attributes:
                    continue
                entities.append(
                    HonHobZoneRemainingTime(coordinator, appliance_id, zone)
                )
                created.append(f"remaining_time_zone{zone}")
        # Heat-pump water heater state: the app derives it from power, mode,
        # temperatures, sterilization, errors and the eco windows together (#113).
        # Gated on the two attributes every branch of the derivation reads.
        if (
            app_type == APPLIANCE_HW
            and "onOffStatus" in attributes
            and "machMode" in attributes
        ):
            entities.append(HonHeatPumpStateSensor(coordinator, appliance_id))
            created.append(HonHeatPumpStateSensor.KEY)
        # Its eco window: the same window search, over the windows of both groups.
        # Gated on the two attributes that decide which group counts.
        if (
            app_type == APPLIANCE_HW
            and "offPeakPeriodScheme" in attributes
            and "opp1EcoDays" in attributes
        ):
            entities.append(HonHeatPumpEcoWindowSensor(coordinator, appliance_id))
            created.append(HonHeatPumpEcoWindowSensor.KEY)
        # Its energy counters, each only where the shadow carries every series it
        # adds up. Plain readings like the others above, not behind the
        # experimental option.
        if app_type == APPLIANCE_HW:
            for key, consumption, enabled in _HPWH_ENERGY:
                if all(name in attributes for name in HPWH_ENERGY_COUNTERS[key]):
                    entities.append(
                        HonHeatPumpEnergySensor(
                            coordinator,
                            appliance_id,
                            key,
                            consumption=consumption,
                            enabled=enabled,
                        )
                    )
                    created.append(key)
        _LOGGER.debug(
            "Sensor debug: '%s' (type=%s, id=%s) -> %d/%d sensors %s",
            data.get("name", "Haier"),
            app_type,
            redact_id(appliance_id),
            len(created),
            len(descriptions),
            created,
        )
    # Account-level diagnostic sensors (one set per config entry).
    sw_version = entry_data.get("integration_version")
    entities.extend(
        [
            HonDebugStatusSensor(entry, sw_version),
            HonLogLevelSensor(
                entry,
                sw_version,
                logger_name="custom_components.addhon",
                translation_key="integration_log_level",
            ),
            HonLogLevelSensor(
                entry,
                sw_version,
                logger_name="custom_components.addhon.client.transport.mqtt",
                translation_key="mqtt_log_level",
            ),
            HonAppliancesCountSensor(coordinator, entry, sw_version),
            HonLastRefreshSensor(coordinator, entry, sw_version),
        ]
    )
    async_add_entities(entities)


def _is_zeroish(value) -> bool:
    """True for a placeholder zero/empty value (so a zero_is_missing fallback chain
    keeps looking). Handles ints, floats and numeric strings ('0', '0.0')."""
    if value == "":
        return True
    try:
        return float(value) == 0.0
    except (TypeError, ValueError):
        return False


class HonSensor(HonBaseEntity, SensorEntity):
    """Haier hOn sensor driven by HonSensorEntityDescription."""

    entity_description: HonSensorEntityDescription

    def __init__(
        self,
        coordinator,
        appliance_id: str,
        description: HonSensorEntityDescription,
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

    @property
    def native_value(self):
        skip_zero = self.entity_description.zero_is_missing
        raw = None
        if self.entity_description.cycle_option:
            cycle = cycle_option_raw(self._appliance_data, self.entity_description.attr_key)
            # A cycle code the description does not map would show unknown where the
            # shadow has a value: it is used only when it renders.
            value_fn = self.entity_description.value_fn
            if cycle is not None and (value_fn is None or value_fn(cycle) is not None):
                raw = cycle
        if raw is None:
            raw = self._get_attr(self.entity_description.attr_key)
        for fallback in self.entity_description.attr_fallbacks:
            if raw is not None and not (skip_zero and _is_zeroish(raw)):
                break
            raw = self._get_attr(fallback)
        value_fn = self.entity_description.value_fn
        if value_fn is not None:
            return value_fn(raw)
        if raw is None:
            return None
        try:
            return float(raw)
        except (ValueError, TypeError):
            return None


class HonProgrammeAncillarySensor(HonSensor):
    """A value of the programme catalogue, as the app shows it for a programme.

    Read off the programme under way, else the one selected in Home Assistant
    (`program_options.programme_ancillary_raw`), never off the shadow.
    """

    @property
    def native_value(self):
        raw = programme_ancillary_raw(
            self._appliance,
            self.entity_description.attr_key,
            self._get_attr("machMode"),
            self._coordinator_store(PROGRAM_PENDING_STORE).get(self._appliance_id),
        )
        if raw is None:
            return None
        try:
            return float(raw)
        except (ValueError, TypeError):
            return None


class HonProgramNameSensor(HonSensor):
    """Program-name sensor that resolves the hOn i18n key to a readable label (#71).

    The `programName` attribute is a slug derived from the startProgram category
    (`PROGRAMS.WM_WD.HQD_AUTOCLEAN` -> `hqd_autoclean`), i.e. an i18n key, so the base
    sensor could only ever render it verbatim. The translation cannot be done by a
    plain `value_fn`: that receives the raw value alone, while resolving a key needs the
    appliance TYPE (it selects the catalog namespace) and the coordinator (it holds the
    catalog). Hence a subclass rather than a new description field.

    Falls back to the description's own `value_fn` output whenever the key is not
    translatable -- no catalog, an unmapped type, a favourite's user-given name -- so
    this can only ever improve the displayed text, never blank it.
    """

    @property
    def native_value(self):
        raw = super().native_value
        if not isinstance(raw, str):
            return raw
        label = for_coordinator(self.coordinator).label(
            self._appliance_data.get("type"), raw
        )
        return label or raw


class HonLcProgramNameSensor(HonSensor):
    """Program name of a Laundry Centre unit, through the app's LC remap (#124).

    `WMprogramName` / `TDprogramName` are slugs such as `hqd_wm_smart`, which the catalog
    knows as `HQD_SMART` under the washer (or dryer) namespace; `lc_label_target` is the
    app's `remapProgramTitleLc`. Falls back to the raw slug, like the single-unit sensor.
    """

    @property
    def native_value(self):
        raw = super().native_value
        if not isinstance(raw, str):
            return raw
        label = for_coordinator(self.coordinator).label(*lc_label_target(raw))
        return label or raw


class HonLcRemainingTimeSensor(HonSensor):
    """Remaining minutes of a Laundry Centre unit: an hour half plus a minute half (#124).

    A missing half counts as zero; with both missing, or either present but not a
    finite number, there is no duration to report.
    """

    @property
    def native_value(self):
        raw = (
            self._get_attr(f"{self._unit}remainingTimeHH"),
            self._get_attr(self.entity_description.attr_key),
        )
        if all(half is None for half in raw):
            return None
        try:
            hours, minutes = (0.0 if half is None else float(half) for half in raw)
        except (TypeError, ValueError, OverflowError):
            return None
        total = hours * 60 + minutes
        return total if math.isfinite(total) else None


class HonWashPhaseSensor(HonSensor):
    """Washer / washer-dryer phase, read off the table of the model's platform (#112).

    The app picks `prPhaseToWashingPhaseSuperDrum` on the HQD platform and the standard
    table elsewhere (`getAppliancePhaseFromParameters`, apk2 decomp.txt:1361041), and the
    platform is a model attribute (`applianceModel.attributes.platform`), which the
    description's `value_fn` never sees -- it only gets the number.
    """

    @property
    def _hqd(self) -> bool:
        attributes = getattr(self._appliance, "model_attributes", None)
        if not isinstance(attributes, dict):
            return False
        return str(attributes.get("platform") or "").strip().upper() == "HQD"

    @property
    def native_value(self):
        return wash_phase(self._get_attr(self.entity_description.attr_key), self._hqd)


# Coordinator store holding the troubleshooting texts, keyed by
# (appliance id, error code, language). Shared by the entities of one entry.
_TROUBLESHOOTING_STORE = "troubleshooting_texts"


class HonErrorsSensor(HonSensor):
    """The washer / washer-dryer / dryer fault register, decoded as the app decodes it.

    The state is the code the app shows (`error_state`); the `codes` attribute holds
    every code the register carries, lowest bit first, and is empty with no fault.

    For a fault, the `title` and `steps` attributes carry the cloud's text for that
    code, as the app shows it (`config/v1/troubleshooting`, see
    appliance_errors.troubleshooting_params). It is asked for only when the code
    CHANGES to a fault, or Home Assistant's language changes, in a background task,
    and kept per (appliance, code, language): the minute poll never waits for it and
    never repeats it. A failed request is asked once more on the next poll; an empty
    answer means no text. Both are logged at DEBUG.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # The (appliance, code, language) last asked for, None with no fault.
        self._seen_key: tuple[str, str, str] | None = None
        self._fetching: set[tuple[str, str, str]] = set()

    @property
    def _raw_errors(self):
        return self._get_attr(self.entity_description.attr_key)

    @property
    def _fault_code(self) -> str | None:
        raw = self._raw_errors
        if is_no_error(raw):
            return None
        return error_state(raw)

    @property
    def _language(self) -> str:
        # The language Home Assistant is set to, as for the program labels.
        config = getattr(self.hass, "config", None)
        return str(getattr(config, "language", None) or "en").split("-")[0]

    def _text_key(self, code: str) -> tuple[str, str, str]:
        return (self._appliance_id, code, self._language)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        attributes: dict[str, object] = {"codes": error_codes(self._raw_errors)}
        code = self._fault_code
        if code is not None:
            text = self._coordinator_store(_TROUBLESHOOTING_STORE).get(self._text_key(code))
            if isinstance(text, dict):
                attributes.update(text)
        return attributes

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._request_text_on_change()

    def _handle_coordinator_update(self) -> None:
        self._request_text_on_change()
        super()._handle_coordinator_update()

    def _request_text_on_change(self) -> None:
        code = self._fault_code
        # The language is part of the key: a fault still active when Home Assistant
        # changes language is asked for again, in the new one.
        key = None if code is None or self.hass is None else self._text_key(code)
        if key == self._seen_key:
            return
        self._seen_key = key
        if key is None:
            return
        if key in self._coordinator_store(_TROUBLESHOOTING_STORE) or key in self._fetching:
            return
        self._fetching.add(key)
        self.hass.async_create_background_task(
            self._async_fetch_text(key), name=f"addhon troubleshooting {code}"
        )

    async def _async_fetch_text(self, key: tuple[str, str, str]) -> None:
        _appliance_id, code, language = key
        try:
            fetch = getattr(self._hon_client, "troubleshooting_sync", None)
            if not callable(fetch):
                return
            params = troubleshooting_params(
                self._appliance, code, language, self._attributes
            )
            payload = await self.hass.async_add_executor_job(fetch, params)
        except Exception as error:  # noqa: BLE001 - no text is the only consequence
            _LOGGER.debug(
                "Troubleshooting text for error %s on %s not available: %s",
                code,
                redact_id(self._appliance_id),
                type(error).__name__,
            )
            if self._seen_key == key:
                self._seen_key = None  # the next poll asks once more
            return
        finally:
            self._fetching.discard(key)
        text = troubleshooting_text(payload)
        if text is None:
            _LOGGER.debug(
                "Troubleshooting text for error %s on %s: empty answer",
                code,
                redact_id(self._appliance_id),
            )
            return
        self._coordinator_store(_TROUBLESHOOTING_STORE)[key] = text
        self.async_write_ha_state()


class HonWashDelaySensor(HonSensor):
    """Washer / washer-dryer start delay; minutes to the start where the delay ends (#131).

    A model with `delayType: end` on HQD (`hqd_duration.delay_counts_to_end`) neither
    publishes `delayTime` in its shadow nor counts it to the start: its `remainingTimeMM`
    runs to the END of the cycle. The app's dashboard puts the start at that end minus
    the programme's duration (`HQDSchedule`, apk2 decomp.txt:2586120), while the phase
    is SCHEDULED and `delayStatus` is above 0. Decisions of 2026-10-16: the duration of
    the newest `/history` start with the shadow's `prCode` (D1, D5), 0 when nothing
    waits (D3), whole minutes rounded half up (H5), unknown when the duration is not
    known. Every other model reads `delayTime`, as before.
    """

    @property
    def native_value(self):
        if not delay_counts_to_end(self._appliance):
            return super().native_value
        delay_status = _finite(self._get_attr(WM_ATTR_DELAY_STATUS))
        if (
            wash_phase(self._get_attr(WM_ATTR_PROGRAM_PHASE), True) != "scheduled"
            or delay_status is None
            or delay_status <= 0
        ):
            return 0
        remaining = _finite(self._get_attr(WM_ATTR_REMAINING))
        if remaining is None:
            return None
        duration = started_programme_duration(
            self._appliance, self._get_attr(WM_ATTR_PROGRAM)
        )
        if duration is None:
            return None
        return max(0, math.floor(remaining - duration + 0.5))


def _finite(raw) -> float | None:
    """`raw` as a finite number, None when absent or unreadable."""
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


class HonAcPowerSensor(HonSensor):
    """Power an air conditioner draws, published at most every 30 seconds (#147).

    `acInput` arrives over MQTT about every 2 s while the unit runs, moving by a
    few watts each time (394-403 over 18 s in the #126 log). Every push already
    refreshes all the entities, so following it would be one state change and one
    recorder row per message. The reading is held instead: a new figure replaces
    the published one only once `AC_POWER_MIN_INTERVAL` has passed since that one
    went out. The last figure of a run is not lost to the hold -- when the pushes
    stop, the 60 s poll reads the entity again after the window has closed.

    A reading that cannot be interpreted -- not a number, NaN, an infinity -- is
    never held back, and neither is the first one after it: unknown is shown at
    once, not papered over with an old number.
    """

    _published: float | None = None
    _published_at: float | None = None

    @staticmethod
    def _monotonic() -> float:
        # Looked up at call time so a test can drive the clock.
        return time.monotonic()

    @property
    def native_value(self):
        # NaN and the infinities are floats to Python and a reading to no one: they
        # are unknown, like a value that is not a number at all.
        value = _finite(super().native_value)
        if value is None:
            self._published = self._published_at = None
            return None
        now = self._monotonic()
        if (
            self._published is not None
            and self._published_at is not None
            and now - self._published_at < AC_POWER_MIN_INTERVAL
        ):
            return self._published
        # Only a finite figure gets this far, so only one is ever held.
        self._published, self._published_at = value, now
        return value


class HonMyZoneTempSensor(HonSensor):
    """My Zone drawer temperature, corrected for the cloud bias of issue #75.

    The correction is applied only to an appliance that proves it needs one. The
    reading has to be impossible for the band its own drawer setpoint declares --
    below its floor by more than a probe can overshoot -- and adding the bias back
    has to land it where that drawer can really be: inside the declared band, give
    or take the same tolerance below the floor and a little headroom above the
    ceiling. A device whose dictionary is sound never trips the first half; a
    genuinely broken reading never passes the second.

    The verdict is then LATCHED for the session, per appliance and per parameter.
    Judging every sample instead would un-correct the sensor exactly when the
    drawer is warm -- the biased reading of a drawer resting near the top of its
    range climbs back inside the plausible band -- and the state would jump 38 °C
    between two refreshes. The latch lives on the coordinator, so it is re-earned
    from scratch after a restart: if the cloud ever fixes the dictionary, the next
    start simply stops correcting, with no code change and no stale rule.

    Scoped to REF/FR/FRE zones 3 and 4 by async_setup_entry, which is where the
    app puts its My Zones (getTempSel: MY_ZONE_1 -> Z3, MY_ZONE_2 -> Z4); zones 1
    and 2 are the fridge and the freezer and have never been seen biased.
    """

    @property
    def native_value(self):
        value = super().native_value
        if not isinstance(value, (int, float)):
            return value
        if not self._bias_applies(float(value)):
            return value
        return float(value) + MY_ZONE_TEMP_BIAS

    def _bias_applies(self, value: float) -> bool:
        """True when this reading is the biased one, latching the verdict once."""
        store = self._coordinator_store(_MY_ZONE_BIAS_STORE)
        latch_key = f"{self._appliance_id}:{self.entity_description.attr_key}"
        if store.get(latch_key):
            return True
        appliance = self._appliance
        if appliance is None:
            return False
        setpoint = _my_zone_setpoint(appliance, self.entity_description.key)
        if setpoint is None:
            return False
        bounds = _setpoint_bounds(setpoint)
        if bounds is None:
            return False
        floor, ceiling = bounds
        impossible = floor - MY_ZONE_BIAS_MARGIN
        if value > impossible:
            return False
        # ...and the bias has to explain it: adding it has to land the reading back
        # where that drawer can really be. The window is the declared band widened
        # by the same tolerances the test uses on either side -- a drawer resting at
        # its floor reads a little past it, and one left open sits above its ceiling
        # for a while -- so a corrected value is allowed under the floor, but only
        # as far as `impossible`. A reading so cold that adding 38 still leaves it
        # further under than that is not a biased measurement, it is a broken one,
        # and shifting it would only make a wrong number look sane.
        corrected = value + MY_ZONE_TEMP_BIAS
        if not impossible <= corrected <= ceiling + MY_ZONE_BIAS_HEADROOM:
            return False
        store[latch_key] = True
        # INFO, not debug: the state this entity reports from now on differs from
        # what the cloud sent, and that has to be legible without turning debug on.
        # No nickname in the message -- identity stays redacted at INFO.
        _LOGGER.info(
            "Sensor debug: appliance %s reports %s at %.1f °C, impossible for a "
            "drawer its own setpoint bounds to %.1f..%.1f °C, and %.1f °C once the "
            "known cloud bias is added back: correcting it by +%.0f °C for the rest "
            "of this session (issue #75)",
            redact_id(self._appliance_id),
            self.entity_description.attr_key,
            value,
            floor,
            ceiling,
            corrected,
            MY_ZONE_TEMP_BIAS,
        )
        return True


class HonMyZoneModeSensor(HonSensor):
    """My Zone drawer mode, resolved the way the app resolves it.

    `getMyZoneMappedMode` does not start from the value. It first asks
    `getModeNameFromCommands` which startProgram category pins `tempSelZ3` to exactly
    this number, and answers with that category's name; only for a value no program
    explains does it fall back to a static table. So does this class, in the same order.

    Two things follow from the catalogue coming first, and both are the point:

    * the state shares its vocabulary with `select.ref_program`, because both are
      startProgram category slugs -- so the sensor says `zero_fresh` where the select
      offers `zero_fresh`, and the pair reads as one control surface;
    * the ambiguous numbers resolve themselves. `2` is Quick Cool on a fridge that
      offers a Quick Cool program and the chiller preset on one that does not, and the
      device's own catalogue settles it without a brand or series list here.

    `options` is therefore widened per entity: the description's static mapping cannot
    know which program slugs a given model declares, and an ENUM sensor may not report a
    state outside its options.
    """

    def __init__(
        self, coordinator, appliance_id, description, hidden: bool = False
    ) -> None:
        super().__init__(coordinator, appliance_id, description)
        # Set only when this DEVICE also got the writable select for the same register
        # (#93), the same way the four fridge flag readings step behind their switches.
        # On the instance and not on the shared description row, because the answer is
        # per appliance; Home Assistant reads the flag at FIRST registration only, so
        # nobody who already has the entity loses it.
        if hidden:
            self._attr_entity_registry_enabled_default = False
        # Always assigned, even when the appliance declares no pinning program: the
        # widening is the only writer, and `native_value` reads the list on every
        # refresh to keep itself inside its own options. Leaving it to the platform
        # default made that read depend on a base-class attribute this class does not
        # own -- and on the one appliance shape where the widening finds nothing (a
        # category-less startProgram), that is exactly the path taken.
        # The DRAWER's programs, not every program that pins the parameter (#93). The
        # wider set was wrong on any fridge whose download presets also pin `tempSelZ3`
        # -- damigioanna's HDPW5620CNPK declares five of them, pinning 2, 2, 5, 5 and 5 --
        # because it admitted `iot_extra_cold` and `iot_daily_use` as reportable states of
        # one drawer, and the lookup below then answered with them.
        offered = frozenset(my_zone_codes(self._appliance))
        self._attr_options = sorted(set(description.options or ()) | offered)

    @property
    def native_value(self):
        appliance = self._appliance
        if appliance is not None:
            code = my_zone_code_for_value(
                appliance, self._get_attr(self.entity_description.attr_key)
            )
            # Only a code this entity may actually report: `options` is frozen at
            # construction, and a category added to the schema later (or a program the
            # widening did not see) must not push the sensor into an out-of-options
            # state. Falling through to the static table is the safe half of the app's
            # own two-step anyway.
            if code and code in (self._attr_options or ()):
                return code
        return super().native_value
class HonAirPurifierSensor(HonSensor):
    """AP sensor whose availability can depend on the purifier being powered and
    on whether the reading could be interpreted at all.

    Only descriptions flagged `requires_power` / `unavailable_when_unmapped` are
    gated; the others behave exactly like a plain HonSensor. The base availability
    rules always apply first, so this narrows availability and never widens it.
    """

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        if self.entity_description.requires_power and not environment_available(
            self._attributes
        ):
            return False
        if (
            self.entity_description.unavailable_when_unmapped
            and self.native_value is None
        ):
            return False
        return True


class HonMeanWaterConsumption(HonBaseEntity, SensorEntity):
    """Average water used per wash cycle = totalWaterUsed / (totalWashCycle - 1).

    DERIVED from two attributes, so it cannot be a description-table row (those
    read a single attr_key). Washer / washer-dryer only (the tumble dryer has no
    water). Created only when the device reports BOTH source attributes
    (capability-gated, like every other harvested item). The `-1` matches the
    app's cycle counter, which starts at 1; the `<= 0 -> None` guard yields
    "unknown" on a device with no completed cycle yet instead of dividing by zero.
    Mirrors gvigroux sensor.py:534-548.

    NOTE: the divisor is `totalWashCycle - 1` (completed cycles), while our
    `total_washes` sensor renders the RAW `totalWashCycle`, so this mean is NOT
    exactly `total_water / total_washes`. The `-1` is intentional: gvigroux (the
    only party with real washer hardware) uses it, and it makes the guard above
    suppress the sensor on a factory-fresh machine (counter == 1) instead of
    dividing lifetime water by a bogus 1.
    """

    _attr_translation_key = "mean_water_consumption"
    _attr_icon = "mdi:water-sync"
    # No device_class on purpose: this is an average litres-per-cycle figure that
    # rises and falls, so it needs state_class MEASUREMENT to record min/mean/max
    # long-term statistics. WATER and VOLUME allow only total/total_increasing (see
    # HA sensor const.py DEVICE_CLASS_STATE_CLASSES); the only volume-family classes
    # that allow MEASUREMENT are VOLUME_STORAGE ("amount currently stored in a
    # container") and VOLUME_FLOW_RATE (needs flow-rate units, not litres) -- neither
    # fits a per-cycle average. Dropping the device_class keeps the litre unit and
    # the statistics while staying semantically honest; the icon is already set above.
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, appliance_id: str) -> None:
        super().__init__(coordinator, appliance_id)
        self._attr_unique_id = f"{appliance_id}_mean_water_consumption"

    @property
    def native_value(self):
        try:
            cycles = float(self._get_attr(WM_ATTR_TOTAL_WASH))
            water = float(self._get_attr(WM_ATTR_TOTAL_WATER))
        except (ValueError, TypeError):
            return None
        denom = cycles - 1
        if denom <= 0:
            return None
        return round(water / denom, 2)


class HonHobZoneRemainingTime(HonBaseEntity, SensorEntity):
    """Remaining cooking time of ONE induction-hob zone, in minutes.

    DERIVED from two attributes -- `remainingTimeHHZ<n>` and `remainingTimeMMZ<n>`
    -- so it cannot be a description-table row (those read a single attr_key).
    The device splits the figure the way its panel displays it; Home Assistant
    wants one DURATION, and the minute half alone would read 5 minutes for a
    two-hour-five programme.

    Both halves are required. A zone reporting only one of them yields unknown
    rather than a duration built from half the information: the hour half missing
    would understate a long programme by whole hours, which is worse than saying
    nothing.
    """

    _attr_icon = "mdi:timer-outline"
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_device_class = SensorDeviceClass.DURATION

    def __init__(self, coordinator, appliance_id: str, zone: int) -> None:
        super().__init__(coordinator, appliance_id)
        self._hours_key = f"remainingTimeHHZ{zone}"
        self._minutes_key = f"remainingTimeMMZ{zone}"
        self._attr_translation_key = f"remaining_time_zone{zone}"
        self._attr_unique_id = f"{appliance_id}_remaining_time_zone{zone}"

    @property
    def native_value(self):
        # The int() conversions belong INSIDE the guard, not after it. float()
        # accepts "nan" and "inf" happily and only int() rejects them, with
        # ValueError on the first and OverflowError on the second -- both of which
        # used to escape a PROPERTY, which Home Assistant surfaces as a broken
        # entity. Folding them in here answers "unknown" instead, which is what a
        # reading the device could not express actually means. Catching the two
        # errors is what does the work: an explicit isfinite() check on top would
        # be unreachable, and an unreachable guard is one no test can defend.
        try:
            hours = float(self._get_attr(self._hours_key))
            minutes = float(self._get_attr(self._minutes_key))
            return int(hours) * 60 + int(minutes)
        except (ValueError, TypeError, OverflowError):
            return None


class HonHeatPumpStateSensor(HonBaseEntity, SensorEntity):
    """State of a heat-pump water heater (HW) as the hOn app shows it (#113).

    DERIVED: `hpwh.heat_pump_state` rebuilds the app's `getActiveStatus` over power,
    mode, the two temperatures, sterilization, errors and the eco windows, so no
    single attribute carries it. The eco schedule depends on the time of day, which
    is read at each coordinator update: a window that opens between two updates shows
    on the next one.
    """

    KEY = "heat_pump_state"
    _attr_translation_key = KEY
    _attr_icon = "mdi:water-boiler"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = sorted(HPWH_STATES)

    def __init__(self, coordinator, appliance_id: str) -> None:
        super().__init__(coordinator, appliance_id)
        self._attr_unique_id = f"{appliance_id}_{self.KEY}"

    @property
    def _series(self) -> str | None:
        attributes = getattr(self._appliance, "model_attributes", None)
        if not isinstance(attributes, dict):
            return None
        series = attributes.get("series")
        return str(series).strip().lower() if series else None

    @staticmethod
    def _now():
        # Local time: the eco windows are wall-clock times on the appliance's panel.
        # Lazy import, for the same reason as HonLastRefreshSensor._now.
        from homeassistant.util import dt as dt_util

        return dt_util.now()

    @property
    def native_value(self) -> str | None:
        return heat_pump_state(self._get_attr, self._now(), self._series)


class HonHeatPumpEcoWindowSensor(HonBaseEntity, SensorEntity):
    """The current or next eco window of a heat-pump water heater (HW, #113).

    DERIVED like `HonHeatPumpStateSensor`, from the same `hpwh.schedule_window`, so
    the window shown here is the one the state is computed with; read at each
    coordinator update for the same reason. The attributes carry the whole
    schedule: every set window of both groups, the scheme and the days.
    """

    KEY = "eco_window"
    _attr_translation_key = KEY
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, coordinator, appliance_id: str) -> None:
        super().__init__(coordinator, appliance_id)
        self._attr_unique_id = f"{appliance_id}_{self.KEY}"

    @staticmethod
    def _now():
        # Local time, lazily imported: see HonHeatPumpStateSensor._now.
        from homeassistant.util import dt as dt_util

        return dt_util.now()

    @property
    def native_value(self) -> str | None:
        return eco_window_text(
            self._get_attr, self._now(), appliance_series(self._appliance)
        )

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        return eco_window_attributes(self._get_attr)


class _EnergyCountersData(ExtraStoredData):
    """The counters of one energy entity, {series: record}, kept for the next start."""

    def __init__(self, records: dict[str, dict]) -> None:
        self.records = records

    def as_dict(self) -> dict[str, dict]:
        return self.records


def _slots(window: tuple[float, ...] | None) -> str:
    return "" if window is None else ";".join(f"{value:g}" for value in window)


class HonHeatPumpEnergySensor(HonBaseEntity, SensorEntity, RestoreEntity):
    """kWh of a heat-pump water heater, counted here and never decreasing (#115).

    One `hpwh.Lifetime` per series of `hpwh.HPWH_ENERGY_COUNTERS[key]`, summed. Each
    starts from its series' five-year total, the app's own figure, and then adds
    only the gains `hpwh.year_step` accepts: neither the yearly restart nor the
    window forgetting its oldest year is a drop Home Assistant could misread, and a
    drop the appliance cannot explain, or a series from before the new year coming
    back, is held, never counted. Unknown until every series has been read once --
    a series of five zeros for an hour without a break -- and an unreadable series
    later keeps the last total.

    TOTAL, not TOTAL_INCREASING: if a defect here ever made the sum fall, TOTAL takes
    the difference off once, where TOTAL_INCREASING would count the next value in
    full (doc 5 section 8.6). The counters survive a restart through Home Assistant's
    restore data, which it keeps seven days for an entity that does not come back;
    without it each counter starts over from the five-year total of its next
    reading. The state is also left in the coordinator for the diagnostics.
    """

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(
        self,
        coordinator,
        appliance_id: str,
        key: str,
        *,
        consumption: bool,
        enabled: bool,
    ) -> None:
        super().__init__(coordinator, appliance_id)
        self._key = key
        self._counted = HPWH_ENERGY_COUNTERS[key]
        self._counters = {name: Lifetime() for name in self._counted}
        self._attr_unique_id = f"{appliance_id}_{key}"
        self._attr_translation_key = key
        # Heat is not a consumption: without the device class the Energy dashboard
        # does not take it for one without a warning (doc 5 section 2.2).
        self._attr_device_class = SensorDeviceClass.ENERGY if consumption else None
        if not consumption:
            self._attr_icon = "mdi:heat-wave"
        if not enabled:
            self._attr_entity_registry_enabled_default = False

    async def async_added_to_hass(self) -> None:
        # The previous run first, so that no reading -- not even one a coordinator
        # update might deliver while the entity is being added -- is judged without it.
        last = await self.async_get_last_extra_data()
        records = last.as_dict() if last is not None else None
        if isinstance(records, dict):
            self._counters = {
                name: lifetime_from_dict(records.get(name)) for name in self._counted
            }
        _LOGGER.debug(
            "Sensor debug: appliance %s %s restored %s",
            redact_id(self._appliance_id),
            self._key,
            {name: state.total for name, state in self._counters.items()},
        )
        await super().async_added_to_hass()
        self._advance()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        records = self._records()
        return _EnergyCountersData(records) if records else None

    def _handle_coordinator_update(self) -> None:
        self._advance()
        super()._handle_coordinator_update()

    @staticmethod
    def _monotonic() -> float:
        # The clock an hour of zeros is measured with before it may be a seed.
        return time.monotonic()

    def _records(self) -> dict[str, dict]:
        return {
            name: record
            for name, state in self._counters.items()
            if (record := lifetime_as_dict(state)) is not None
        }

    def _advance(self) -> None:
        year = device_year(self._get_attr(HPWH_DATE))
        # All three series, even for a counter of one: five zeros are a reading only
        # beside a sibling that is not zero.
        windows = year_windows(self._get_attr)
        now = self._monotonic()
        for name in self._counted:
            before = self._counters[name]
            after = lifetime_step(before, windows[name], year, now=now)
            self._counters[name] = after
            if after.refusals != before.refusals:
                # INFO, once per refusal: from now on this entity counts less than the
                # appliance says, and that has to be legible without debug.
                _LOGGER.info(
                    "Sensor debug: appliance %s reports %s=%s, a drop from %s that is "
                    "not the new-year slide: %s holds at %g kWh (issue #115)",
                    redact_id(self._appliance_id),
                    name,
                    _slots(after.refused),
                    _slots(after.ref.window),
                    self._key,
                    after.total,
                )
        store = self._coordinator_store(HPWH_ENERGY_STORE)
        store.setdefault(self._appliance_id, {})[self._key] = self._records()

    @property
    def native_value(self) -> float | None:
        totals = [state.total for state in self._counters.values()]
        if any(total is None for total in totals):
            return None
        return sum(totals)


class HonDebugStatusSensor(HonAccountEntity, SensorEntity):
    """At-a-glance summary of the debug toggles: off / integration / mqtt / full."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:bug-check"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["off", "integration", "mqtt", "full"]
    _attr_translation_key = "debug_status"
    # Driven by the entry update listener (async_added_to_hass), not polling.
    _attr_should_poll = False

    def __init__(self, entry, sw_version: str | None = None) -> None:
        super().__init__(entry, "debug_status", sw_version)

    @property
    def native_value(self) -> str:
        options = self._entry_options
        debug = bool(options.get(CONF_ENABLE_DEBUG, False))
        mqtt = bool(options.get(CONF_ENABLE_MQTT_DEBUG, False))
        return {
            (False, False): "off",
            (True, False): "integration",
            (False, True): "mqtt",
            (True, True): "full",
        }[(debug, mqtt)]

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._entry.add_update_listener(self._async_entry_updated)
        )

    async def _async_entry_updated(self, hass, entry) -> None:
        self.async_write_ha_state()


class HonLogLevelSensor(HonAccountEntity, SensorEntity):
    """Effective level of a logger (reflects toggles AND runtime service overrides).

    Plain string sensor (no ENUM device_class). The value is the EFFECTIVE level
    (debug/info/warning/error): the logger's own level, or the inherited one when it
    has none (getEffectiveLevel never returns "notset"). For "is OUR debug on" use
    the Debug status sensor, which reads the options. Polled by HA (should_poll
    default), so a level changed via the set_log_level service shows up without an
    entry update.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:gauge"

    def __init__(
        self,
        entry,
        sw_version: str | None = None,
        *,
        logger_name: str,
        translation_key: str,
    ) -> None:
        super().__init__(entry, translation_key, sw_version)
        self._logger_name = logger_name
        self._attr_translation_key = translation_key

    @property
    def native_value(self) -> str:
        level = logging.getLogger(self._logger_name).getEffectiveLevel()
        return logging.getLevelName(level).lower()


class HonAppliancesCountSensor(HonAccountCoordinatorEntity, SensorEntity):
    """Number of appliances returned by the last refresh (helps debug discovery)."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:counter"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "appliances_discovered"

    def __init__(self, coordinator, entry, sw_version: str | None = None) -> None:
        super().__init__(coordinator, entry, "appliances_discovered", sw_version)

    @property
    def native_value(self) -> int:
        data = getattr(self.coordinator, "data", None)
        return len(data) if isinstance(data, dict) else 0


class HonLastRefreshSensor(HonAccountCoordinatorEntity, SensorEntity):
    """Timestamp of the last successful coordinator refresh."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:update"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "last_refresh"

    def __init__(self, coordinator, entry, sw_version: str | None = None) -> None:
        super().__init__(coordinator, entry, "last_refresh", sw_version)
        self._attr_native_value = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # The first refresh ran (in async_setup_entry) BEFORE this entity was added,
        # and _handle_coordinator_update only fires on subsequent cycles. Seed the
        # timestamp now so the card does not show "unknown" for a whole poll cycle.
        if self._attr_native_value is None and getattr(
            self.coordinator, "last_update_success", False
        ):
            self._attr_native_value = self._now()

    def _handle_coordinator_update(self) -> None:
        if getattr(self.coordinator, "last_update_success", True):
            self._attr_native_value = self._now()
        super()._handle_coordinator_update()

    @staticmethod
    def _now():
        # Lazy dt import: keeps test stubs that import this module (but never drive a
        # coordinator update) free of a homeassistant.util.dt stub. now(UTC) returns a
        # tz-aware UTC datetime (the TIMESTAMP device class requires aware values).
        from datetime import UTC

        from homeassistant.util import dt as dt_util

        return dt_util.now(UTC)
