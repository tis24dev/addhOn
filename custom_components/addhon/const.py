# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Constants for the Haier hOn Extended integration."""

DOMAIN = "addhon"
# The Repairs notice of a changed appliance list, one per entry: prefix + entry_id
# (__init__._start_inventory_watch, repairs.py).
INVENTORY_ISSUE_PREFIX = "inventory_changed_"

# Supported platforms
PLATFORMS = ["climate", "sensor", "binary_sensor", "switch", "select", "button", "number", "fan", "water_heater", "date", "time", "event"]

# Update interval in seconds
# NOTE: the initial setup + first fetch takes ~22s on a slow cloud.
# 60s gives enough margin without stressing the Haier API.
SCAN_INTERVAL = 60

# hOn appliance types
APPLIANCE_AC = "AC"       # Air conditioner
APPLIANCE_WM = "WM"       # Washing Machine
APPLIANCE_TD = "TD"       # Tumble Dryer
APPLIANCE_WD = "WD"       # Washer-dryer
APPLIANCE_AP = "AP"       # Air purifier
APPLIANCE_LC = "LC"       # Laundry Centre: a washer (WM) and a dryer (TD) under one MAC (#124)

# --- Tier 2: read-only types --------------------------------------------------
# Additional types exposed as read-only sensors. The parameters come from the
# official app mapping but are NOT validated on real devices (none of the test
# devices are of these types): for this reason the sensors of these types are
# CAPABILITY-GATED (see sensor.py / binary_sensor.py), so they only show up if the
# device actually reports the attribute. Some codes are aliases of the same set
# (FR/FRE as REF, HOB as IH) because, depending on the model/enroll, the cloud may
# return one or the other.
APPLIANCE_REF = "REF"     # Refrigerator / fridge-freezer
APPLIANCE_FR  = "FR"      # Fridge (icon-map alias)
APPLIANCE_FRE = "FRE"     # Freezer
APPLIANCE_OV  = "OV"      # Oven
APPLIANCE_DW  = "DW"      # Dishwasher
APPLIANCE_WC  = "WC"      # Wine cooler
APPLIANCE_IH  = "IH"      # Induction hob
APPLIANCE_HOB = "HOB"     # Hob (alias)
APPLIANCE_HO  = "HO"      # Hood
APPLIANCE_KT  = "KT"      # Coffee machine / kettle
APPLIANCE_WH  = "WH"      # Water heater
APPLIANCE_HW  = "HW"      # Heat-pump water heater (the app's HPWH, issue #113)
APPLIANCE_AW  = "AW"      # Air-to-water heat pump (the app's ATW, issue #158)
APPLIANCE_RVC = "RVC"     # Robot vacuum cleaner

# The types whose `startProgram` carries a CATALOGUE of programmes: a program select,
# explicit Start/Stop buttons, a delayed start and the programme-option controls all hang
# off this one tuple.
#
# It used to be APPLIANCE_WASH_GROUP and hold the laundry family only, and that name was
# the reason the dishwasher got nothing (issue #106): the gate asked "is this a washer"
# when the question every consumer really means is "does this appliance declare a
# programme catalogue". A dishwasher answers yes -- the XS 6B0S3FSB of #106 carries 45
# startProgram categories, the same shape the washer does -- and the capability checks
# downstream (`"startProgram" in commands`, the settable-option gate) were already written
# against the command schema, never against the type. The family check simply ran first.
#
# Membership stays a TYPE list rather than becoming a pure capability probe on purpose: a
# fridge and a cooker hood also declare `startProgram`, and theirs are preset buttons and
# a sparse on/off command respectively, each with a control model of its own (ref_programs,
# hood.py). A type joins here only once its catalogue has been read on a real appliance.
APPLIANCE_PROGRAM_GROUP = (APPLIANCE_WM, APPLIANCE_TD, APPLIANCE_WD, APPLIANCE_DW)

# Names of the parameters that, in hOn commands, carry the program code/name.
# Shared between the select (options source + choice) and the "Start program"
# button (applies the chosen program to startProgram).
PROGRAM_PARAM_NAMES = ("program", "prCode")

