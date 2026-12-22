# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Haier hOn switches: washer/dryer pause, AC toggles, wine-cooler and hood lights,
the cooker hood's power, and the fridge's independent boost modes."""
from __future__ import annotations

from dataclasses import dataclass
import logging

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .ac_command import (
    ac_switch_withheld,
    async_send_settings,
    program_settings,
    settings_param,
    with_flag_companions,
)
from .ac_eco import (
    ECO_VALUE_KEYS,
    any_program_declares_eco,
    current_program,
    eco_overrides,
    eco_shown,
    program_category,
)
from .client.engine.appliance import shadow_unsynced
from .base_entity import HonAccountEntity, HonBaseEntity, coordinator_data_map
from .air_purifier import (
    AirPurifierCapabilities,
    ap_patch,
    discover_capabilities,
    raw_text,
    reports_attribute,
)
from .command_dispatch import CommandPatch, async_dispatch_patch
from .const import (
    APPLIANCE_AC,
    APPLIANCE_AP,
    APPLIANCE_DW,
    APPLIANCE_FR,
    APPLIANCE_FRE,
    APPLIANCE_HO,
    APPLIANCE_HW,
    APPLIANCE_PROGRAM_GROUP,
    APPLIANCE_REF,
    APPLIANCE_TD,
    APPLIANCE_WC,
    APPLIANCE_WD,
    APPLIANCE_WM,
    CONF_ENABLE_DEBUG,
    CONF_ENABLE_EXPERIMENTAL,
    CONF_ENABLE_MQTT_DEBUG,
    DOMAIN,
    WM_ATTR_STATUS,
)
from .debug_utils import redact_id
from .hon_commands import action_turn, command_param
from .hpwh import (
    HPWH_SCHEDULE_LOCK_STORE,
    HPWH_STERILIZATION_KEYS,
    appliance_series,
    boost_block,
    boost_patch,
    code as hpwh_code,
    controls_supported,
    raise_refusal,
    schedule_lock,
    schedule_writes_supported,
    settings_parameters,
    sterilization_write,
)
from .hood import (
    HOOD_DELAY_STATUS_PARAM,
    HOOD_LIGHT_PARAM,
    HOOD_POWER_PARAM,
    HOOD_SETTINGS_COMMAND,
    HOOD_SPEED_PARAM,
    HOOD_START_COMMAND,
    HOOD_STOP_COMMAND,
    hood_patch,
)
from .param_rollback import restore_params, snapshot_params
from .program_options import (
    HonProgramOptionEntity,
    async_send_program,
    is_half_load_with_diverter,
    normalize_code,
    option_choices,
)
from .ref_programs import REF_FLAG_TO_PARAM, STOPPROGRAM, flag_codes

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class HonSettingsSwitchDescription:
    """Boolean switch acting on a 0/1 (or range[0,1]) parameter of the `settings` command.

    `param` is both the parameter name in the `settings` command (write) and
    the direct 0/1 attribute read via _get_attr (read). Used by the air conditioner
    toggles, the wine-cooler interior light and the cooker hood's light and delayed
    switch-off (same settings-command convention).

    `sparse_command` picks the WRITE CHANNEL, and it is the whole reason this class
    is still shared by three appliance families:

    * None (air conditioner) -- the legacy sender, which applies the value to the
      whole `settings` command and transmits EVERY parameter of its `parameters`
      group. That is what it has always done and what the device is known to
      accept; the AC NEEDS the full group, because
      `ac_command.sanitize_wind_direction` fixes sibling parameters on the way out
      and a sparse payload would leave them unfixed on the device.
    * a command name (cooker hood, wine cooler) -- one SPARSE patch through the
      transactional dispatcher, carrying this parameter alone plus whatever the live
      schema marks mandatory. The hood's `settings` group also holds `clockHH`/
      `clockMM`/`clockSS`, which the device does NOT mirror into its shadow: nothing
      can ever refresh them, they sit at the 0 the schema loaded, and a full-group
      send therefore resets the hood's clock on every light or timer toggle. It also
      restates `filterCleaningAlarmStatus="1"`. The wine cooler's light was the same
      bug (#62): the whole group put both zone setpoints back on the wire with it.

    The channel is a FIELD and not a subclass because the read half, the gating, the
    unique_id and the state mapping are identical for all three; only the sender
    differs, and `_set_param` branches on it exactly once.
    """

    key: str            # unique_id suffix
    param: str
    icon: str | None = None
    sparse_command: str | None = None
    # True when the parameter's 1 means the switch is OFF: the AC `echoStatus`, where
    # 1 silences the key beep (#152, verified on the unit by the reporter 2026-12-01).
    inverted: bool = False


# AC switches: 0/1 parameters confirmed in the settings command of Roberto's AC.
# Capability-gated: each is created only if the device actually exposes the parameter.
_AC_SWITCHES: tuple[HonSettingsSwitchDescription, ...] = (
    HonSettingsSwitchDescription(key="sleep", param="silentSleepStatus", icon="mdi:power-sleep"),
    HonSettingsSwitchDescription(key="mute", param="muteStatus", icon="mdi:volume-off"),
    # echoStatus is the key beep (#152): named so since 2026-12-01; the key stays for
    # the unique_id. 0 = the unit beeps, 1 = silent, hence inverted. The ECO mode of the
    # app is HonAcEcoModeSwitch.
    HonSettingsSwitchDescription(key="eco", param="echoStatus", icon="mdi:volume-high",
                                 inverted=True),
    HonSettingsSwitchDescription(key="rapid", param="rapidMode", icon="mdi:fan-plus"),
    HonSettingsSwitchDescription(key="health", param="healthMode", icon="mdi:heart-pulse"),
    HonSettingsSwitchDescription(key="self_clean", param="selfCleaningStatus", icon="mdi:spray-bottle"),
    HonSettingsSwitchDescription(key="self_clean_56", param="selfCleaning56Status", icon="mdi:spray"),
    HonSettingsSwitchDescription(key="display", param="screenDisplayStatus", icon="mdi:monitor"),
    HonSettingsSwitchDescription(key="light", param="lightStatus", icon="mdi:lightbulb"),
    HonSettingsSwitchDescription(key="ten_degree_heating", param="10degreeHeatingStatus", icon="mdi:snowflake-melt"),
    HonSettingsSwitchDescription(key="child_lock", param="lockStatus", icon="mdi:lock"),
    HonSettingsSwitchDescription(key="human_sensing", param="humanSensingStatus", icon="mdi:motion-sensor"),
    HonSettingsSwitchDescription(key="electric_heating", param="electricHeatingStatus", icon="mdi:radiator"),
    HonSettingsSwitchDescription(key="fresh_air", param="freshAirStatus", icon="mdi:air-filter"),
    HonSettingsSwitchDescription(key="half_degree", param="halfDegreeSettingStatus", icon="mdi:thermometer-lines"),
    HonSettingsSwitchDescription(key="energy_saving", param="energySavingStatus", icon="mdi:meter-electric"),
)


# Wine cooler (WC) switches: interior light. Ground-truthed on a real HWS77GDAU1 (discussion
# #62): the settings command carries lightStatus as range[0,1] (writable). Capability-gated
# like the AC switches, so a WC without a writable lightStatus creates no entity.
#
# SPARSE, as the hOn app sends it: its wine-cellar light body carries `lightStatus` and
# nothing else in `parameters`, with the `setParameters` ancillaries (apk2
# decomp.txt:2979215-2979290, `getLightCommandPayload` @2086990). The whole group used to
# go out with it, so every toggle also restated both zone setpoints from the shadow,
# which on the HWS77 can hold a value the cellar refused (#62). The app's body inherits
# `commandName: startProgram` from its generic builder; that is not followed: the light
# stays on `settings`, the command hon-revived proved live with `lightStatus` alone.
_WC_SWITCHES: tuple[HonSettingsSwitchDescription, ...] = (
    HonSettingsSwitchDescription(
        key="light",
        param="lightStatus",
        icon="mdi:lightbulb",
        sparse_command="settings",
    ),
)


# Cooker hood (HO) switches, ground-truthed on a real HADG6DS46BWIFI (issue #83):
# the settings command declares lightStatus and delayTimeStatus as range[0,1]
# (writable). The hood light is the SAME 0/1 model the wine cooler and the air
# conditioner already use, so it needs no class and no translation key of its own.
#
# `delay_timer` arms the hood's delayed SWITCH-OFF (keep extracting for delayTime
# minutes, then stop) -- not a delayed start. The official app arms it with one
# combined dispatch of {windSpeed, delayTime, delayTimeStatus}, forcing at least
# speed 1; we write the number and the flag separately. If the timer turns out not
# to arm on a real hood, the fix is that combined dispatch, not a different command.
#
# Both are SPARSE (see `sparse_command` above): the hood's `settings` group carries
# three clock fields the device never mirrors back, so the full-group send the AC
# uses would zero the hood's clock on every toggle.
#
# The hood's THIRD switch, power, is deliberately not in this table: it writes
# `onOffStatus`, which the `settings` command does not declare, and it needs one
# command per direction. See `HonHoodPowerSwitch`.
_HOOD_SWITCHES: tuple[HonSettingsSwitchDescription, ...] = (
    HonSettingsSwitchDescription(
        key="light",
        param=HOOD_LIGHT_PARAM,
        icon="mdi:lightbulb",
        sparse_command=HOOD_SETTINGS_COMMAND,
    ),
    HonSettingsSwitchDescription(
        key="delay_timer",
        param=HOOD_DELAY_STATUS_PARAM,
        icon="mdi:timer-sand",
        sparse_command=HOOD_SETTINGS_COMMAND,
    ),
)


# Per-type settings-command switch tables. Every appliance here shares HonSettingsSwitch:
# each switch reads/writes a 0/1 parameter of the device's `settings` command, capability-gated.
_SETTINGS_SWITCHES: dict[str, tuple[HonSettingsSwitchDescription, ...]] = {
    APPLIANCE_AC: _AC_SWITCHES,
    APPLIANCE_WC: _WC_SWITCHES,
    APPLIANCE_HO: _HOOD_SWITCHES,
}


# The fridge family, named here because the mode switches below are REF-shaped and the
# `settings`-command table above deliberately does NOT list these types: a fridge's boost
# modes are not settings parameters at all (see HonRefModeSwitch).
_COOLING_TYPES: tuple[str, ...] = (APPLIANCE_REF, APPLIANCE_FR, APPLIANCE_FRE)


@dataclass(frozen=True, kw_only=True)
class HonRefModeSwitchDescription:
    """One INDEPENDENT fridge boost mode: a startProgram category and the flag it sets.

    `program` is the code of the `startProgram` category that turns the mode ON, and it is
    what `async_send_program` writes into the program parameter. `flag` is the single
    shadow parameter that category sets, the one `stopProgram` clears, and the one the
    switch reads back. `key` is the translation key and the unique_id suffix.

    `key` and `program` are separate fields and NOT one string, because on this family they
    genuinely differ: the device names the category `holiday` while the reading has always
    been called `holiday_mode` here (binary_sensor.py). Collapsing them would either rename
    a shipped translation key or send a program code the device does not declare.

    A PLAIN dataclass, not a SwitchEntityDescription subclass, for the reason spelled out on
    HonAirPurifierSwitchDescription: only an entity that publishes its description as
    `entity_description` needs the Home Assistant base (issue #67, the AttributeError inside
    `entity_platform._async_add_entity`). This one is kept in `_desc`, out of HA's reach,
    exactly like HonSettingsSwitchDescription.
    """

    key: str            # translation_key + unique_id suffix
    program: str        # the startProgram category code that switches the mode ON
    flag: str           # the shadow/stopProgram parameter that IS the mode
    icon: str


# The four fridge modes that are INDEPENDENT AXES, not alternatives (issue #93, follow-up).
#
# THE BUG THIS TABLE EXISTS TO FIX. `select.ref_program` models the fridge as one
# mutually-exclusive dropdown and clears it with a bare `stopProgram` (select.py), which
# serialises every parameter that command declares -- on this family all FOUR flags. So
# switching Super Cool off also switched Auto-set, Super Freeze and Holiday off. The
# reporter of #93 (HFW7720EWMP) noticed the model was wrong from the other side: "You can
# have my zone at 0 and also select super cool. Both are different settings on the app."
#
# HE IS RIGHT, AND THE CATALOGUE PROVES IT WITHOUT A FIELD TEST. In the app's own fixture
# for this model family (`apk/decomp.txt:3495902`, HTW7720ENMP -- same `option` string as
# his dump, `autoSet|superCool|superFreeze|holiday|quickCool|zeroFresh|fruitAndVeg`, same
# seven categories) every startProgram category writes EXACTLY ONE parameter:
#
#   PROGRAMS.REF.AUTO_SET      -> intelligenceMode = 1   (fridge, freezer)
#   PROGRAMS.REF.SUPER_COOL    -> quickModeZ1      = 1   (fridge)
#   PROGRAMS.REF.SUPER_FREEZE  -> quickModeZ2      = 1   (freezer)
#   PROGRAMS.REF.HOLIDAY       -> holidayMode      = 1   (fridge, vtRoom1)
#
# Nothing in the shadow says "the active program"; there are four booleans and no field
# that could hold a single winner (`apk/analysis/deep/ref-active-program-detection.md`).
# The mutual exclusion was our invention, borrowed from the washer.
#
# HOW THE APP TURNS ONE MODE OFF, observed rather than reasoned: the `commandHistory` of
# `apk/dump/ref_10136/attributes.json`, sent by the OFFICIAL app (`deviceModel: "BVL"`,
# `appVersion: "2.12.9"`, not by us), is `{"commandName": "stopProgram", "applianceType":
# "REF", "parameters": {"intelligenceMode": "0"}}`. One parameter. The app never sends the
# four-flag reset.
#
# HOW IT TURNS ONE ON, and we already do it right: the `commandHistory` of the #93 dump
# `diagnostics/issue93-dumps/rmxs-HFW7720EWMP-2026-08-27.json` records OUR send
# (`deviceModel: "addhon"`) `{"commandName": "startProgram", "programName":
# "PROGRAMS.REF.AUTO_SET", "parameters": {"intelligenceMode": "1"}}`, carrying both a
# `timestampAccepted` and a `timestampExecuted` -- accepted AND executed by his appliance.
#
# WHAT IS DELIBERATELY NOT HERE. The three My Zone programs (QUICK_COOL, ZERO_FRESH,
# FRUIT_AND_VEG) write `tempSelZ3` to 2/0/5 and `stopProgram` does not touch that register
# at all: the drawer has no "off", so it is a select and not a switch. The five `iot_*`
# download presets write a `tempSel` triple and leave NO trace of their identity in the
# shadow, so they cannot be read back and are buttons, not switches -- the app itself
# recovers them only from its own device-local AsyncStorage (`@quickSet`). Both are
# somebody else's entity; the argument is in `apk/analysis/issue93-ref-controls-shape.md`.
#
# The program/flag pairing itself is NOT restated here: it is `ref_programs`'
# `REF_FLAG_TO_PARAM`, the same map `has_replacement_controls` consults to decide whether
# `select.ref_program` steps aside. Two spellings of it would let the entity that steps
# aside and the entities that replace it disagree about which flags exist.
#
# The icons match the four binary sensors that read the same flags, so the pair reads as
# one control and one reading rather than as two unrelated entities.
_REF_MODE_ICONS: dict[str, str] = {
    "auto_set": "mdi:auto-mode",
    "super_cool": "mdi:snowflake",
    "super_freeze": "mdi:snowflake-variant",
    "holiday": "mdi:palm-tree",
}
# `key` differs from `program` only for Holiday, whose reading has shipped as
# `holiday_mode` since 5.x; renaming it would move a translation key and a unique_id for
# nothing.
_REF_MODE_KEYS: dict[str, str] = {"holiday": "holiday_mode"}

_REF_MODE_SWITCHES: tuple[HonRefModeSwitchDescription, ...] = tuple(
    HonRefModeSwitchDescription(
        key=_REF_MODE_KEYS.get(code, code),
        program=code,
        flag=param,
        icon=_REF_MODE_ICONS[code],
    )
    for code, param in REF_FLAG_TO_PARAM.items()
)


@dataclass(frozen=True, kw_only=True)
class HonAirPurifierSwitchDescription(SwitchEntityDescription):
    """Air purifier 0/1 toggle written as a SPARSE settings patch.

    Deliberately separate from HonSettingsSwitchDescription: that one drives
    HonSettingsSwitch, which applies the value to the whole `settings` command and
    sends it through the legacy sender. The purifier writes only its own field
    through the transactional dispatcher, so it needs its own description and its
    own entity class rather than a flag on the legacy pair.

    `capability` names the AirPurifierCapabilities property that gates the write
    half; `action` names the `ap_patch` intent that performs it.

    Subclasses SwitchEntityDescription because HonAirPurifierSwitch publishes it as
    `entity_description`, and Home Assistant reads `entity_description.device_class`
    while computing the entity's name at ADD time. A plain dataclass has no such
    field, so every purifier toggle raised AttributeError inside
    `entity_platform._async_add_entity` and was dropped -- built, logged as built,
    never registered (issue #67). HonSettingsSwitchDescription stays a plain
    dataclass because its entity keeps it in `_desc`, out of HA's reach.
    """

    param: str          # the settings parameter, and the attribute read back
    capability: str
    action: str


# Confirmed 0/1 purifier toggles (AP_PARAMS_ENUM "Toggles"). `child_lock` reuses the
# air conditioner's translation key: same parameter name, same meaning. `touch_tone`
# is NOT folded into the AC's `mute`, whose polarity is the opposite (mute on = sound
# off, touch tone on = sound on).
_AIR_PURIFIER_SWITCHES: tuple[HonAirPurifierSwitchDescription, ...] = (
    HonAirPurifierSwitchDescription(
        key="child_lock",
        param="lockStatus",
        capability="supports_lock",
        action="set_lock",
        icon="mdi:lock",
    ),
    HonAirPurifierSwitchDescription(
        key="touch_tone",
        param="touchToneStatus",
        capability="supports_tone",
        action="set_tone",
        icon="mdi:volume-high",
    ),
)


@dataclass(frozen=True, kw_only=True)
class HonProgramOptionSwitchDescription:
    """Boolean program-option switch buffered onto the startProgram command (#35).

    `param` is the startProgram parameter name (read + write). `types` gates which
    appliance families the option applies to. on/off tokens are derived from the device
    schema at runtime (handles 0/1 AND value-pair ranges like antiCreaseTime[0,360]).
    """

    key: str            # translation_key + base of the unique_id suffix
    param: str
    types: tuple[str, ...]
    icon: str | None = None
    # False where the entity is experimental: created, but left for the user to enable.
    enabled_default: bool = True


# Candidate program-option switches (decomp/andre0512 superset), capability-gated by the
# device's startProgram schema (a param that is fixed / single-value on the model creates
# NO entity, so no "No disponible" clutter). WM/WD vs TD families are kept distinct
# (anticrease is the WM/WD opt-toggle; antiCreaseTime is the TD timed variant, and the
# CHG dryers of issue #142 carry the plain `anticrease` under a row of their own).
_WASH_TYPES = (APPLIANCE_WM, APPLIANCE_WD)
_DRY_TYPES = (APPLIANCE_TD,)
# Dishwasher (issue #106). Its own family rather than a member of `_WASH_TYPES`: the
# option vocabulary barely overlaps the washer's (only `hygiene` is shared, and it is
# shared by adding the type to that row below), and the legacy `optN` slots mean
# different things on the two -- `opt7` is `extraRinse3` on a washer and `hygiene` here --
# so no row may silently apply to both.
_DW_TYPES = (APPLIANCE_DW,)
# `hygiene` is the one option both families really have, with the same meaning and the
# same wire name, so one row serves both and a second would be two entities for one idea.
_HYGIENE_TYPES = (*_WASH_TYPES, *_DW_TYPES)
_PROGRAM_OPTION_SWITCHES: tuple[HonProgramOptionSwitchDescription, ...] = (
    HonProgramOptionSwitchDescription(key="extra_rinse_1", param="extraRinse1", types=_WASH_TYPES, icon="mdi:water-plus"),
    HonProgramOptionSwitchDescription(key="extra_rinse_2", param="extraRinse2", types=_WASH_TYPES, icon="mdi:water-plus"),
    HonProgramOptionSwitchDescription(key="extra_rinse_3", param="extraRinse3", types=_WASH_TYPES, icon="mdi:water-plus"),
    HonProgramOptionSwitchDescription(key="acquaplus", param="acquaplus", types=_WASH_TYPES, icon="mdi:water"),
    HonProgramOptionSwitchDescription(key="prewash", param="prewash", types=_WASH_TYPES, icon="mdi:water-sync"),
    HonProgramOptionSwitchDescription(key="hygiene", param="hygiene", types=_HYGIENE_TYPES, icon="mdi:bacteria"),
    HonProgramOptionSwitchDescription(key="anticrease", param="anticrease", types=_WASH_TYPES, icon="mdi:tshirt-crew"),
    # The newer name of `anticrease` (issue #138): a model has this or `anticrease`, never
    # both. The app never sends it (telemetry only, apk2 decomp.txt @1550767), so it is
    # offered disabled, to measure what the machine does with it.
    HonProgramOptionSwitchDescription(key="anti_crease_status", param="antiCreaseStatus", types=_WASH_TYPES, icon="mdi:tshirt-crew", enabled_default=False),
    HonProgramOptionSwitchDescription(key="good_night", param="goodNight", types=_WASH_TYPES, icon="mdi:weather-night"),
    HonProgramOptionSwitchDescription(key="sterilization", param="sterilizationStatus", types=_DRY_TYPES, icon="mdi:bacteria-outline"),
    HonProgramOptionSwitchDescription(key="tumbling", param="tumblingStatus", types=_DRY_TYPES, icon="mdi:tumble-dryer"),
    # Keep Fresh. The app's registry declares it for WM/WD/TD/DW/LC alike
    # (`KEEP_FRESH_TITLE`, apk2 decomp.txt:994522), and issue #112 saw it on the wire as
    # the user's choice on three washers of two brands.
    HonProgramOptionSwitchDescription(key="permanent_press", param="permanentPressStatus", types=(*_WASH_TYPES, *_DRY_TYPES), icon="mdi:tshirt-crew-outline"),
    HonProgramOptionSwitchDescription(key="anti_crease_time", param="antiCreaseTime", types=_DRY_TYPES, icon="mdi:tshirt-crew"),
    # Dryers of the CHG platform (issue #142, HLE H9A3TE-80/N) carry the plain 0/1
    # `anticrease` instead of the timed `antiCreaseTime`, next to `bestIroning`: settable
    # in 27 programmes out of 51 on that dryer, and the same pair on the two CHG dryers of
    # hon-test-data, where no model has both anti-crease names. A row of its own rather
    # than TD in the washer row above, so that the washers keep their switch enabled
    # while the dryer's is offered disabled. The app makes the two exclusive
    # (`EXCLUSIVE_OPTION_GROUPS` in program_options.py).
    HonProgramOptionSwitchDescription(key="anticrease", param="anticrease", types=_DRY_TYPES, icon="mdi:tshirt-crew", enabled_default=False),
    HonProgramOptionSwitchDescription(key="best_ironing", param="bestIroning", types=_DRY_TYPES, icon="mdi:iron", enabled_default=False),
    # Washer options of the newer schemas (issue #112), each sent by the official app as
    # the user's choice (command history of two reporters) and each in the app's option
    # registry for washers (apk2 decomp.txt:994341, 995034, 994832). None of them takes
    # part in an exclusion rule of the app (`update`, apk2 decomp.txt:2637781).
    #
    # `nightWashStatus` is the newer name of the `goodNight` option above: the app labels
    # both GOODNIGHT and writes whichever the schema has, so a model has one or the other.
    HonProgramOptionSwitchDescription(key="night_wash", param="nightWashStatus", types=_WASH_TYPES, icon="mdi:weather-night"),
    HonProgramOptionSwitchDescription(key="silent_mode", param="silentMode", types=_WASH_TYPES, icon="mdi:volume-off"),
    # The soak pre-wash is a range 0..2 step 2: on is "2". The token resolution in
    # `HonProgramOptionSwitch` (off "0", on = the first other value) gives exactly that,
    # as the app's own toggle rule does (step == max -> toggle, on = max).
    HonProgramOptionSwitchDescription(key="soak_prewash", param="haier_SoakPrewashSelection", types=_WASH_TYPES, icon="mdi:water-sync"),
    # Quick wash and intensive (issue #112): settable in about a third of the programmes
    # of the Candy reporter's washer. Mutually exclusive, as in the app: turning one on
    # buffers "0" for the other (`EXCLUSIVE_OPTION_GROUPS` in program_options.py).
    HonProgramOptionSwitchDescription(key="fast_mode", param="fastMode", types=_WASH_TYPES, icon="mdi:run-fast"),
    HonProgramOptionSwitchDescription(key="intensive_mode", param="intensiveMode", types=_WASH_TYPES, icon="mdi:arm-flex"),
    # Dishwasher options. Every one is a startProgram parameter the XS 6B0S3FSB of #106
    # declares as range 0..1, i.e. exactly what the app renders as a toggle on a DW
    # (`isOnOffValueDw`, decomp.txt:1755771). Labels follow the app's own
    # `DW_CMD&CTRL.PROGRAM_CYCLE_DETAIL_OTHER_OPTIONS.*` keys (decomp.txt:975324-975627).
    #
    # NOT here, deliberately: `threeInOne`, `autoDose` and `opt10`. On that appliance they
    # are fixed in 42 programmes out of 42, so the gate would refuse them anyway, and a row
    # that can never produce an entity is a row nobody can tell is dead.
    #
    # `tabStatus` has no label anywhere in the app. It is the older name of the same
    # 3-in-1 tablets option `threeInOne` names on newer models, so it takes that label
    # under the key `tabs` rather than inventing a second name for one idea.
    HonProgramOptionSwitchDescription(key="eco_express", param="ecoExpress", types=_DW_TYPES, icon="mdi:leaf"),
    HonProgramOptionSwitchDescription(key="half_load", param="halfLoad", types=_DW_TYPES, icon="mdi:fraction-one-half"),
    HonProgramOptionSwitchDescription(key="extra_dry", param="extraDry", types=_DW_TYPES, icon="mdi:hair-dryer"),
    HonProgramOptionSwitchDescription(key="intensive", param="intensive", types=_DW_TYPES, icon="mdi:car-turbocharger"),
    HonProgramOptionSwitchDescription(key="auto_open_door", param="openDoor", types=_DW_TYPES, icon="mdi:door-open"),
    HonProgramOptionSwitchDescription(key="tabs", param="tabStatus", types=_DW_TYPES, icon="mdi:cube-outline"),
)


def _command_names(appliance) -> list[str]:
    commands = getattr(appliance, "commands", None)
    return sorted(commands.keys()) if isinstance(commands, dict) else []


def _param_snapshot(params) -> dict:
    if not isinstance(params, dict):
        return {"<non-dict>": type(params).__name__}
    return {
        str(name): getattr(param, "value", None)
        for name, param in params.items()
    }


def _appliance_switches(
    coordinator, appliance_id: str, data: dict, client, experimental: bool = False
) -> list:
    """Every switch ONE appliance contributes, or [] when it contributes none.

    Extracted from the setup loop so an appliance whose schema or state trips an
    unexpected error costs only its own switches. Inline, one raised exception
    aborted `async_setup_entry` before `async_add_entities` ever ran, so a single
    bad appliance silently removed EVERY switch of the entry, the account debug
    toggles included -- a failure that reads exactly like "the integration does
    not offer that control". Returning the list instead of appending to a shared
    one also keeps a partial failure from leaving half an appliance behind.
    """
    found: list = []
    app_type = data.get("type")
    appliance = data.get("appliance")
    _LOGGER.debug(
        "Switch debug: evaluating appliance '%s' id=%s type=%s commands=%s",
        redact_id(data.get("name"), appliance_id),
        redact_id(appliance_id),
        app_type,
        _command_names(appliance),
    )
    if app_type in APPLIANCE_PROGRAM_GROUP:
        if appliance and hasattr(appliance, "commands"):
            cmds = getattr(appliance, "commands", None)
            cmds = cmds if isinstance(cmds, dict) else {}
            if "pauseProgram" in cmds and "resumeProgram" in cmds:
                _LOGGER.debug("Switch debug: creating pause switch for id=%s", redact_id(appliance_id))
                found.append(HonWashingMachinePauseSwitch(coordinator, appliance_id, client))
                _LOGGER.info("Added pause switch: id=%s", redact_id(appliance_id))
            else:
                _LOGGER.debug(
                    "Switch debug: pause switch not created for id=%s; pause/resume missing",
                    redact_id(appliance_id),
                )
        # Writable program-option switches (#35): created only for the params this
        # model genuinely exposes as settable in its startProgram schema.
        created_opts: list[str] = []
        # Issue #106: where the app makes the half load a basket choice, the basket select
        # carries it and Start derives `halfLoad` from the basket (button.py), so a half-load
        # switch would only be overwritten.
        basket_carries_half_load = app_type == APPLIANCE_DW and is_half_load_with_diverter(appliance)
        for desc in _PROGRAM_OPTION_SWITCHES:
            if app_type not in desc.types:
                continue
            if basket_carries_half_load and desc.param == "halfLoad":
                continue
            if not HonProgramOptionSwitch.supports(appliance, desc.param):
                continue
            found.append(HonProgramOptionSwitch(coordinator, appliance_id, desc, client))
            created_opts.append(desc.key)
        if created_opts:
            _LOGGER.info(
                "Added %d program-option switches: id=%s",
                len(created_opts),
                redact_id(appliance_id),
            )
        _LOGGER.debug(
            "Switch debug: option switches for id=%s type=%s -> %s",
            redact_id(appliance_id),
            app_type,
            created_opts,
        )
    elif app_type == APPLIANCE_AP:
        attributes = data.get("attributes")
        attributes = attributes if isinstance(attributes, dict) else {}
        capabilities = discover_capabilities(appliance, attributes)
        created_ap: list[str] = []
        for desc in _AIR_PURIFIER_SWITCHES:
            # Both halves are gated: the write schema via the capability, the
            # read state via the reported attribute. A toggle that cannot be
            # read back would ship permanently unknown.
            #
            # A REJECTION is logged, with both verdicts and the whole capability
            # set. These two gates used to `continue` in silence and the summary
            # below names only what WAS built, so a purifier missing a toggle
            # read exactly like a purifier that never reached this branch -- the
            # state a field report sat in for two weeks. The sibling platforms
            # (light.py, select.py) have always logged their skips this way.
            #
            # The capability set is the deciding input and nothing else carries
            # it: the gate compares MATERIALISED schema values, while the
            # diagnostics dump casts a range's bounds through float(), so "0"/"1"
            # and "0.0"/"1.0" look identical there though only the first passes.
            # Logged whole because `settings_command` answers a second question
            # in the same line, namely which command the parameters were resolved
            # against. Every field is derived data -- raw values, bools, a command
            # name -- and none of it is identity.
            writable = bool(getattr(capabilities, desc.capability, False))
            readable = reports_attribute(attributes, desc.param)
            if not writable or not readable:
                _LOGGER.debug(
                    "Switch debug: no purifier '%s' switch for id=%s "
                    "(%s=%s reports_%s=%s caps=%s)",
                    desc.key,
                    redact_id(appliance_id),
                    desc.capability,
                    writable,
                    desc.param,
                    readable,
                    capabilities,
                )
                continue
            found.append(
                HonAirPurifierSwitch(
                    coordinator, appliance_id, desc, capabilities, client
                )
            )
            created_ap.append(desc.key)
        _LOGGER.debug(
            "Switch debug: purifier switches id=%s -> %d %s",
            redact_id(appliance_id), len(created_ap), created_ap,
        )
    elif app_type in _SETTINGS_SWITCHES:
        if app_type == APPLIANCE_HO:
            # The power switch is NOT a `_SETTINGS_SWITCHES` row and cannot be one:
            # every row there is gated on `settings_param`, and this hood's
            # `settings` command does not declare `onOffStatus` at all, so the row
            # would be gated out and the entity would never exist. It also needs
            # two DIFFERENT commands, one per direction, which that description
            # cannot express.
            if HonHoodPowerSwitch.supports(appliance):
                found.append(HonHoodPowerSwitch(coordinator, appliance_id, client))
                _LOGGER.info("Added hood power switch: id=%s", redact_id(appliance_id))
            else:
                _LOGGER.debug(
                    "Switch debug: no hood power switch for id=%s "
                    "(needs '%s' on '%s' and a '%s' command; commands=%s)",
                    redact_id(appliance_id),
                    HOOD_POWER_PARAM,
                    HOOD_START_COMMAND,
                    HOOD_STOP_COMMAND,
                    _command_names(appliance),
                )
        created: list[str] = []
        for desc in _SETTINGS_SWITCHES[app_type]:
            # capability-gate: only if the parameter exists in the settings command
            if settings_param(appliance, desc.param) is None:
                continue
            # Not where the schema withholds it (`AC_WITHHELD_SWITCHES`); the cleanup
            # in __init__ removes it there.
            if app_type == APPLIANCE_AC and ac_switch_withheld(appliance, desc.key):
                continue
            found.append(HonSettingsSwitch(coordinator, appliance_id, desc, client))
            created.append(desc.key)
        if app_type == APPLIANCE_AC and HonAcEcoModeSwitch.supports(appliance):
            found.append(HonAcEcoModeSwitch(coordinator, appliance_id, client))
            created.append(HonAcEcoModeSwitch.KEY)
        _LOGGER.debug(
            "Switch debug: settings switches '%s' id=%s type=%s -> %d %s",
            redact_id(data.get("name"), appliance_id), redact_id(appliance_id),
            app_type, len(created), created,
        )
    elif app_type in _COOLING_TYPES:
        # The fridge modes are NOT a `_SETTINGS_SWITCHES` row and cannot be one: every row
        # there is gated on `settings_param`, and a fridge's `settings` command declares
        # only the `tempSel*` setpoints -- the modes live on startProgram/stopProgram. They
        # also need two DIFFERENT commands, one per direction, which that description
        # cannot express. Same shape as the hood's power switch, two lines up.
        #
        # The gate is `ref_programs.flag_codes` and NOT a private walk, because
        # `has_replacement_controls` calls the very same function to decide whether
        # `select.ref_program` steps aside: if the two disagreed by one condition, a fridge
        # could lose the select and gain no switch.
        buildable = set(flag_codes(appliance))
        created_modes: list[str] = []
        for desc in _REF_MODE_SWITCHES:
            if not HonRefModeSwitch.supports(appliance, desc):
                # A REJECTION is logged with the live verdict. The summary below names only
                # what WAS built, so a fridge missing three of the four modes would
                # otherwise read exactly like a fridge that never reached this branch --
                # and "the integration does not offer that control" is the report this
                # platform keeps receiving. The codes are derived data (schema slugs),
                # never identity.
                _LOGGER.debug(
                    "Switch debug: no fridge '%s' switch for id=%s (needs program '%s' in "
                    "the live startProgram enum AND parameter '%s' on '%s'; buildable=%s; "
                    "commands=%s)",
                    desc.key,
                    redact_id(appliance_id),
                    desc.program,
                    desc.flag,
                    STOPPROGRAM,
                    sorted(buildable),
                    _command_names(appliance),
                )
                continue
            found.append(HonRefModeSwitch(coordinator, appliance_id, desc, client))
            created_modes.append(desc.key)
        if created_modes:
            _LOGGER.info(
                "Added %d fridge mode switches: id=%s",
                len(created_modes),
                redact_id(appliance_id),
            )
        _LOGGER.debug(
            "Switch debug: fridge mode switches '%s' id=%s type=%s -> %d %s",
            redact_id(data.get("name"), appliance_id), redact_id(appliance_id),
            app_type, len(created_modes), created_modes,
        )
    elif app_type == APPLIANCE_HW:
        # Heat-pump water heater (#113): experimental, only when the schema declares
        # the boost parameter the app's toggle writes, and not on the M7B/M8B/M11
        # series, whose rules are not rebuilt.
        settings = (getattr(appliance, "commands", None) or {}).get("settings")
        parameters = getattr(settings, "parameters", None) or {}
        series = appliance_series(appliance)
        if experimental and "boostStatus" in parameters and controls_supported(series):
            found.append(HonHeatPumpBoostSwitch(coordinator, appliance_id, client))
        # Its sterilization schedule (block 5): experimental, plain m7/m8 only, with
        # the four keys the app always sends together.
        if experimental and schedule_writes_supported(appliance, HPWH_STERILIZATION_KEYS):
            found.append(HonHeatPumpSterilizationSwitch(coordinator, appliance_id, client))
    else:
        _LOGGER.debug("Switch debug: appliance id=%s ignored, type=%s", redact_id(appliance_id), app_type)
    return found


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    # FIX: consistent access to the hass.data[DOMAIN][entry_id]["coordinator"] structure
    entry_data = hass.data[DOMAIN][entry.entry_id]
    coordinator = entry_data["coordinator"]
    # `.get`, like the light and fan platforms: a missing client leaves the READ half
    # of every switch working, while a KeyError here would take the whole platform
    # down, account debug toggles included. The write path already refuses without
    # one, with a localized error.
    client = entry_data.get("client")
    entities = []
    for appliance_id, data in coordinator_data_map(coordinator).items():
        try:
            entities.extend(
                _appliance_switches(
                    coordinator,
                    appliance_id,
                    data,
                    client,
                    bool((getattr(entry, "options", None) or {}).get(CONF_ENABLE_EXPERIMENTAL, False)),
                )
            )
        except Exception:  # noqa: BLE001 - one appliance must not cost the rest
            _LOGGER.exception(
                "Switch debug: appliance id=%s contributed no switches",
                redact_id(appliance_id),
            )
    # Account-level debug switches (one set per config entry, independent of the
    # appliances): they mirror the two persisted toggles of the Options flow.
    sw_version = entry_data.get("integration_version")
    entities.append(
        HonDebugSwitch(
            entry,
            CONF_ENABLE_DEBUG,
            sw_version,
            translation_key="debug_logging",
            icon="mdi:bug",
        )
    )
    entities.append(
        HonDebugSwitch(
            entry,
            CONF_ENABLE_MQTT_DEBUG,
            sw_version,
            translation_key="mqtt_realtime_debug",
            icon="mdi:radio-tower",
        )
    )
    async_add_entities(entities)

class HonHeatPumpBoostSwitch(HonBaseEntity, SwitchEntity):
    """Boost of the heat-pump water heater (#113), gated like the app's toggle."""

    _attr_translation_key = "boost"
    _attr_icon = "mdi:rocket-launch"

    def __init__(self, coordinator, appliance_id: str, client=None) -> None:
        super().__init__(coordinator, appliance_id, client)
        self._attr_unique_id = f"{appliance_id}_boost_switch"

    @property
    def is_on(self) -> bool | None:
        value = hpwh_code(self._get_attr("boostStatus"))
        return None if value is None else value == "1"

    async def async_turn_on(self, **kwargs) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._set(False)

    async def _set(self, on: bool) -> None:
        raise_refusal(boost_block(self._get_attr, turning_on=on))
        await async_dispatch_patch(
            self.hass, self._hon_client, self._appliance, boost_patch(on)
        )
        await self._async_request_command_refresh()


class HonHeatPumpSterilizationSwitch(HonBaseEntity, SwitchEntity):
    """The anti-legionella schedule of the heat-pump water heater (block 5).

    `sterilizationStatus`, sent with the other three sterilization keys from the
    shadow, as the app always sends them (apk2 decomp.txt:4592313-4592337). The
    cycle running now is the `sterilization_running` binary, not this.
    """

    _attr_translation_key = "sterilization_schedule"
    _attr_icon = "mdi:bacteria-outline"

    def __init__(self, coordinator, appliance_id: str, client=None) -> None:
        super().__init__(coordinator, appliance_id, client)
        self._attr_unique_id = f"{appliance_id}_sterilization_schedule"

    @property
    def is_on(self) -> bool | None:
        value = hpwh_code(self._get_attr("sterilizationStatus"))
        return None if value is None else value == "1"

    async def async_turn_on(self, **kwargs) -> None:
        await self._set("1")

    async def async_turn_off(self, **kwargs) -> None:
        await self._set("0")

    async def _set(self, status: str) -> None:
        async with schedule_lock(
            self._coordinator_store(HPWH_SCHEDULE_LOCK_STORE), self._appliance_id
        ):
            patch = sterilization_write(
                self._get_attr,
                settings_parameters(self._appliance),
                "sterilizationStatus",
                status,
            )
            await async_dispatch_patch(self.hass, self._hon_client, self._appliance, patch)
        await self._async_request_command_refresh()


# A paused end-of-cycle tumbling on the washers. The app's `getApplianceStatus`
# (apk2 decomp.txt @1022970-1023016) reads PAUSE on an HQD washer-dryer whose
# `machMode` is END_MODE (7), whose phase is TUMBLING (`prPhase` 20 on the HQD table)
# and whose `pause` is '1'. Seen on a real HQD washer: a Pause from Home Assistant in
# phase 20 stops the tumbling, the push turns `pause` 0 -> 1 and `machMode` stays 7.
# `pause` alone is no evidence: it stays '1' after a Stop and at rest (`machMode` 1).
_PAUSED_TUMBLING_TYPES = frozenset({"WM", "WD"})
_PAUSED_TUMBLING_MODE = "7"
_PAUSED_TUMBLING_PHASE = "20"


class HonWashingMachinePauseSwitch(HonBaseEntity, SwitchEntity):
    """Switch to pause / resume the washer program."""

    _attr_icon = "mdi:pause-circle"

    def __init__(self, coordinator, appliance_id: str, client=None) -> None:
        super().__init__(coordinator, appliance_id, client)
        self._attr_unique_id = f"{appliance_id}_pause"
        self._attr_translation_key = "pause"
        _LOGGER.debug("Switch debug: initialized '%s' id=%s", redact_id(self._attr_unique_id, appliance_id), redact_id(appliance_id))

    @property
    def is_on(self) -> bool:
        val = self._get_attr(WM_ATTR_STATUS, "0")
        # machMode 3 = PAUSE_MODE (2 = EXECUTION/running) per the app's MachineMode enum.
        is_paused = str(val) == "3" or self._tumbling_paused(val)
        _LOGGER.debug(
            "Switch debug: is_on '%s' id=%s machMode=%s -> %s",
            redact_id(self._attr_unique_id, self._appliance_id),
            redact_id(self._appliance_id),
            val,
            is_paused,
        )
        return is_paused

    def _tumbling_paused(self, mach_mode) -> bool:
        """True while the end-of-cycle tumbling of a washer is paused (see above)."""
        if self._appliance_data.get("type") not in _PAUSED_TUMBLING_TYPES:
            return False
        return (
            normalize_code(mach_mode) == _PAUSED_TUMBLING_MODE
            and normalize_code(self._get_attr("prPhase")) == _PAUSED_TUMBLING_PHASE
            and normalize_code(self._get_attr("pause")) == "1"
        )

    async def _send_pause_command(self, command_name: str, pause_value: str) -> None:
        appliance = self._appliance
        client = self._hon_client
        if not appliance or not client:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="appliance_or_client_unavailable",
            )
        _LOGGER.debug(
            "Switch debug: sending pause command '%s' value=%s id=%s commands=%s",
            command_name,
            pause_value,
            redact_id(self._appliance_id),
            _command_names(appliance),
        )
        # Rollback state: the pause param is mutated in memory before send; on a send
        # failure restore it so the switch does not report a local pause/resume the
        # cloud never accepted until the next poll. Populated inside _inner.
        restore_pause: dict = {}
        try:
            def _do():
                async def _inner():
                    commands = getattr(appliance, "commands", None)
                    commands = commands if isinstance(commands, dict) else {}
                    command = commands.get(command_name)
                    if not command:
                        raise RuntimeError(f"Command '{command_name}' not found")
                    params = getattr(command, "parameters", {})
                    _LOGGER.debug(
                        "Switch debug: command '%s' params before=%s",
                        command_name,
                        _param_snapshot(params),
                    )
                    if isinstance(params, dict) and "pause" in params:
                        pause_param = params["pause"]
                        # Snapshot only the pause param (shared helper, keyed dict form)
                        # so a send failure restores it without re-firing rules.
                        restore_pause["params"] = params
                        restore_pause["snap"] = snapshot_params({"pause": pause_param})
                        previous = getattr(pause_param, "value", None)
                        pause_param.value = pause_value
                        _LOGGER.debug(
                            "Switch debug: pause parameter set to %s (previous=%s)",
                            pause_value,
                            previous,
                        )
                    else:
                        _LOGGER.debug(
                            "Switch debug: command '%s' without pause parameter; sending unchanged",
                            command_name,
                        )
                    await command.send()
                    restore_pause.clear()  # sent: nothing to roll back
                    _LOGGER.debug("Switch debug: command '%s' send completed", command_name)
                client.run_command_sync(_inner())

            await self.hass.async_add_executor_job(_do)
            _LOGGER.info("Pause: %s sent", command_name)
            await self._async_request_command_refresh()
        except Exception as err:
            restore_params(restore_pause.get("params"), restore_pause.get("snap", {}))
            _LOGGER.error("Pause %s: Error: %s", command_name, err, exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err

    async def async_turn_on(self, **kwargs) -> None:
        await self._send_pause_command("pauseProgram", "1")

    async def async_turn_off(self, **kwargs) -> None:
        await self._send_pause_command("resumeProgram", "0")


class HonAirPurifierSwitch(HonBaseEntity, SwitchEntity):
    """Air purifier 0/1 toggle written as a sparse settings patch.

    NOT a HonSettingsSwitch subclass: that class applies the value to the whole
    `settings` command and sends it, which would restate every sibling setting.
    This one dispatches a patch carrying its own field alone.

    Never gated on power: a lock and a beep setting are meaningful and changeable
    with the purifier stopped.
    """

    entity_description: HonAirPurifierSwitchDescription

    def __init__(
        self,
        coordinator,
        appliance_id: str,
        description: HonAirPurifierSwitchDescription,
        capabilities: AirPurifierCapabilities,
        client=None,
    ) -> None:
        super().__init__(coordinator, appliance_id, client)
        self.entity_description = description
        self._capabilities = capabilities
        self._attr_translation_key = description.key
        self._attr_unique_id = f"{appliance_id}_{description.key}"
        if description.icon:
            self._attr_icon = description.icon
        _LOGGER.debug(
            "Switch debug: initialized purifier switch '%s' id=%s param=%s",
            description.key, redact_id(appliance_id), description.param,
        )

    @property
    def is_on(self) -> bool | None:
        raw = self._get_attr(self.entity_description.param)
        if raw is None:
            return None
        return raw_text(raw) == "1"

    async def async_turn_on(self, **kwargs) -> None:
        await self._dispatch("1")

    async def async_turn_off(self, **kwargs) -> None:
        await self._dispatch("0")

    async def _dispatch(self, value: str) -> None:
        """Send this toggle's intent, then refresh.

        The intent is built INSIDE the try so a value the live schema rejects
        surfaces as the same localized command error as a transport failure.
        """
        appliance = self._appliance
        client = self._hon_client
        if not appliance or not client:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="appliance_or_client_unavailable",
            )
        description = self.entity_description
        try:
            patch = ap_patch(
                description.action, self._capabilities, value=value
            )
            _LOGGER.debug(
                "Switch debug: purifier %s=%s id=%s",
                description.param, value, redact_id(self._appliance_id),
            )
            await async_dispatch_patch(self.hass, client, appliance, patch)
            await self._async_request_command_refresh()
        except HomeAssistantError:
            raise
        except Exception as err:
            _LOGGER.error(
                "Purifier switch: set %s=%s failed: %s",
                description.param, value, err, exc_info=True,
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err


class HonHoodPowerSwitch(HonBaseEntity, SwitchEntity):
    """Cooker hood power: the lit-or-dark control panel, `onOffStatus`.

    NOT the extraction fan, which is its own entity on `windSpeed`. The hood has
    three states, not two -- panel dark, panel lit with the fan stopped, panel lit
    with the fan running -- and while the panel is dark the device ignores every
    speed and light command it receives without even beeping. This switch owns the
    first axis; `fan.HonHoodFan` owns the second. `hood.py`'s module docstring
    carries the evidence.

    TWO COMMANDS, ONE PER DIRECTION, which is why this is a class and not a
    `HonSettingsSwitchDescription` row:

    * ON  -> `startProgram` with no values of ours at all. The dispatcher adds the
      one field the live schema marks mandatory, `onOffStatus`, pinned to "1" by
      the schema, so the body is a bare wake-up: the panel lights and whatever
      speed and light the hood remembers come back, and nothing we did not ask for
      is written. This is the one hood action the official app has no exact
      equivalent for -- it never sends `onOffStatus` alone -- because the app has
      no "wake the panel" button; its user taps the glass instead.
    * OFF -> `stopProgram` carrying `windSpeed` and `lightStatus` at the zeroes the
      schema pins them to, plus the mandatory `onOffStatus`. That is byte-for-byte
      the payload this hood's own `commandHistory` shows it accepted AND executed,
      and it is the only proven-executed command in the whole dossier. Switching
      the hood off switches its light off too: the device declares those values
      itself, they are not a choice of ours.

    Both directions are sparse patches through the transactional dispatcher, built
    by `hood.hood_patch` so the `programName` suppression cannot be forgotten.
    """

    _attr_translation_key = "power"
    _attr_icon = "mdi:power"

    @staticmethod
    def supports(appliance) -> bool:
        """True when this hood declares both halves of the power axis.

        Gated on the write schema rather than on the reported attribute: a hood that
        publishes `onOffStatus` but cannot be told to change it would ship a switch
        that reads correctly and does nothing, which is the one failure mode a
        capability gate exists to prevent.

        The two halves are gated differently on purpose. The ON side needs the
        parameter itself, because without it `startProgram` cannot say "wake up".
        The OFF side needs only the COMMAND: `stopProgram` pins its own values, so
        whatever it declares is what switching off means on that hood, and
        `async_turn_off` names only the parameters it finds rather than assuming
        this specimen's three.
        """
        if command_param(appliance, HOOD_START_COMMAND, HOOD_POWER_PARAM) is None:
            return False
        commands = getattr(appliance, "commands", None)
        return isinstance(commands, dict) and HOOD_STOP_COMMAND in commands

    def __init__(self, coordinator, appliance_id: str, client=None) -> None:
        super().__init__(coordinator, appliance_id, client)
        self._attr_unique_id = f"{appliance_id}_power"
        _LOGGER.debug(
            "Switch debug: initialized hood power switch id=%s",
            redact_id(appliance_id),
        )

    @property
    def is_on(self) -> bool | None:
        # The bare shadow attribute, which this hood publishes alongside the dotted
        # per-command mirrors. Unknown rather than off when it is missing: a hood
        # that stopped reporting its own power flag has not told us it is off.
        raw = self._get_attr(HOOD_POWER_PARAM)
        if raw is None:
            return None
        return str(raw) == "1"

    async def async_turn_on(self, **kwargs) -> None:
        await self._dispatch(
            "turn_on",
            hood_patch(HOOD_START_COMMAND, {}, action="hood_power_on"),
        )

    async def async_turn_off(self, **kwargs) -> None:
        # Only the zeroes this hood's OWN `stopProgram` declares. The reporting hood
        # declares all three, so the payload is byte-for-byte the one its command
        # history shows it executed; a hood declaring fewer -- the minimal
        # `{onOffStatus}` shape is perfectly ordinary in this cloud, and a hood with
        # no lamp is a device family this platform already gates for -- gets the
        # subset it understands instead of a `ValueError` from the dispatcher, which
        # would surface as a command error and leave the switch stuck on. The
        # mandatory `onOffStatus` is added by the dispatcher either way, so the
        # command is never empty.
        values = {
            name: "0"
            for name in (HOOD_SPEED_PARAM, HOOD_LIGHT_PARAM)
            if command_param(self._appliance, HOOD_STOP_COMMAND, name) is not None
        }
        await self._dispatch(
            "turn_off",
            hood_patch(HOOD_STOP_COMMAND, values, action="hood_power_off"),
        )

    async def _dispatch(self, action: str, patch: CommandPatch) -> None:
        appliance = self._appliance
        client = self._hon_client
        if not appliance or not client:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="appliance_or_client_unavailable",
            )
        try:
            _LOGGER.debug(
                "Switch debug: hood power %s id=%s command=%s values=%s",
                action,
                redact_id(self._appliance_id),
                patch.command_name,
                dict(patch.values),
            )
            await async_dispatch_patch(self.hass, client, appliance, patch)
            await self._async_request_command_refresh()
        except HomeAssistantError:
            raise
        except Exception as err:
            _LOGGER.error("Hood power switch: %s failed: %s", action, err, exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err


class HonRefModeSwitch(HonBaseEntity, SwitchEntity):
    """One fridge boost mode, on its own axis: Auto-set, Super Cool, Super Freeze, Holiday.

    Each of these is a SEPARATE register on the appliance, not one of four values of a
    single one. Two can run at once -- Auto-set with Super Cool is the combination the
    reporter of #93 described from the app -- and the catalogue permits it by construction,
    because every startProgram category writes exactly one parameter and never clears
    another. `_REF_MODE_SWITCHES` above carries the evidence.

    TWO COMMANDS, ONE PER DIRECTION, which is why this is a class and not a settings-switch
    row -- the same reason HonHoodPowerSwitch is a class, and this follows its shape:

    * ON  -> `async_send_program(program)`. Setting the program SWAPS the active
      `startProgram` command to the selected category, and that category's schema is what
      supplies the single mandatory `<flag> = "1"` and the whole `ancillaryParameters`
      block (programFamily/zone/remoteActionable/remoteVisible) that the official app also
      sends. We name nothing: the body is the category's own. NOT a `CommandPatch` with the
      `program` selector key, and this is not a style preference -- `_prepare` puts every
      key of `patch.values` into `requested_order` (`command_dispatch.py`) and thence into
      the payload, with no exclusion for the selector, so `program` would travel to the
      cloud inside `parameters`, a field the app never sends, AND rewrite
      `appliance.commands` permanently on the way (`hood.py`, "WHAT NO HOOD WRITE MAY
      NAME"). The alternative does not exist either: without the selector a patch can only
      name parameters of the ALREADY-ACTIVE category, so on a fridge sitting on `auto_set`
      a patch naming `quickModeZ1` raises `Unknown parameters` before it reaches the wire.
    * OFF -> one SPARSE `CommandPatch` on `stopProgram` carrying this mode's flag ALONE.
      On every REF schema seen (the #93 dump, `apk/dump/ref_10136/commands.json`, and the
      decomp fixture `3495902`) all four flags are `mandatory: 0` and the command declares
      no `programRules`, so `_prepare` adds nothing: the body is exactly `{<flag>: "0"}`,
      byte-for-byte the `stopProgram` the OFFICIAL app is recorded sending in
      `apk/dump/ref_10136/attributes.json`. The full-command send that `select.ref_program`
      still uses serialises all four zeroes instead, which is how switching one mode off
      switched three others off -- the defect this class exists to remove.

    A model is free to disagree with both of those, and we let it: a `stopProgram` that
    marks a sibling flag mandatory, or that carries `programRules` cascading onto one, will
    put that sibling in the body at the value the DEVICE pinned. That is the schema
    speaking, and filtering it would be us overruling the appliance. No observed REF does
    either; the regression test pins the one-key body against the #93 schema, so what is
    guaranteed is that OUR code cannot reintroduce the four-flag reset.

    NO OPTIMISTIC STATE. `is_on` is the bare shadow flag and nothing else; neither direction
    writes what it hopes the answer will be. What does move before the next poll is the
    engine's own reconciliation of a command the cloud ACCEPTED -- `sync_payload_to_params`
    after the dispatcher's commit point for the off, and `sync_command_to_params` inside the
    sender for the on -- and both are followed by `_async_request_command_refresh`, which
    re-reads the device. On a FAILED write neither the refresh nor the state change happens:
    the entity keeps reporting what the appliance last said, which is the honest answer
    while a command is being refused.
    """

    @staticmethod
    def supports(appliance, description: HonRefModeSwitchDescription) -> bool:
        """True when this fridge declares BOTH directions of this one mode.

        Delegates to `ref_programs.flag_codes`, which applies the two write-schema gates
        together: the program code must be in the device's LIVE `startProgram` enum (the
        ON), and the matching parameter must be declared by `stopProgram` (the OFF). One
        function, because `has_replacement_controls` consults the same one to decide
        whether `select.ref_program` steps aside -- a private copy here could drift and
        leave a fridge with neither control.

        Gated on the two WRITE schemas and deliberately NOT on the reported attribute. A
        read gate looks at the shadow as it stood at SETUP, and a fridge that was
        disconnected when Home Assistant restarted publishes nothing -- which would
        silently remove four CONTROLS until the next reload, i.e. "the fridge was offline
        at boot, therefore Super Cool can no longer be switched on". A control that cannot
        be read is worth having; a control that vanishes because the appliance was asleep
        is not. Both observed REF shadows publish all four flags
        (`apk/analysis/deep/ref-active-program-detection.md`), so the read gate could only
        ever subtract a working switch, and `is_on` returning None is the same honest
        unknown HonHoodPowerSwitch already ships.

        The two halves are independent on purpose. A fridge declaring `super_cool` and
        `super_freeze` but a `stopProgram` that carries only `quickModeZ1` gets ONE switch:
        a mode we can start and never stop would be strandable from Home Assistant, leaving
        the user to walk to the appliance. A fridge with no `stopProgram` at all gets none,
        which is the same line `HonRefProgramSelect.supports_appliance` already draws.
        """
        return description.program in flag_codes(appliance)

    def __init__(
        self,
        coordinator,
        appliance_id: str,
        description: HonRefModeSwitchDescription,
        client=None,
    ) -> None:
        super().__init__(coordinator, appliance_id, client)
        self._desc = description
        self._attr_translation_key = description.key
        self._attr_unique_id = f"{appliance_id}_{description.key}"
        self._attr_icon = description.icon
        _LOGGER.debug(
            "Switch debug: initialized fridge mode switch '%s' id=%s program=%s flag=%s",
            redact_id(self._attr_unique_id, appliance_id),
            redact_id(appliance_id),
            description.program,
            description.flag,
        )

    @property
    def is_on(self) -> bool | None:
        # The bare shadow flag, which is the ONLY running-mode signal a fridge publishes:
        # there is no program-identity field on any REF read path and the official app
        # derives its own dashboard chips from these same four booleans
        # (`apk/analysis/deep/ref-active-program-detection.md`, channel 1). Unknown rather
        # than off when the reading is missing, exactly as HonHoodPowerSwitch decides it:
        # a fridge that stopped reporting the flag has not told us the mode is off, and an
        # entity that claims "off" invites an automation to "fix" it.
        raw = self._get_attr(self._desc.flag)
        if raw is None:
            return None
        return str(raw) == "1"

    async def async_turn_on(self, **kwargs) -> None:
        # No idle guard. Starting a mode that is already running is a no-op on the
        # appliance, while a guard would read the CACHED flag -- which is stale for a mode
        # someone switched off at the panel -- and swallow a command the user asked for.
        # (The hood's fan does guard its off, for the opposite reason: there the write has
        # a side effect, waking a dark panel. Here neither direction has one.)
        await self._send(
            "turn_on",
            lambda appliance, client: async_send_program(
                self.hass, client, appliance, self._desc.program
            ),
        )

    async def async_turn_off(self, **kwargs) -> None:
        await self._send(
            "turn_off",
            lambda appliance, client: async_dispatch_patch(
                self.hass,
                client,
                appliance,
                CommandPatch(
                    STOPPROGRAM,
                    {self._desc.flag: "0"},
                    action=f"{self._desc.key}_off",
                ),
            ),
        )

    async def _send(self, action: str, build) -> None:
        """Run one direction's sender, then re-read the device.

        `build` is a FACTORY and not an awaitable, for two reasons. The two directions do
        not share a sender -- on goes through the program sender, off through the
        transactional dispatcher -- so there is no single object to pass; and building the
        awaitable inside the try is what makes a value the live schema rejects surface as
        the same localized command error as a transport failure, without leaving an
        un-awaited coroutine behind when the availability guard fires first.
        """
        appliance = self._appliance
        client = self._hon_client
        if not appliance or not client:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="appliance_or_client_unavailable",
            )
        try:
            _LOGGER.debug(
                "Switch debug: fridge mode %s '%s' id=%s program=%s flag=%s",
                action,
                self._desc.key,
                redact_id(self._appliance_id),
                self._desc.program,
                self._desc.flag,
            )
            await build(appliance, client)
            await self._async_request_command_refresh()
        except HomeAssistantError:
            raise
        except Exception as err:
            _LOGGER.error(
                "Fridge mode switch: %s '%s' failed: %s",
                action, self._desc.key, err, exc_info=True,
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err


class _WrittenValueData(ExtraStoredData):
    """The value Home Assistant last wrote to an unsynced settings key, kept for the next start."""

    def __init__(self, written: str) -> None:
        self.written = written

    def as_dict(self) -> dict[str, str]:
        return {"written": self.written}


class HonSettingsSwitch(HonBaseEntity, SwitchEntity, RestoreEntity):
    """Boolean switch on a parameter of the `settings` command.

    Serves the air conditioner toggles, the wine-cooler interior light and the cooker
    hood's light and delayed switch-off: all write a 0/1 parameter of the same
    `settings` command and read it back from the shadow via _get_attr, except a key the
    engine never syncs from the shadow (the AC `echoStatus`, issue #152), which is read
    from the `settings` command instead (see `_readback`) and whose last written value
    survives a restart (see `async_added_to_hass`). They differ only in the write
    CHANNEL, which `HonSettingsSwitchDescription.sparse_command` selects and
    `_set_param` branches on once -- see that class for why the hood and the wine
    cooler cannot use the full-group sender the air conditioner needs.
    """

    def __init__(self, coordinator, appliance_id: str, description: HonSettingsSwitchDescription, client=None) -> None:
        super().__init__(coordinator, appliance_id, client)
        self._desc = description
        # The value this switch last wrote, kept only for a key the engine never syncs
        # from the shadow: the one thing that can put it back after a restart.
        self._written: str | None = None
        self._attr_translation_key = description.key
        self._attr_unique_id = f"{appliance_id}_{description.key}"
        if description.icon:
            self._attr_icon = description.icon
        _LOGGER.debug(
            "Switch debug: initialized settings switch '%s' id=%s param=%s",
            redact_id(self._attr_unique_id, appliance_id), redact_id(appliance_id), description.param,
        )

    def _unsynced(self) -> bool:
        return shadow_unsynced(self._appliance_data.get("type"), self._desc.param)

    async def async_added_to_hass(self) -> None:
        # Issue #152: the AC `echoStatus` shadow never follows the unit, so after a
        # restart the `settings` command holds the schema default, and the next send
        # (a temperature, another switch) would write it back to the unit. The value
        # Home Assistant last wrote goes back into the command first; a value it never
        # wrote is not invented.
        if self._unsynced():
            last = await self.async_get_last_extra_data()
            written = (last.as_dict() if last is not None else {}).get("written")
            param = settings_param(self._appliance, self._desc.param)
            if written in ("0", "1") and param is not None:
                try:
                    param.value = written
                    self._written = written
                except ValueError:
                    _LOGGER.debug(
                        "Switch debug: %s=%s not restored id=%s",
                        self._desc.param, written, redact_id(self._appliance_id),
                    )
        await super().async_added_to_hass()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        return _WrittenValueData(self._written) if self._written is not None else None

    @property
    def is_on(self) -> bool | None:
        # Read the mirrored shadow value only, except a key the shadow never follows (the
        # AC `echoStatus`, #152), read from the command that holds Home Assistant's last
        # write, kept across a restart (see `_readback`). A settings-command param that the
        # device does not mirror into the shadow is refreshed only at load time / by our own
        # writes (sync_params_to_command skips shadow-absent keys), so falling back to the
        # command value would manufacture a confidently-stale state; honest unknown (None)
        # is correct. The real WC/AC mirror lightStatus, so this returns a value in practice.
        # A value other than 0/1 is unknown too: read as off it would turn into on once
        # the switch is inverted (the AC key beep, #152).
        raw = self._readback()
        if raw is None or str(raw) not in ("0", "1"):
            return None
        return (str(raw) == "1") != self._desc.inverted

    def _readback(self):
        """The raw value the switch state is read from, or None when unknown.

        The shadow attribute (via _get_attr) for every parameter, except a key the
        engine never syncs from the shadow (`shadow_unsynced`; issue #152: the AC
        `echoStatus`, whose shadow stays frozen after a delivered write). That key is
        read from the `settings` command, which holds what Home Assistant last wrote,
        kept across a restart, or the schema default when it never wrote one, and is
        what the next send carries.
        """
        if not self._unsynced():
            return self._get_attr(self._desc.param)
        param = settings_param(self._appliance, self._desc.param)
        return getattr(param, "value", None) if param is not None else None

    async def async_turn_on(self, **kwargs) -> None:
        await self._set_param("0" if self._desc.inverted else "1")

    async def async_turn_off(self, **kwargs) -> None:
        await self._set_param("1" if self._desc.inverted else "0")

    async def _set_param(self, value: str) -> None:
        appliance = self._appliance
        client = self._hon_client
        if not appliance or not client:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="appliance_or_client_unavailable",
            )
        param = self._desc.param
        sparse_command = self._desc.sparse_command
        try:
            _LOGGER.debug(
                "Switch debug: settings set %s=%s id=%s sparse=%s",
                param, value, redact_id(self._appliance_id), sparse_command,
            )
            if sparse_command is None:
                # Air conditioner: the whole `settings` group goes out,
                # windDirection* sanitized on the way. On an AC the flags the app
                # switches together go with it (ac_command.AC_FLAG_COMPANIONS).
                patch = {param: value}
                if self._appliance_data.get("type") == APPLIANCE_AC:
                    patch = with_flag_companions(appliance, param, value)
                await async_send_settings(self.hass, client, appliance, patch)
                if self._unsynced():
                    self._written = value
            else:
                # Cooker hood and wine cooler: this parameter alone (plus whatever
                # the live schema marks mandatory, which on both is nothing). `action` is
                # what the command diagnostics record the intent under; the
                # appliance type travels beside it, so the key needs no prefix.
                await async_dispatch_patch(
                    self.hass,
                    client,
                    appliance,
                    CommandPatch(
                        sparse_command,
                        {param: value},
                        action=f"set_{self._desc.key}",
                    ),
                )
            await self._async_request_command_refresh()
        except HomeAssistantError:
            raise
        except Exception as err:
            _LOGGER.error("Settings switch: set error %s=%s: %s", param, value, err, exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err


class HonAcEcoModeSwitch(HonBaseEntity, SwitchEntity):
    """The air conditioner's Eco mode, as the hOn app drives it (see `ac_eco.py`).

    Not the `eco` switch above, which writes `echoStatus` (issue #152). This one starts
    the programme the unit runs again (`iot_<mode>` from the shadow `machMode`, the
    climate entity's own path), with `ancillaryParameters.ecoMode` and, on, the values
    the app writes with it. Created when one programme lists `ecoMode`; available while
    the unit is on and its current programme lists it, so a toggle never powers the
    unit on.
    """

    KEY = "eco_mode"
    _attr_translation_key = "eco_mode"
    _MODE_KEYS = ("machMode", "tempSel", "windSpeed", "windDirectionHorizontal",
                  "windDirectionVertical")

    def __init__(self, coordinator, appliance_id: str, client=None) -> None:
        super().__init__(coordinator, appliance_id, client)
        self._attr_unique_id = f"{appliance_id}_{self.KEY}"
        self._attr_icon = "mdi:leaf"

    @staticmethod
    def supports(appliance) -> bool:
        return any_program_declares_eco(appliance)

    def _program(self) -> str | None:
        if str(self._get_attr("onOffStatus")) != "1":
            return None
        return current_program(self._appliance, self._get_attr("machMode"))

    @property
    def available(self) -> bool:
        return super().available and self._program() is not None

    @property
    def is_on(self) -> bool | None:
        shadow = {key: self._get_attr(key) for key in self._MODE_KEYS}
        return eco_shown(self._appliance, shadow)

    async def async_turn_on(self, **kwargs) -> None:
        await self._send(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._send(False)

    async def _send(self, on: bool) -> None:
        appliance = self._appliance
        client = self._hon_client
        if not appliance or not client:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="appliance_or_client_unavailable",
            )
        try:
            # The programme follows the unit's power and mode, which a command still
            # awaiting its answer is about to change: chosen outside the turn, Eco undid
            # a mode change and started again a unit being turned off (PR #162 review).
            async with action_turn(appliance):
                program = self._program()
                if program is None:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="program_not_supported",
                        translation_placeholders={"program": self.KEY},
                    )
                # The unit's current settings, the key beep as Home Assistant set it
                # (issues #152 and #160), read when the start goes out, then the eco
                # values on top. Off gives the setpoint, fan and louvres back to the
                # programme's own values.
                extra = eco_overrides(program_category(appliance, program), on)
                keep = () if on else ECO_VALUE_KEYS
                overrides = program_settings(appliance, program, extra=extra, keep=keep)
                # `extra` and `keep`, not `overrides`: walking it here would try the
                # values on Home Assistant's loop instead of the client's.
                _LOGGER.debug(
                    "Switch debug: eco mode %s -> startProgram %s extra=%s keep=%s id=%s",
                    on, program, extra, keep, redact_id(self._appliance_id),
                )
                await async_send_program(self.hass, client, appliance, program, overrides)
            await self._async_request_command_refresh()
        except HomeAssistantError:
            raise
        except Exception as err:
            _LOGGER.error("Eco mode switch: send error: %s", err, exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
                translation_placeholders={"error": str(err)},
            ) from err


class HonProgramOptionSwitch(HonProgramOptionEntity, SwitchEntity):
    """Boolean program option (extra rinse, prewash, sterilization, ...) buffered onto
    the startProgram command; the real send happens on the "Start program" button."""

    def __init__(
        self,
        coordinator,
        appliance_id: str,
        description: HonProgramOptionSwitchDescription,
        client=None,
    ) -> None:
        super().__init__(coordinator, appliance_id, description.param, client)
        self._desc = description
        self._attr_translation_key = description.key
        self._attr_unique_id = f"{appliance_id}_opt_{description.key}"
        if description.icon:
            self._attr_icon = description.icon
        self._attr_entity_registry_enabled_default = description.enabled_default
        # Resolve on/off tokens from the device schema: off = "0" (or the lowest value), on =
        # the first value that is not off. Handles plain 0/1 AND value-pair ranges such as
        # antiCreaseTime[0,360]. Re-resolved per SELECTED program (issue #98): a program that
        # offers a different pair -- antiCreaseTime[0,360] on one, [0,180] on another -- must
        # buffer ITS token, not the one the merged superset happened to be widest on.
        self._off = "0"
        self._on = "1"
        self._tokens_param = None
        self._tokens_built = False
        self._refresh_tokens()
        _LOGGER.debug(
            "Switch debug: init option switch '%s' id=%s param=%s off=%s on=%s",
            redact_id(self._attr_unique_id, appliance_id),
            redact_id(appliance_id),
            description.param,
            self._off,
            self._on,
        )

    def _refresh_tokens(self) -> None:
        """Re-resolve the on/off tokens when the selected program changes the parameter.

        Memoized on the resolved parameter OBJECT (``is``, not id(), and the reference keeps
        it alive) exactly as the option select's map cache is."""
        param = self._selected_option_param()
        if self._tokens_built and param is self._tokens_param:
            return
        self._tokens_param = param
        self._tokens_built = True
        choices = option_choices(param) if param is not None else []
        self._off = "0" if "0" in choices else (choices[0] if choices else "0")
        self._on = next((c for c in choices if c != self._off), "1")

    @property
    def is_on(self) -> bool | None:
        raw = self._current_raw()
        if raw is None:
            return None
        self._refresh_tokens()
        return normalize_code(raw) != self._off

    async def async_turn_on(self, **kwargs) -> None:
        self._refresh_tokens()
        self._buffer(self._on)

    async def async_turn_off(self, **kwargs) -> None:
        self._refresh_tokens()
        self._buffer(self._off)


class HonDebugSwitch(HonAccountEntity, SwitchEntity):
    """Persistent debug toggle, mirrored to ``entry.options``.

    ``is_on`` reads ``entry.options`` (single source of truth); turning it on/off
    persists the option via ``async_update_entry``, which fires the options update
    listener in ``__init__`` so the log levels are re-applied live (no reload). An
    entry update listener keeps the switch in sync when the same option is changed
    from the Options flow or the Reset button.

    Admin-only: the option it writes drives process-global log levels, so the
    entity route is gated the same way the log-level services are (see
    ``_async_assert_admin``).
    """

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        entry,
        option_key: str,
        sw_version: str | None = None,
        *,
        translation_key: str,
        icon: str,
    ) -> None:
        super().__init__(entry, translation_key, sw_version)
        self._option_key = option_key
        self._attr_translation_key = translation_key
        self._attr_icon = icon

    @property
    def is_on(self) -> bool:
        return bool(self._entry_options.get(self._option_key, False))

    async def async_turn_on(self, **kwargs) -> None:
        await self._async_assert_admin()
        await self._async_set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_assert_admin()
        await self._async_set(False)

    async def _async_assert_admin(self) -> None:
        """Admin gate, mirroring async_register_admin_service on the entity route.

        Both toggles end in ``logging.getLogger().setLevel()``, which is global to
        the Python process, and the two log-level services are already admin-only.
        ``switch.turn_on`` carries no admin gate in Home Assistant, so without this
        check any authenticated non-admin could reach the same capability from the
        entity. Home Assistant sets the entity context to the calling service call
        before the handler runs, so ``_context.user_id`` is the caller; a call with
        no user attached (automation, internal) is trusted, exactly as the helper
        does. The Reset debug button stays open on purpose: it only turns the
        toggles off, which is not a privileged capability.
        """
        context = getattr(self, "_context", None)
        user_id = getattr(context, "user_id", None)
        if not user_id:
            return
        user = await self.hass.auth.async_get_user(user_id)
        if user is None or not user.is_admin:
            _LOGGER.debug(
                "Switch debug: non-admin user denied on '%s' (entry=%s)",
                self._option_key,
                getattr(self._entry, "entry_id", None),
            )
            raise Unauthorized(context=context)

    async def _async_set(self, value: bool) -> None:
        options = self._entry_options
        if bool(options.get(self._option_key, False)) == value:
            return
        _LOGGER.debug(
            "Switch debug: debug toggle '%s' -> %s (entry=%s)",
            self._option_key,
            value,
            getattr(self._entry, "entry_id", None),
        )
        self.hass.config_entries.async_update_entry(
            self._entry, options={**options, self._option_key: value}
        )
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._entry.add_update_listener(self._async_entry_updated)
        )

    async def _async_entry_updated(self, hass, entry) -> None:
        self.async_write_ha_state()