# Key of the volatile store (kept on the coordinator) that holds the program
# chosen by the select but not yet started; the "Start program" button applies it
# to startProgram. The single shared source of truth between select.py and button.py.
PROGRAM_PENDING_STORE = "pending_programs"

# Key of the volatile store (kept on the coordinator) holding the last ACTIVE
# air-purifier mode observed or selected per appliance. Shape: {appliance_id: raw}.
# Only the modes writable from both purifier states are ever stored, so the
# off-state sentinel (machMode=0) and the undeclared allergen mode (3) can never
# become the value a later "turn on" replays. Volatile on purpose: after a reload
# the fan falls back to the deterministic Auto default.
AP_LAST_MODE_STORE = "ap_last_modes"

# Key of the volatile store (kept on the coordinator) that holds the writable
# program OPTIONS (spin/temp/dry level/extra rinses/delayed start/...) chosen on the
# option entities but not yet started. Shape: {appliance_id: {param: value_str}}.
# Parallel to PROGRAM_PENDING_STORE: the option entities (switch/select/number) buffer
# here, and the "Start program" button applies them to the startProgram command and
# clears them on a successful send (see program_options.py / button.py). Discussion #35.
PROGRAM_PENDING_OPTIONS = "pending_options"

# Which link of `HonProgramOptionEntity._current_raw` gave each option entity's value on
# its last read (issue #138), for the diagnostics dump alone. Shape:
# {appliance_id: {param: source}}; sources are pending, prescribed, cycle, shadow,
# command, none.
PROGRAM_OPTION_SOURCES = "program_option_sources"

# --- Program-option label maps (discussion #35) -------------------------------
# Labels ONLY (machine keys for the select state translations); the legal VALUE set is
# ALWAYS read from the device's startProgram schema, never hardcoded (a model exposes
# only a slice -- e.g. the user's dryer shows dryLevel[12,13,14], tempLevel[2,3,4]).
# Values are the decompiled-app codes. dryLevel semantics are NOT stable across classes
# (value 1 = EXTRA_DRY on WM/WD but IRON_DRY on TD), so it is TYPE-GATED with two maps.
DRY_LEVEL_LABELS_WM = {
    "1": "extra_dry",
    "2": "cupboard",
    "3": "iron_dry",
    "4": "hang_dry",
    "5": "smart_dry",
    "6": "wool_dry",
}  # decomp case 300 (WM/WD)
DRY_LEVEL_LABELS_TD = {
    "1": "iron_dry",
    "2": "hang_dry",
    "3": "cupboard",
    "4": "extra_dry",
    "12": "iron_dry",
    "13": "ready_to_wear",
    "14": "cupboard",
    "15": "extra_dry",
}  # decomp case 53 (TD)
TEMP_LEVEL_LABELS = {"1": "minimum", "2": "low", "3": "medium", "4": "high"}
DIRTY_LEVEL_LABELS = {"1": "little", "2": "normal", "3": "very"}
STEAM_LEVEL_LABELS = {"0": "no_steam", "1": "cotton", "2": "delicate", "3": "synthetic"}
# Dishwasher basket selector (issue #106). All four names are the app's own:
# `getDiverterLevelLabel` (decomp.txt:5037045) maps "0" to `OTHER_OPTIONS.OFF` and
# 1/2/6 to `...DIVERTER_UPPER` / `_LOWER` / `_BOTH`. "0" is the default of every
# programme on the XS 6B0S3FSB and the usual shadow value, so it stays a choice: without
# it the select read `unknown` whenever no basket was picked (beta2 report).
DIVERTER_LEVEL_LABELS = {"0": "off", "1": "upper", "2": "lower", "6": "both"}
# Unselectable dryLevel sentinels (hasDryLevelValue returns false for ''/'0'/'11'):
# dropped from the select options so they never appear as a choice.
DRY_LEVEL_SENTINELS = ("", "0", "11")
# A washer-dryer keeps "0" as a choice (issue #150): it is how a W+D programme starts
# wash-only. The app reaches it from its W tab or with the drying drawer off, and both
# send `dryLevel '0'` with `dryTime '0'` (apk2 decomp.txt:1363091-1363107; old screen
# @4277166). It is offered only where the programme's own schema lists 0.
DRY_LEVEL_SENTINELS_WD = ("", "11")
DRY_LEVEL_LABELS_WD = {"0": "no_dry", **DRY_LEVEL_LABELS_WM}
# Drying time of a tumble dryer, in minutes (issue #142). A CHG dryer's `dryTime` is an
# index the app labels from a fixed table, `dryTimeOptions` TD (apk2 decomp.txt:996651-996752).
DRY_TIME_LABELS_TD = {
    "1": "30",
    "2": "45",
    "3": "59",
    "4": "70",
    "5": "80",
    "6": "90",
    "7": "100",
    "8": "110",
    "9": "120",
    "10": "130",
    "11": "140",
    "12": "150",
    "13": "160",
    "14": "170",
    "15": "180",
    "16": "190",
    "17": "200",
    "18": "210",
    "19": "220",
}
# A Haier HQD dryer's timer is `dryTimeMM` itself, in minutes: the values its programmes
# offer in hon-test-data (td_1005/1009/1014/1015), and the CHG minutes above, so both
# selects share one set of state labels. A value outside it shows as the raw number.
DRY_TIME_MINUTE_LABELS = {
    minutes: minutes
    for minutes in sorted(
        {*DRY_TIME_LABELS_TD.values(), "10", "15", "20", "25", "35", "40", "50", "55", "60", "75", "95", "105", "135"},
        key=int,
    )
}

# Service to change at runtime the log level of the realtime MQTT channel. By
# default the reconnection-attempt noise is silenced (see logging_utils); this
# service re-enables it on demand for debugging. The logger names and the level
# map live in logging_utils.py (testable in isolation).
SERVICE_SET_MQTT_LOG_LEVEL = "set_mqtt_log_level"

# Service to raise/lower at runtime the debug of the integration and of the native
# hOn client loggers useful for discovery/polling. MQTT stays handled by the dedicated
# service above so as not to turn the realtime noise back on when investigating an
# empty device list.
SERVICE_SET_LOG_LEVEL = "set_log_level"
ATTR_LEVEL = "level"

# Domain-wide service that forces an immediate cloud poll for ALL loaded config
# entries: the automation-callable equivalent of the per-device "Refresh now"
# button. Global to the domain (no target, no fields), registered once.
SERVICE_REFRESH = "refresh"

# Entity service of the heat-pump water heater (block 5): writes its eco windows the
# way the app does. Registered by the water_heater platform, experimental only.
SERVICE_SET_ECO_SCHEDULE = "set_eco_schedule"

# Identifier suffix of the synthetic per-account "diagnostics" device, whose
# DeviceInfo `base_entity.account_device_info` builds as
# `{(DOMAIN, f"{entry.entry_id}{ACCOUNT_DEVICE_SUFFIX}")}`.
#
# It lives HERE, and not next to the only function that builds it, because a
# second module has to recognise the same identifier:
# `__init__.async_remove_config_entry_device` must REFUSE to delete that device,
# and it never appears in `coordinator.data` (it is not an appliance), so the
# snapshot comparison that rejects every live appliance cannot see it. const.py
# is the one module both can import without dragging the entity layer into the
# setup module, and sharing the literal is what keeps the two halves from
# drifting apart -- a renamed suffix would otherwise silently re-offer the
# Delete button on the account's diagnostics device.
ACCOUNT_DEVICE_SUFFIX = "_diagnostics"

# Option keys (entry.options) of the two debug toggles exposed in the
# Configure/Options screen of the integration. They persist across restarts and
# are applied on the fly (see _apply_debug_options in __init__). enable_debug ->
# integration logger to DEBUG (NOTSET when off); enable_mqtt_debug -> realtime MQTT
# logger to DEBUG (silenced to WARNING when off). The two toggles are independent.
CONF_ENABLE_DEBUG = "enable_debug"
CONF_ENABLE_MQTT_DEBUG = "enable_mqtt_debug"
# Third toggle of the same screen and NOT a debug one: it creates the entities
# whose meaning is inferred from incomplete evidence (a single observed raw value,
# a mapping never reproduced on hardware), so they stay absent on a default
# installation. Unlike the debug toggles it changes WHICH entities exist rather
# than a log level, so it is the only option that reloads the entry (see
# _async_options_updated in __init__). Entity unique IDs never encode the support
# level, so an experimental entity can be promoted without changing identity.
CONF_ENABLE_EXPERIMENTAL = "enable_experimental"
# Temporary config-flow field. It enables one bounded sign-in trace and is stripped
# before credentials are validated or persisted.
CONF_AUTH_DIAGNOSTICS = "auth_diagnostics"
# Entry data: which sign-in the entry uses ("salesforce" when absent, or "ciam";
# client/transport/values.py). New entries and reauths write "ciam" (decision of
# 2026-12-01); entries without the key stay on Salesforce.
CONF_AUTH_BACKEND = "auth_backend"

# --- Air conditioner attributes -----------------------------------------------
# Confirmed from the diagnostics of the AS35PBPHRA-PRE device
AC_ATTR_MODE         = "settings.machMode"
AC_ATTR_TEMP         = "settings.tempSel"
# Parameter NAMES inside the "settings" command (write side), distinct from the
# dotted attribute paths above (read side): used to read the device's real
# range/enum schema for the climate entity (setpoint range, hvac/fan modes).
AC_TEMP_PARAM        = "tempSel"
AC_MODE_PARAM        = "machMode"
AC_FAN_PARAM         = "windSpeed"
# Bare power-flag parameter NAME inside the "settings" command (distinct from the
# dotted read-side AC_ATTR_ON_OFF below). It is present in `settings` ONLY on the
# settings-based AC write model (e.g. AS35PBPHRA-PRE); its ABSENCE is the signal of
# the program-based write model (e.g. AD71S2SM3FA(H)) whose power/mode go through
# startProgram/stopProgram instead. Used as the write-path capability gate.
AC_ON_OFF_PARAM      = "onOffStatus"
# tempIndoor / tempOutdoor are DIRECT attributes (not in settings), confirmed from diagnostics
AC_ATTR_CURRENT_TEMP     = "tempIndoor"
AC_ATTR_OUTDOOR_TEMP     = "tempOutdoor"
AC_ATTR_HUMIDITY_INDOOR  = "humidityIndoor"          # Ambient humidity (sensor reading)
AC_ATTR_HUMIDITY_SEL     = "settings.humiditySel"   # Target humidity (user setpoint)
AC_ATTR_FAN_SPEED    = "settings.windSpeed"
# Vertical swing. windDirectionVertical is an ENUM of POSITIONS, not a bool:
# 2,4,5,6,7 = fixed louver positions, 8 = SWING (oscillation). The device reports
# 0 when off: 0 is NOT among the enumValues, so sending it raises a ValueError in
# the enum setter and the API rejects it, which is the reason swing had been
# disabled. The fix (climate.py): NEVER send 0 (pre-send sanitization) and set
# windDirectionVertical only to allowed values. The real allowed values are read
# at runtime from the parameter's .values (per-device), with
# windDirectionVerticalPositionSequence as the source on the device.
AC_ATTR_SWING_V      = "settings.windDirectionVertical"
AC_ATTR_SWING_H      = "settings.windDirectionHorizontal"
AC_SWING_V_PARAM     = "windDirectionVertical"   # param name in the "settings" command
AC_SWING_H_PARAM     = "windDirectionHorizontal"
AC_SWING_V_ON        = "8"                        # 8 = vertical oscillation
AC_SWING_MODE_ON     = "on"
AC_SWING_MODE_OFF    = "off"
AC_ATTR_ON_OFF       = "settings.onOffStatus"
AC_ATTR_COMPRESSOR_FREQ = "compressorFrequency"
AC_ATTR_TOTAL_ENERGY = "totalElectricityUsed"
AC_ATTR_POWER = "acInput"                 # Power drawn right now (W), #147
# Air quality (direct attributes, confirmed on Roberto's AC)
AC_ATTR_PM25        = "pm2p5ValueIndoor"   # Indoor PM2.5 (µg/m³)
AC_ATTR_CO2         = "co2ValueIndoor"     # Indoor CO2 (ppm)
AC_ATTR_CH2O        = "ch2oValueIndoor"    # Indoor formaldehyde (mg/m³)

# AC mode mapping -> HA
# Values accepted by the device: [0, 1, 2, 4, 6]
AC_MODE_MAP = {
    "0": "auto",
    "1": "cool",
    "2": "dry",
    "4": "heat",      # FIXED: "4"=HEAT confirmed from AS35PBPHRA-PRE
    "6": "fan_only",  # FIXED: "6"=FAN confirmed from AS35PBPHRA-PRE
}
AC_MODE_MAP_REVERSE = {v: k for k, v in AC_MODE_MAP.items()}

# Fan speed map (confirmed: windSpeed in settings)
# windSpeed enum (app mapFanSpeedTitle): 1=high, 2=medium(mid), 3=low, 5=auto.
# There is NO value 0 (the device rejects writing 0); auto is 5.
AC_FAN_MAP = {
    "5": "auto",
    "3": "low",
    "2": "medium",
    "1": "high",
}
AC_FAN_MAP_REVERSE = {v: k for k, v in AC_FAN_MAP.items()}

# --- Program-based AC write model (e.g. AD71S2SM3FA(H)) ------------------------
# Two AC write models exist in the hOn fleet:
#   1) settings-based (AS35PBPHRA-PRE): the `settings` command carries onOffStatus +
#      machMode, so power/mode are written directly into `settings`.
#   2) program-based (AD71S2SM3FA(H)): the `settings` command has NO onOffStatus (and
#      no machMode power semantics); power/mode are driven by a startProgram command
#      (program enum + onOffStatus fixed "1") for ON and a stopProgram (onOffStatus
#      fixed "0") for OFF.
# This map routes an HA HVAC mode to the startProgram program code for model (2). Keys
# are the SAME HA mode strings AC_MODE_MAP already produces, so it composes with the
# read side. FAN_ONLY (HVACMode.FAN_ONLY.value == "fan_only") special-cases to
# "iot_fan", NOT "iot_fan_only" -- a naive "iot_" + mode.value would be wrong. OFF is
# handled via stopProgram (not a program), so it is intentionally not a key here.
AC_PROGRAM_MAP = {
    "auto": "iot_auto",
    "cool": "iot_cool",
    "dry": "iot_dry",
    "heat": "iot_heat",
    "fan_only": "iot_fan",
}
# turn_on (resume last mode) uses this program on the program-based model. It is not
# an HVAC-mode key: HA TURN_ON means "resume", which the device maps to simple-start.
AC_PROGRAM_SIMPLE_START = "iot_simple_start"

# --- AC fan-direction position selects (discussion #37) -----------------------
# windDirectionVertical / windDirectionHorizontal are PER-MODEL position ENUMS. The two
# axes are SYMMETRIC: each is a set of fixed louver positions plus exactly ONE oscillation
# value. The app's own label fns (verified against the decompiled control flow):
#   VERTICAL  (getVerticalFanDirectionLabel, decomp.txt:2533064-2533104):
#       8         -> VERTICAL_SWING ; 2,4,5,6,7 -> VERTICAL_FIXED (angles)
#       1,3       -> HEALTH_AIR_FLOW (in the setter enum of the AS35SBBHRA-MB,
#                    AS50SDBHRA-MB and AS25SBBHRA-MB, enum 1-8, issue #147 dumps)
# App 2.33.5 names four vertical positions, "Smart Air Flow" (apk3 decomp.txt:1025686-
# 1025716): 1 ceiling, 3 carpet, 5 boost, 9 surround (9 is in no dump yet). Only the
# translated text carries the names: the options stay "1", "3", "9" and "position_5",
# which automations use.
#   HORIZONTAL (getHorizontalFanDirectionLabel, decomp.txt:2532971-2532976):
#       7         -> HORIZONTAL_SWING ; any other (0,3,4,5,6) -> HORIZONTAL_FIXED
# So the single swing value is 8 on the vertical axis and 7 on the horizontal axis; every
# OTHER value is a fixed position. (decomp control flow: horizontal pre-loads FIXED and
# only the val===7 fall-through assigns SWING; default/stopProgram horizontal = 0 = a
# fixed neutral position, i.e. NOT swinging.) The app collapses every fixed angle to a
# single "fixed" caption and cannot supply per-angle labels, so we mint our own STABLE
# per-value keys, keeping the one named semantic the app exposes per axis (the swing
# value). These are LABEL maps ONLY (raw firmware value -> machine key for the select
# state translations); the LEGAL value set is ALWAYS read live from the per-model enum,
# never hard-coded (AS68PDAHRA vertical=[2,4,5,6,7,8] but AS35RBAHRA-3=[2,4,5,6,8] -- no 7;
# AS68PDAHRA horizontal is typology=fixed [0] = no control). The maps are a SUPERSET: only
# keys whose raw value is in the live enum become options, and a live value absent from the
# map falls back to its raw number (forward-safe, mirrors HonProgramOptionSelect; firmware
# may also report a horizontal value outside the setter enum, e.g. 2 @decomp shadow
# fixture, which then reads as unknown rather than a false map). Vertical and horizontal use
# SEPARATE translation_keys so the overlapping numbers 4/5/6/7 -- and each axis' own "swing"
# key -- live in disjoint state blocks and never collide.
FAN_DIR_V_LABELS = {
    "1": "1",
    "2": "position_2",
    "3": "3",
    "4": "position_4",
    "5": "position_5",
    "6": "position_6",
    "7": "position_7",
    "8": "swing",
    "9": "9",
}
FAN_DIR_H_LABELS = {
    "0": "position_0",
    "3": "position_3",
    "4": "position_4",
    "5": "position_5",
    "6": "position_6",
    "7": "swing",
}

# --- Washing machine attributes -----------------------------------------------
# Confirmed from the diagnostics of the HW80-B14959TU1IT device
WM_ATTR_STATUS        = "machMode"
WM_ATTR_REMAINING     = "remainingTimeMM"
WM_ATTR_PROGRAM       = "prCode"
WM_ATTR_PROGRAM_NAME  = "programName"              # Textual program name (e.g. "Cotone")
WM_ATTR_PROGRAM_PHASE = "prPhase"                  # Cycle phase (prewash/wash/rinse/spin)
WM_ATTR_TEMP          = "temp"                     # FIXED: "tempLevel" does NOT exist on the device
WM_ATTR_SPIN_SPEED    = "spinSpeed"
WM_ATTR_TOTAL_WASH    = "totalWashCycle"
WM_ATTR_TOTAL_WATER   = "totalWaterUsed"
WM_ATTR_TOTAL_ENERGY  = "totalElectricityUsed"
WM_ATTR_CURRENT_ENERGY = "currentElectricityUsed"  # Energy of the current cycle
WM_ATTR_CURRENT_WATER  = "currentWaterUsed"         # Water of the current cycle
WM_ATTR_ON_OFF        = "onOffStatus"
WM_ATTR_DOOR          = "doorLockStatus"            # Door lock (0=unlocked, 1=locked)
WM_ATTR_DOOR_OPEN     = "doorStatus"                # Physical door (0=closed, 1=open)
WM_ATTR_ERRORS        = "errors"

# --- Tumble dryer attributes (TD) ---------------------------------------------
# The tumble dryer does NOT expose totalWashCycle; the cycle counter comes from
# programsCounter (statistics container). Confirmed on the HD100-C367GU1-IT device.
TD_ATTR_CYCLES = "programsCounter"

# --- Washing machine / tumble dryer states ------------------------------------
# Authoritative MachineMode enum from the app (decomp `MachineMode`): the washing
# group uses the same codes as MACHINE_MODE_MAP below. The previous table here was
# miscoded (e.g. 2->"paused" while 2 is EXECUTION/running, and "half_load" is a
# program option, not a machine state). Translation namespace stays "state".
WM_STATE_MAP = {
    "0": "idle",
    "1": "selection",
    "2": "running",
    "3": "paused",
    "4": "delayed_start",
    "5": "delayed_start_running",
    "6": "error",
    "7": "finished",
    "8": "test",
    "9": "stopped",
    "10": "keep_fresh",
}

# --- Additional sensors/binary for the washing group --------------------------
# Keys CONFIRMED live on Roberto's devices: washing machine HW80-B14959TU1IT and
# tumble dryer HD100-C367GU1-IT. They are direct attributes (not in settings).
WM_ATTR_DIRT_LEVEL       = "dirtyLevel"          # selected soil level (1..3)
WM_ATTR_DRY_LEVEL        = "dryLevel"            # dryness level (WD/TD)
WM_ATTR_LOADING          = "loadingPercentage"  # drum load %
WM_ATTR_DELAY            = "delayTime"           # configured start delay (minutes)
WM_ATTR_DELAY_STATUS     = "delayStatus"         # > 0 while a delayed start waits (#131)
# Binary sensor (0/1). Door/door-lock already defined above: WM_ATTR_DOOR_OPEN
# (doorStatus, door open) and WM_ATTR_DOOR (doorLockStatus, door locked).
WM_ATTR_CHILD_LOCK       = "lockStatus"          # control lock (child safety)
WM_ATTR_DRUM_CLEAN       = "drumCleaning"        # recommended drum-cleaning cycle
WM_ATTR_FILTER_CLEAN     = "filterCleaning"      # recommended filter cleaning
WM_ATTR_DRY_CLEAN_NEEDED = "dryCleaningNeeded"   # recommended condenser cleaning

# Cycle phase (prPhase, raw numeric attribute). The maps translate prPhase ->
# an ENUM machine key (rendered per-language via the sensor state translations);
# washing machine/washer-dryer and tumble dryer use distinct tables. Values not
# in the map -> None (the sensor reports "unknown").
WASHING_PHASE_MAP = {
    "0": "ready",
    "1": "washing",
    "2": "washing",
    "3": "phase_skip",
    "4": "rinsing",
    "5": "rinsing",
    "6": "rinsing",
    "7": "drying",
    "8": "phase_skip",
    "9": "steam",
    "10": "ready",
    "11": "spinning",
    "12": "weighing",
    "14": "washing",
    "15": "washing",
    "16": "washing",
    "20": "rotation_start",
    "24": "refresh",
    "29": "rotation_start",
}
# Washers and washer-dryers on the HQD platform (#112). The app reads a table of its own
# there, `prPhaseToWashingPhaseSuperDrum` (apk2 decomp.txt:1003829-1003905, chosen by
# `isPlatformHqd` in `getAppliancePhaseFromParameters` @1361186): 3 is a spin, 17-18 are
# rinses, and 19/20/26 are phases the standard table does not have. "phase_skip" in both
# tables is the app's SKIP_PHASE, shown as the previous number's phase (sensor.wash_phase).
WASHING_PHASE_MAP_HQD = {
    "0": "ready",
    "1": "washing",
    "2": "washing",
    "3": "spinning",
    "4": "rinsing",
    "5": "rinsing",
    "6": "rinsing",
    "7": "drying",
    "8": "phase_skip",
    "9": "steam",
    "10": "ready",
    "11": "spinning",
    "12": "weighing",
    "13": "weighing",
    "14": "washing",
    "15": "washing",
    "16": "washing",
    "17": "rinsing",
    "18": "rinsing",
    "19": "scheduled",
    "20": "tumbling",
    "24": "refresh",
    "25": "washing",
    "26": "heating",
    "27": "washing",
    "29": "rotation_start",
    "30": "weighing",
}
TUMBLE_DRYER_PHASE_MAP = {
    "0": "ready",
    "1": "heating",
    "2": "drying",
    "3": "cooling",
    "13": "cooling",
    "14": "drying",
    "15": "drying",
    "16": "cooling",
    "18": "rotation",
    "19": "drying",
    "20": "drying",
}
# The Laundry Centre (#124) reads a pair of phase tables of its own: the app's
# `prPhaseToLCWMPhase` (apk2 decomp.txt:1003605-1003687) for the washer and
# `prPhaseToLCTDPhase` (@1003688-1003719) for the dryer. Both map onto the phase
# names the existing tables already use; a number the app does not list is absent
# here too, so the sensor reads unknown rather than inventing a phase. The app calls
# the dryer's 3 `HEAT_STROKE`; it is "heating" here, the nearest name we have.
LC_WASHING_PHASE_MAP = {
    "0": "ready",
    "1": "weighing",
    "2": "weighing",
    "3": "washing",
    "4": "heating",
    "5": "washing",
    "6": "washing",
    "7": "spinning",
    "8": "rinsing",
    "9": "rinsing",
    "10": "spinning",
    "11": "spinning",
    "12": "drying",
    "13": "drying",
    "14": "ready",
    "15": "scheduled",
    "16": "tumbling",
    "17": "drying",
    "18": "ready",
    "19": "ready",
    "20": "steam",
    "21": "washing",
    "22": "washing",
    "23": "washing",
    "24": "washing",
    "25": "drying",
    "26": "washing",
}
LC_TUMBLE_DRYER_PHASE_MAP = {
    "0": "ready",
    "2": "cooling",
    "3": "heating",
    "4": "drying",
    "5": "cooling",
    "7": "cooling",
    "8": "drying",
    "9": "drying",
    "10": "drying",
    "11": "drying",
}

# --- value->machine-key maps for the Tier 2 types (read-only) -----------------
# Decodings of the hOn enums into ENUM machine keys for the sensors of the
# additional types (rendered per-language via the sensor state translations).
# Values not in the map -> None (handled by the value_fn in sensor.py).

# Authoritative app machMode (0-10), used by the types that share MachineMode
# (oven, dishwasher, ...). Kept as a SEPARATE dict from WM_STATE_MAP (currently
# identical content) so the two stay on distinct translation_keys ("machine_mode"
# vs "state") and can diverge per appliance family without affecting each other.
MACHINE_MODE_MAP = {
    "0": "idle",
    "1": "selection",
    "2": "running",
    "3": "paused",
    "4": "delayed_start",
    "5": "delayed_start_running",
    "6": "error",
    "7": "finished",
    "8": "test",
    "9": "stopped",
    "10": "keep_fresh",
}

# Dishwasher salt / rinse-aid level (saltStatus / rinseAidStatus).
DW_LEVEL_MAP = {
    "0": "ok",
    "1": "low",
    "2": "critical",
    "3": "empty",
}

# Water heater phase (prPhase -> reduced EnumWaterHeaterPhase).
WH_PHASE_MAP = {
    "0": "ready",
    "1": "heating",
    "2": "holding",
}

# Robot vacuum state (prPhase/machMode -> RVCMachModes).
RVC_STATE_MAP = {
    "0": "waiting",
    "1": "auto_cleaning",
    "2": "spot_cleaning",
    "3": "paused",
    "4": "full_and_go",
    "5": "cleaning_completed",
    "6": "charging",
}

# Robot suction power (power).
RVC_POWER_MAP = {
    "0": "auto",
    "1": "turbo",
    "2": "quiet",
}

# Washing-machine stain type (stainType -> app StainTypes enum; codes from the
# decompiled app, aligned with Andre0512/hon). 0 = none selected. Rendered
# per-language via the sensor state translations; unmapped codes -> None.
STAIN_TYPE_MAP = {
    "0": "none",
    "1": "wine",
    "2": "grass",
    "3": "soil",
    "4": "blood",
    "5": "milk",
    "6": "cooking_oil",
    "7": "tea",
    "8": "coffee",
    "9": "chocolate",
    "10": "lip_gloss",
    "11": "curry",
    "12": "milk_tea",
    "13": "chili_oil",
    "14": "blue_ink",
    "15": "color_pencil",
    "16": "shoe_cream",
    "17": "oil_pastel",
    "18": "blueberry",
    "19": "sweat",
    "20": "egg",
    "21": "ketchup",
    "22": "baby_food",
    "23": "soy_sauce",
    "24": "bean_paste",
    "25": "chili_sauce",
    "26": "fruit",
}
