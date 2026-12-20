# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Golden + behavioral test of the native engine CLUSTER (commands/command_loader/
rules/program). It used to be differential vs pyhOn; with `_vendor/` deleted it is
golden (native output proven == pyhOn at checkpoint 5a) + behavioral pins.

Covers: load_commands + sync on the real dump; send-path (prStr/programRules); a
rich synthetic dataset (favourites, multi-program+ids, recover, zone>0,
program selection); rules on synthetic fixtures (incl. .triggers);
Protocol.
"""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from copy import copy
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _golden import REPO, frozen, install_stubs, normalize  # noqa: E402

install_stubs()
_DUMP = REPO / "tests" / "fixtures" / "ref_10136"

from custom_components.addhon.client import factory  # noqa: E402
from custom_components.addhon.client.engine.commands import HonCommand as NaCommand  # noqa: E402
from custom_components.addhon.client.engine.rules import HonRuleSet  # noqa: E402
from custom_components.addhon.client import interfaces  # noqa: E402
from custom_components.addhon.command_dispatch import (  # noqa: E402
    CommandDispatcher,
    CommandPatch,
)

NaAppliance = factory._native_engine_appliance_cls()


def _load(name: str):
    return json.loads((_DUMP / name).read_text(encoding="utf-8"))


class FakeApi:
    def __init__(self, *, favourites=None) -> None:
        self.sent: list = []
        self._favourites = favourites or []

    async def load_commands(self, a):
        return _load("commands.json")

    async def load_favourites(self, a):
        return list(self._favourites)

    async def load_command_history(self, a):
        return _load("command_history.json")

    async def load_attributes(self, a):
        return _load("attributes.json")

    async def load_statistics(self, a):
        return _load("statistics.json")

    async def load_maintenance(self, a):
        return _load("maintenance.json")

    async def send_command(
        self, appliance, name, params, ancillary, category, *, wire_command=None, energy_label=True,
        program_label=None,
    ):
        self.sent.append((name, dict(params), dict(ancillary), category))
        return True


class DictApi(FakeApi):
    def __init__(self, commands, history=None, favourites=None, attributes=None) -> None:
        super().__init__(favourites=favourites)
        self._commands = commands
        self._history = history or []
        self._attributes = attributes or {"shadow": {"parameters": {}}}

    async def load_commands(self, a):
        return json.loads(json.dumps(self._commands))

    async def load_command_history(self, a):
        return json.loads(json.dumps(self._history))

    async def load_attributes(self, a):
        return json.loads(json.dumps(self._attributes))

    async def load_statistics(self, a):
        return {}

    async def load_maintenance(self, a):
        return {}


_INFO = {"applianceTypeName": "REF", "applianceModelId": 10136, "macAddress": "aa-bb"}


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _snap_param(p) -> dict:
    s = {"key": p.key, "category": p.category, "typology": p.typology,
         "mandatory": p.mandatory, "group": p.group, "value": p.value,
         "intern_value": p.intern_value, "values": list(p.values)}
    if hasattr(p, "min") and hasattr(p, "max") and hasattr(p, "step"):
        s["min"], s["max"], s["step"] = p.min, p.max, p.step
    if hasattr(p, "ids"):
        try:
            s["ids"] = dict(p.ids)
        except Exception as e:
            s["ids"] = f"<{type(e).__name__}>"
    if hasattr(p, "triggers"):
        s["triggers"] = p.triggers
    return s


def _snap_command(c) -> dict:
    return {"name": c.name, "category": c.category, "setting_keys": sorted(c.setting_keys),
            "categories": sorted(c.categories),
            "parameters": {k: _snap_param(p) for k, p in sorted(c.parameters.items())},
            "parameter_value": c.parameter_value, "parameter_groups": c.parameter_groups,
            "mandatory_parameter_groups": c.mandatory_parameter_groups,
            "available_settings": {k: _snap_param(p) for k, p in sorted(c.available_settings.items())},
            "data_keys": sorted(c.data)}


def _snap_appliance(a) -> dict:
    return {"commands": {n: _snap_command(c) for n, c in sorted(a.commands.items())},
            "additional_data_keys": sorted(a.additional_data), "options": a.options,
            "available_settings": sorted(a.available_settings),
            "settings": {k: _snap_param(p) for k, p in sorted(a.settings.items())},
            "command_parameters": a.command_parameters}


# --- rich synthetic dataset ---
def _prog(pr_code: str) -> dict:
    return {"description": "d", "protocolType": "MQTT", "parameters": {
        "prCode": {"typology": "fixed", "category": "command", "mandatory": 1, "fixedValue": pr_code},
        "prStr": {"typology": "fixed", "category": "command", "mandatory": 1, "fixedValue": "x"},
        "tempSel": {"typology": "range", "category": "command", "mandatory": 0,
                    "defaultValue": "5", "minimumValue": "2", "maximumValue": "8", "incrementValue": "1"}}}


_RICH_COMMANDS = {
    "applianceModel": {"options": {}},
    "settings": {"setParameters": {"description": "d", "protocolType": "MQTT", "parameters": {
        "tempSel": {"typology": "range", "category": "command", "mandatory": 1,
                    "defaultValue": "5", "minimumValue": "2", "maximumValue": "8", "incrementValue": "1"}}}},
    "startProgram": {
        "PROGRAMS.REF.SUPER_COOL": {**_prog("1"), "ancillaryParameters": {
            "programRules": {"typology": "fixed", "category": "command", "mandatory": 0, "fixedValue": "0"},
            "remoteActionable": {"typology": "fixed", "category": "command", "mandatory": 0, "fixedValue": "1"}}},
        "PROGRAMS.REF.SUPER_FREEZE": _prog("5"),
        "PROGRAMS.REF.iot_auto": {"description": "d", "protocolType": "MQTT", "parameters": {
            "prCode": {"typology": "fixed", "category": "command", "mandatory": 1, "fixedValue": "9"}}}},
    "stopProgram": {"description": "d", "protocolType": "MQTT",
                    "parameters": {"onOff": {"typology": "fixed", "category": "command", "mandatory": 1, "fixedValue": "0"}}},
    "dictionaryId": 1,
}
_RICH_COMMANDS["startProgram"]["PROGRAMS.REF.SUPER_COOL"]["parameters"]["speed"] = {
    "typology": "fixed", "category": "command", "mandatory": 0, "fixedValue": "3"}
_RICH_COMMANDS["startProgram"]["PROGRAMS.REF.SUPER_FREEZE"]["parameters"]["speed"] = {
    "typology": "range", "category": "command", "mandatory": 0,
    "defaultValue": "3", "minimumValue": "1", "maximumValue": "5", "incrementValue": "1"}

_IDS_ORDER_COMMANDS = {"applianceModel": {"options": {}},
                       "startProgram": {"PROGRAMS.REF.BIG": _prog("9"), "PROGRAMS.REF.SMALL": _prog("1")},
                       "dictionaryId": 1}
_MIXEDCASE_COMMANDS = {"applianceModel": {"options": {}},
                       "startProgram": {"PROGRAMS.REF.Mixed_Case": _prog("1")}, "dictionaryId": 1}
_RICH_FAVOURITES = [{"favouriteName": "MyFav",
                     "command": {"commandName": "startProgram", "programName": "PROGRAMS.REF.SUPER_COOL"},
                     "parameters": {"tempSel": "7"}}]
_RICH_HISTORY = [{"command": {"commandName": "startProgram",
                              "parameters": {"program": "PROGRAMS.REF.SUPER_FREEZE", "tempSel": "7"}}}]


def _build(cls, api):
    app = cls(api, dict(_INFO), zone=0)
    _run(app.load_commands())
    return app


def _native_snapshot() -> dict:
    out: dict = {}
    # end-to-end on the real dump + sync
    app = _build(NaAppliance, FakeApi())
    out["dump_load"] = _snap_appliance(app)
    app2 = _build(NaAppliance, FakeApi())
    _run(app2.load_attributes())
    app2.sync_params_to_command("settings")
    out["dump_after_sync"] = _snap_appliance(app2)
    # send settings
    sa = FakeApi()
    app3 = _build(NaAppliance, sa)
    _run(app3.load_attributes())
    _run(app3.commands["settings"].send())
    out["send_settings"] = sa.sent
    # rich dataset
    app4 = _build(NaAppliance, DictApi(_RICH_COMMANDS))
    out["rich_load"] = _snap_appliance(app4)
    out["rich_ids"] = dict(app4.commands["startProgram"].parameters["program"].ids)
    af = _build(NaAppliance, DictApi(_RICH_COMMANDS, favourites=_RICH_FAVOURITES))
    out["rich_favourites_categories"] = sorted(af.commands["startProgram"].categories)
    ah = _build(NaAppliance, DictApi(_RICH_COMMANDS, history=_RICH_HISTORY))
    out["rich_recover"] = _snap_appliance(ah)
    az = NaAppliance(DictApi(_RICH_COMMANDS), dict(_INFO), zone=1)
    _run(az.load_commands())
    out["rich_zone1"] = _snap_appliance(az)
    # send startProgram (prStr/programRules) + only_mandatory
    for label, fn in (("send_start", lambda c: c.send()),
                      ("send_only_mandatory", lambda c: c.send(only_mandatory=True))):
        sapi = DictApi(_RICH_COMMANDS)
        ap = _build(NaAppliance, sapi)
        _run(fn(ap.commands["startProgram"]))
        out[label] = sapi.sent
    # runtime program selection
    ap = _build(NaAppliance, DictApi(_RICH_COMMANDS))
    ap.commands["startProgram"].parameters["program"].value = "super_freeze"
    out["program_selection_category"] = ap.commands["startProgram"].category
    # sorted ids + prStr upper
    aio_ = _build(NaAppliance, DictApi(_IDS_ORDER_COMMANDS))
    out["ids_order"] = list(aio_.commands["startProgram"].parameters["program"].ids.items())
    smix = DictApi(_MIXEDCASE_COMMANDS)
    amix = _build(NaAppliance, smix)
    _run(amix.commands["startProgram"].send())
    out["prstr_mixed"] = smix.sent[0][1]["prStr"]
    # rules
    out["rules"] = _rules_snapshot()
    return out


# --- rules: synthetic fixtures ---
class FakeAppliance:
    def __init__(self) -> None:
        self.zone = 0
        self.options: dict = {}
        self.commands: dict = {}


def _enum(default, values):
    return {"typology": "enum", "category": "command", "mandatory": 0, "defaultValue": default, "enumValues": values}


def _range(default="20", lo="10", hi="40", inc="1"):
    return {"typology": "range", "category": "command", "mandatory": 0,
            "defaultValue": default, "minimumValue": lo, "maximumValue": hi, "incrementValue": inc}


def _rule(rule_dict, kind="fixedValue"):
    return {"category": "rule", kind: rule_dict}


# REAL AC structure (anonymized, from apk/dump/ac_live IOT_COOL): nested extra-condition
# ecoMode + machMode. Validates the `_extra_rules_matches` fix against the app data.
_AC_IOT_COOL = {
    "parameters": {
        "machMode": {"typology": "fixed", "category": "command", "mandatory": 1, "fixedValue": "1"},
        "tempSel": {"typology": "range", "category": "command", "mandatory": 1,
                    "defaultValue": "22", "minimumValue": "16", "maximumValue": "30", "incrementValue": "1"},
        "windSpeed": {"typology": "enum", "category": "command", "mandatory": 1,
                      "defaultValue": "5", "enumValues": [1, 2, 3, 5]},
        "windDirectionHorizontal": {"typology": "enum", "category": "command", "mandatory": 1,
                                    "defaultValue": "0", "enumValues": [0, 3, 4, 5, 6, 7]},
        "windDirectionVertical": {"typology": "enum", "category": "command", "mandatory": 1,
                                  "defaultValue": "5", "enumValues": [2, 4, 5, 6, 8]},
    },
    "ancillaryParameters": {
        "ecoMode": {"typology": "range", "category": "general", "mandatory": 1,
                    "defaultValue": "0", "minimumValue": "0", "maximumValue": "1", "incrementValue": "1"},
        "programRules": {"category": "rule", "mandatory": 0, "typology": "fixed", "fixedValue": {
            "tempSel": {"ecoMode": {"1": {"machMode": {"1": {"fixedValue": "26", "typology": "fixed"},
                                                       "4": {"fixedValue": "20", "typology": "fixed"}}}}},
            "windDirectionHorizontal": {"ecoMode": {"1": {"machMode": {"1|4": {"fixedValue": "4", "typology": "fixed"}}}}},
            "windDirectionVertical": {"ecoMode": {"1": {"machMode": {"1|4": {"fixedValue": "3", "typology": "fixed"}}}}},
            "windSpeed": {"ecoMode": {"1": {"machMode": {"1|4": {"defaultValue": "5", "enumValues": "1|2|3|5", "typology": "enum"}}}}},
        }},
    },
}


# REAL washer-dryer category (apk/decomp.txt:3496065-3496305,
# `PROGRAMS.WM_WD.IOT_WASH_RESISTANT_COLORED`, trimmed to the keys under test).
# `programType` is W+D+S -- a WASH AND DRY program -- and it still ships the
# `dryLevel <- dryOption==0 -> '0'` rule. In the app bundle ALL 72 categories carrying
# that rule are W+D or W+D+S; not one plain-W program has it. So the rule is the
# starting position of the dry switch, NOT a ban on drying: the app decides the
# zeroing from `programType` (`mapCommandParameters` @decomp.txt:1009466-1009483,
# W / W+S only) and leaves dryLevel at its defaultValue for everything else. Issue #99.
_WD_WASH_DRY_REAL = {
    "parameters": {
        "dryLevel": {"typology": "enum", "category": "command", "mandatory": 0,
                     "defaultValue": "1", "enumValues": [0, 1, 3, 4]},
        "dryTime": {"typology": "range", "category": "command", "mandatory": 0,
                    "minimumValue": "1", "maximumValue": "4", "incrementValue": "1"},
        "temp": {"typology": "enum", "category": "command", "mandatory": 1,
                 "defaultValue": "60", "enumValues": [0, 20, 30, 40, 60, 90]},
    },
    "ancillaryParameters": {
        "dryOption": {"typology": "range", "category": "general", "mandatory": 1,
                      "defaultValue": "0", "minimumValue": "0", "maximumValue": "1",
                      "incrementValue": "1"},
        "dryType": {"typology": "fixed", "category": "general", "mandatory": 1, "fixedValue": "C"},
        "programType": {"typology": "fixed", "category": "general", "mandatory": 1,
                        "fixedValue": "W+D+S"},
        "programRules": {"category": "rule", "mandatory": 0, "typology": "fixed", "fixedValue": {
            "dryLevel": {"dryOption": {"0": {"typology": "fixed", "fixedValue": "0"}}},
        }},
    },
}

_RULES = {
    # real AC: ecoMode=1 (with machMode fixed at 1) MUST constrain tempSel/windDir/windSpeed
    "ac_eco_nested": (_AC_IOT_COOL, [("ecoMode", "1")]),
    "fixed_in_range": ({"parameters": {"mode": _enum("cold", ["cold", "hot"]), "temp": _range()},
                        "rules": {"r": _rule({"temp": {"mode": {"hot": {"typology": "fixed", "fixedValue": "30"}}}})}},
                       [("mode", "hot")]),
    "fixed_expand": ({"parameters": {"mode": _enum("cold", ["cold", "hot"]), "temp": _range()},
                      "rules": {"r": _rule({"temp": {"mode": {"hot": {"typology": "fixed", "fixedValue": "55"}}}})}},
                     [("mode", "hot")]),
    "range_shrink": ({"parameters": {"mode": _enum("cold", ["cold", "hot"]), "temp": _range()},
                     "rules": {"r": _rule({"temp": {"mode": {"hot": {"typology": "fixed", "fixedValue": "5"}}}})}},
                    [("mode", "hot")]),
    "enum_target": ({"parameters": {"mode": _enum("cold", ["cold", "hot"]), "fan": _enum("low", ["low", "mid", "high"])},
                     "rules": {"r": _rule({"fan": {"mode": {"hot": {"typology": "enum", "enumValues": "mid|high", "defaultValue": "high"}}}})}},
                    [("mode", "hot")]),
    "fixed_on_enum": ({"parameters": {"mode": _enum("cold", ["cold", "hot"]), "fan": _enum("low", ["low", "mid", "high"])},
                       "rules": {"r": _rule({"fan": {"mode": {"hot": {"typology": "fixed", "fixedValue": "high"}}}})}},
                      [("mode", "hot")]),
    # `mode` DEFAULTS to "cold", one of the two trigger values. Step 0 (construction)
    # therefore leaves temp at 20: rules apply when a value is SET, never on registration
    # (`HonParameter.add_trigger`; issue #99). Step 1 sets mode and pins temp to 30.
    "pipe_split": ({"parameters": {"mode": _enum("cold", ["cold", "hot"]), "temp": _range()},
                    "rules": {"r": _rule({"temp": {"mode": {"cold|hot": {"typology": "fixed", "fixedValue": "30"}}}})}},
                   [("mode", "hot")]),
    "at_strip": ({"parameters": {"mode": _enum("cold", ["cold", "hot"]), "temp": _range()},
                  "rules": {"r": _rule({"temp": {"@mode": {"hot": {"typology": "fixed", "fixedValue": "30"}}}})}},
                 [("mode", "hot")]),
    "self_ref": ({"parameters": {"mode": _enum("cold", ["cold", "hot"]), "temp": _range()},
                  "rules": {"r": _rule({"temp": {"mode": {"hot": {"typology": "fixed", "fixedValue": "@temp"}}}})}},
                 [("mode", "hot")]),
    "scalar": ({"parameters": {"mode": _enum("cold", ["cold", "hot"]), "temp": _range()},
                "rules": {"r": _rule({"temp": {"mode": {"hot": "30"}}})}},
               [("mode", "hot")]),
    "nested_both": ({"parameters": {"mode": _enum("cold", ["cold", "hot"]), "speed": _enum("lo", ["lo", "hi"]), "temp": _range()},
                     "rules": {"r": _rule({"temp": {"mode": {"hot": {"speed": {"hi": {"typology": "fixed", "fixedValue": "35"}}}}}})}},
                    [("speed", "hi"), ("mode", "hot")]),
    "nested_partial": ({"parameters": {"mode": _enum("cold", ["cold", "hot"]), "speed": _enum("lo", ["lo", "hi"]), "temp": _range()},
                        "rules": {"r": _rule({"temp": {"mode": {"hot": {"speed": {"hi": {"typology": "fixed", "fixedValue": "35"}}}}}})}},
                       [("mode", "hot")]),
}


def _rules_snapshot() -> dict:
    out: dict = {}
    for name, (attrs, actions) in _RULES.items():
        c = NaCommand("c", json.loads(json.dumps(attrs)), FakeAppliance())
        steps = [{k: _snap_param(p) for k, p in sorted(c.parameters.items())}]
        for param, value in actions:
            c.parameters[param].value = value
            steps.append({k: _snap_param(p) for k, p in sorted(c.parameters.items())})
        out[name] = steps
    return out


class ClusterGoldenTest(unittest.TestCase):
    def test_native_cluster_matches_golden(self) -> None:
        snap = _native_snapshot()
        self.assertEqual(normalize(snap), frozen("engine_cluster", snap))


class LastCategoryRecoveryTest(unittest.TestCase):
    """The command history must actually restore the last started program.

    These are EXPLICIT assertions, not just a golden row, on purpose. The recovery was
    inert for a long time and the golden happily froze the broken output: `rich_recover`
    was byte-identical to `rich_load`, so nothing failed. A snapshot can only catch a
    change, never a wrong baseline -- these pin the intent, so the behaviour cannot be
    re-frozen broken.

    Root cause of the original defect: `_set_last_category` swapped the category through
    the `command.category` setter, which writes to `appliance.commands`, while
    `HonAppliance.load_commands` adopts the loader's dict only afterwards -- overwriting
    the swap.
    """

    def _recovered(self, history):
        return _build(NaAppliance, DictApi(_RICH_COMMANDS, history=history))

    def test_history_program_selects_that_category(self) -> None:
        app = self._recovered(_RICH_HISTORY)
        self.assertEqual("PROGRAMS.REF.SUPER_FREEZE", app.commands["startProgram"].category)
        self.assertEqual(
            "super_freeze", app.commands["startProgram"].parameters["program"].value
        )

    def test_recovery_differs_from_the_default_category(self) -> None:
        # The regression guard: without the fix these two are identical, because the
        # default (first) category survives the load untouched.
        default = _build(NaAppliance, DictApi(_RICH_COMMANDS))
        self.assertNotEqual(
            default.commands["startProgram"].category,
            self._recovered(_RICH_HISTORY).commands["startProgram"].category,
        )

    def test_an_unknown_program_keeps_the_default(self) -> None:
        # A stale or renamed program in the history must not raise, nor blank the command.
        history = [
            {
                "command": {
                    "commandName": "startProgram",
                    "parameters": {"program": "PROGRAMS.REF.GONE"},
                }
            }
        ]
        default = _build(NaAppliance, DictApi(_RICH_COMMANDS))
        self.assertEqual(
            default.commands["startProgram"].category,
            self._recovered(history).commands["startProgram"].category,
        )

    def test_a_delayed_start_is_not_inherited(self) -> None:
        # Issue #112: the app zeroes `delayTime` when it restarts the last programme, so
        # the recovery must not copy the delay of an app-scheduled start into the next
        # Start from Home Assistant. The other recovered values still come back.
        commands = json.loads(json.dumps(_RICH_COMMANDS))
        commands["startProgram"]["PROGRAMS.REF.SUPER_FREEZE"]["parameters"]["delayTime"] = {
            "typology": "range", "category": "command", "mandatory": 1,
            "defaultValue": "0", "minimumValue": "0", "maximumValue": "1410",
            "incrementValue": "30"}
        history = [{"command": {"commandName": "startProgram", "parameters": {
            "program": "PROGRAMS.REF.SUPER_FREEZE", "tempSel": "7", "delayTime": "150"}}}]
        app = _build(NaAppliance, DictApi(commands, history=history))
        parameters = app.commands["startProgram"].parameters
        self.assertEqual("PROGRAMS.REF.SUPER_FREEZE", app.commands["startProgram"].category)
        self.assertEqual("7", str(parameters["tempSel"].value))
        self.assertEqual("0", str(parameters["delayTime"].value))

    def test_a_delayed_start_is_recovered_as_start_now(self) -> None:
        # PR #118 review: the app writes delayTime "0", not the schema default, so a
        # schema defaulting to a delay must not bring that delay back either.
        commands = json.loads(json.dumps(_RICH_COMMANDS))
        commands["startProgram"]["PROGRAMS.REF.SUPER_FREEZE"]["parameters"]["delayTime"] = {
            "typology": "range", "category": "command", "mandatory": 1,
            "defaultValue": "150", "minimumValue": "0", "maximumValue": "1410",
            "incrementValue": "30"}
        history = [{"command": {"commandName": "startProgram", "parameters": {
            "program": "PROGRAMS.REF.SUPER_FREEZE", "tempSel": "7", "delayTime": "150"}}}]
        app = _build(NaAppliance, DictApi(commands, history=history))
        parameters = app.commands["startProgram"].parameters
        self.assertEqual("PROGRAMS.REF.SUPER_FREEZE", app.commands["startProgram"].category)
        self.assertEqual("7", str(parameters["tempSel"].value))
        self.assertEqual("0", str(parameters["delayTime"].value))

    @staticmethod
    def _app_start(parameters, program_name=None):
        # The hOn app's own starts name no `program`/`category` parameter: the programme
        # travels as the command's top-level `programName` and as its prCode (both issue
        # #112 dumps, 10 of 10 history entries).
        command = {"commandName": "startProgram", "parameters": parameters}
        if program_name is not None:
            command["programName"] = program_name
        return [{"command": command}]

    def test_the_programme_name_wins_over_a_shared_prcode(self) -> None:
        # Issue #112, the Haier washer: prCode 115 belongs to three programmes, so only
        # `programName` tells which one the app started.
        commands = json.loads(json.dumps(_RICH_COMMANDS))
        commands["startProgram"]["PROGRAMS.REF.IOT_FREEZE_A"] = _prog("5")
        commands["startProgram"]["PROGRAMS.REF.IOT_FREEZE_B"] = _prog("5")
        history = self._app_start({"prCode": "5", "tempSel": "7"}, "PROGRAMS.REF.IOT_FREEZE_A")
        command = _build(NaAppliance, DictApi(commands, history=history)).commands["startProgram"]
        self.assertEqual("PROGRAMS.REF.IOT_FREEZE_A", command.category)
        self.assertTrue(command.selected_explicitly)
        self.assertEqual("7", str(command.parameters["tempSel"].value))
        for other in ("super_freeze", "iot_freeze_b"):
            self.assertEqual("5", str(command.categories[other].parameters["tempSel"].value))

    def test_the_first_programme_is_found_by_its_name(self) -> None:
        # PR #118 review: the first category is the parent command object itself, so a
        # guard on `category is command` turned its name away and a shared prCode then
        # left nothing to recover.
        commands = json.loads(json.dumps(_RICH_COMMANDS))
        commands["startProgram"]["PROGRAMS.REF.IOT_COOL_B"] = _prog("1")
        history = self._app_start({"prCode": "1", "tempSel": "7"}, "PROGRAMS.REF.SUPER_COOL")
        command = _build(NaAppliance, DictApi(commands, history=history)).commands["startProgram"]
        self.assertEqual("PROGRAMS.REF.SUPER_COOL", command.category)
        self.assertTrue(command.selected_explicitly)
        self.assertEqual("7", str(command.parameters["tempSel"].value))
        self.assertEqual("5", str(command.categories["iot_cool_b"].parameters["tempSel"].value))

    def test_an_unknown_programme_name_falls_back_to_the_prcode(self) -> None:
        # A stale programme name, or one naming a favourite (a copy, not a programme):
        # the prCode still singles the category out.
        for program_name in ("PROGRAMS.REF.GONE", "MyFav"):
            with self.subTest(program_name=program_name):
                api = DictApi(
                    _RICH_COMMANDS,
                    favourites=_RICH_FAVOURITES,
                    history=self._app_start({"prCode": "5", "tempSel": "7"}, program_name),
                )
                command = _build(NaAppliance, api).commands["startProgram"]
                self.assertEqual("PROGRAMS.REF.SUPER_FREEZE", command.category)
                self.assertFalse(command.is_favourite)
                self.assertEqual("7", str(command.parameters["tempSel"].value))

    def test_an_app_start_selects_the_category_of_its_prcode(self) -> None:
        # Issue #112: recovered onto the default category, an app start left the washer
        # holding one programme's prCode with another's parameters.
        for pr_code in ("5", 5, "5.0"):
            with self.subTest(pr_code=pr_code):
                app = self._recovered(self._app_start({"prCode": pr_code, "tempSel": "7"}))
                command = app.commands["startProgram"]
                self.assertEqual("PROGRAMS.REF.SUPER_FREEZE", command.category)
                self.assertTrue(command.selected_explicitly)
                self.assertEqual("7", str(command.parameters["tempSel"].value))
                default = command.categories["super_cool"]
                self.assertEqual("1", str(default.parameters["prCode"].value))
                self.assertEqual("5", str(default.parameters["tempSel"].value))

    def test_an_unknown_prcode_recovers_nothing(self) -> None:
        # No category owns the code, so there is no programme to put the values on: the
        # default stays as the schema built it rather than taking a stranger's values.
        app = self._recovered(self._app_start({"prCode": "77", "tempSel": "7"}))
        command = app.commands["startProgram"]
        self.assertEqual("PROGRAMS.REF.SUPER_COOL", command.category)
        self.assertFalse(command.selected_explicitly)
        self.assertEqual("1", str(command.parameters["prCode"].value))
        self.assertEqual("5", str(command.parameters["tempSel"].value))

    def test_a_favourite_does_not_make_the_prcode_ambiguous(self) -> None:
        # A favourite is a copy of its programme's category, prCode included; the base
        # category is the one the code names.
        api = DictApi(
            _RICH_COMMANDS,
            favourites=_RICH_FAVOURITES,
            history=self._app_start({"prCode": "1", "tempSel": "6"}),
        )
        command = _build(NaAppliance, api).commands["startProgram"]
        self.assertEqual("PROGRAMS.REF.SUPER_COOL", command.category)
        self.assertFalse(command.is_favourite)
        self.assertTrue(command.selected_explicitly)
        self.assertEqual("6", str(command.parameters["tempSel"].value))

    def test_a_named_program_still_recovers_its_values(self) -> None:
        app = self._recovered(_RICH_HISTORY)
        command = app.commands["startProgram"]
        self.assertEqual("PROGRAMS.REF.SUPER_FREEZE", command.category)
        self.assertEqual("7", str(command.parameters["tempSel"].value))

    @staticmethod
    def _hw_commands(order=("AUTO", "ECO", "ELEC", "VAC")) -> dict:
        # The heat-pump water heater's startProgram (issues #113 and #115): one
        # programme per mode, told apart only by the machMode each fixes. No prCode,
        # and the app's mode change names no programme.
        codes = {"AUTO": "1", "ECO": "2", "ELEC": "3", "VAC": "4"}

        def fixed(value):
            return {"typology": "fixed", "category": "command", "mandatory": 1, "fixedValue": value}

        return {
            "applianceModel": {"options": {}},
            "startProgram": {
                f"PROGRAMS.HW.{mode}": {"description": "d", "protocolType": "MQTT", "parameters": {
                    "machMode": fixed(codes[mode]), "onOffStatus": fixed("1")}}
                for mode in order
            },
            "dictionaryId": 1,
        }

    def test_a_mode_start_selects_the_category_of_its_machmode(self) -> None:
        # Issue #115: recovered onto the first category, the app's startProgram
        # {machMode: "2"} overwrote that programme's own machMode. With AUTO first (the
        # M7 catalogues) the water heater then sent ECO for heat_pump.
        for order in (("AUTO", "ECO", "ELEC", "VAC"), ("VAC", "AUTO", "ECO", "ELEC")):
            with self.subTest(first=order[0]):
                api = DictApi(self._hw_commands(order), history=self._app_start({"machMode": "2"}))
                command = _build(NaAppliance, api).commands["startProgram"]
                self.assertEqual("PROGRAMS.HW.ECO", command.category)
                self.assertTrue(command.selected_explicitly)
                self.assertEqual(
                    {"auto": "1", "eco": "2", "elec": "3", "vac": "4"},
                    {key: str(category.parameters["machMode"].value)
                     for key, category in command.categories.items()},
                )

    def test_a_start_no_programme_owns_recovers_nothing(self) -> None:
        # Nothing names a programme and no machMode singles one out: there is no
        # programme to put the values on, so the default stays as the schema built it.
        commands = self._hw_commands()
        commands["startProgram"]["PROGRAMS.HW.ELEC"]["parameters"]["machMode"]["fixedValue"] = "2"
        for parameters in ({"machMode": "9"}, {"machMode": "2"}, {"onOffStatus": "1"}):
            with self.subTest(parameters=parameters):
                api = DictApi(commands, history=self._app_start(parameters))
                command = _build(NaAppliance, api).commands["startProgram"]
                self.assertEqual("PROGRAMS.HW.AUTO", command.category)
                self.assertFalse(command.selected_explicitly)
                self.assertEqual("1", str(command.parameters["machMode"].value))

    def test_a_single_programme_still_recovers_without_a_name(self) -> None:
        # One programme leaves nothing to choose (the hood's startProgram).
        commands = self._hw_commands(("AUTO",))
        commands["startProgram"]["PROGRAMS.HW.AUTO"]["parameters"]["tempSel"] = {
            "typology": "range", "category": "command", "mandatory": 0,
            "defaultValue": "65", "minimumValue": "35", "maximumValue": "75", "incrementValue": "1"}
        api = DictApi(commands, history=self._app_start({"tempSel": "50"}))
        command = _build(NaAppliance, api).commands["startProgram"]
        self.assertEqual("50", str(command.parameters["tempSel"].value))

    def test_the_recovery_says_how_it_chose(self) -> None:
        # Issue #115: the dump showed vac active with ECO's machMode and nothing said why.
        cases = (
            (self._hw_commands(), self._app_start({"machMode": "2"}), "machMode"),
            (self._hw_commands(), self._app_start({"machMode": "9"}), "none"),
            (_RICH_COMMANDS, self._app_start({"prCode": "5"}), "prCode"),
            (_RICH_COMMANDS, self._app_start({"prCode": "5"}, "PROGRAMS.REF.SUPER_FREEZE"),
             "programName"),
            (_RICH_COMMANDS, _RICH_HISTORY, "program"),
        )
        for commands, history, how in cases:
            with self.subTest(how=how):
                app = _build(NaAppliance, DictApi(commands, history=history))
                self.assertEqual(how, app.history_recovery["startProgram"])
        self.assertEqual({}, _build(NaAppliance, DictApi(self._hw_commands())).history_recovery)


class ClusterBehaviorTest(unittest.TestCase):
    def test_send_prstr_and_programrules(self) -> None:
        snap = _native_snapshot()
        name, params, ancillary, _ = snap["send_start"][0]
        self.assertEqual(params["prStr"], "PROGRAMS.REF.SUPER_COOL")
        self.assertNotIn("programRules", ancillary)

    def test_legacy_send_payloads_match_exact_goldens(self) -> None:
        snap = _native_snapshot()

        self.assertEqual(
            [
                (
                    "settings",
                    {"tempSelZ1": "5", "tempSelZ2": "-18", "tempSelZ3": "1"},
                    {},
                    "setParameters",
                )
            ],
            snap["send_settings"],
        )
        self.assertEqual(
            [
                (
                    "startProgram",
                    {
                        "prCode": "1",
                        "prStr": "PROGRAMS.REF.SUPER_COOL",
                        "tempSel": "5",
                        "speed": "3",
                    },
                    {"remoteActionable": "1"},
                    "PROGRAMS.REF.SUPER_COOL",
                )
            ],
            snap["send_start"],
        )

    def test_legacy_category_program_send_payload_matches_exact_golden(self) -> None:
        api = DictApi(_RICH_COMMANDS)
        appliance = _build(NaAppliance, api)
        appliance.commands["startProgram"].parameters["program"].value = "super_freeze"

        _run(appliance.commands["startProgram"].send())

        self.assertEqual(
            [
                (
                    "startProgram",
                    {
                        "prCode": "5",
                        "prStr": "PROGRAMS.REF.SUPER_FREEZE",
                        "tempSel": "5",
                        "speed": "3",
                    },
                    {},
                    "PROGRAMS.REF.SUPER_FREEZE",
                )
            ],
            api.sent,
        )

    def test_prstr_normalization_does_not_mutate_caller_payload(self) -> None:
        api = DictApi(_RICH_COMMANDS)
        appliance = _build(NaAppliance, api)
        command = appliance.commands["startProgram"]
        payload = {"prCode": "1", "prStr": "caller-value"}

        _run(command.send_exact(payload))

        self.assertEqual({"prCode": "1", "prStr": "caller-value"}, payload)
        self.assertEqual(
            {"prCode": "1", "prStr": "PROGRAMS.REF.SUPER_COOL"},
            api.sent[0][1],
        )

    def test_dispatch_reuses_canonical_start_program_payload(self) -> None:
        from custom_components.addhon.client.engine.attributes import HonAttribute

        class IdentityApi(DictApi):
            def __init__(self) -> None:
                super().__init__(_RICH_COMMANDS)
                self.wire_payload = None

            async def send_command(
                self, appliance, name, params, ancillary, category, *, wire_command=None, energy_label=True
            ):
                self.wire_payload = params
                return await super().send_command(
                    appliance, name, params, ancillary, category
                )

        api = IdentityApi()
        appliance = _build(NaAppliance, api)
        appliance._attributes = {
            "parameters": {
                "tempSel": HonAttribute("old-temp"),
                "prCode": HonAttribute("old-code"),
                "prStr": HonAttribute("old-program"),
            }
        }
        synced_payloads = []
        original_sync = appliance.sync_payload_to_params

        def capture_sync(payload) -> None:
            synced_payloads.append(payload)
            original_sync(payload)

        appliance.sync_payload_to_params = capture_sync
        expected_payloads = []
        payload_events = []

        def capture_expected(_appliance, _action, payload) -> None:
            expected_payloads.append(payload)

        def capture_event(event, fields) -> None:
            if event == "command_payload":
                payload_events.append(fields["payload"])

        with (
            patch(
                "custom_components.addhon.command_dispatch.record_expected_update",
                side_effect=capture_expected,
            ),
            patch(
                "custom_components.addhon.command_dispatch.emit_command_event",
                side_effect=capture_event,
            ),
        ):
            result = _run(
                CommandDispatcher().dispatch(
                    appliance,
                    CommandPatch(
                        "startProgram",
                        {"tempSel": 6},
                        action="start_program",
                    ),
                )
            )

        expected = {
            "tempSel": "6",
            "prCode": "1",
            "prStr": "PROGRAMS.REF.SUPER_COOL",
        }
        self.assertIs(result, True)
        self.assertEqual(expected, api.wire_payload)
        self.assertEqual(expected, synced_payloads[0])
        self.assertEqual(expected, expected_payloads[0])
        self.assertEqual(expected, payload_events[0])
        self.assertIs(api.wire_payload, synced_payloads[0])
        self.assertIs(api.wire_payload, expected_payloads[0])
        self.assertIs(api.wire_payload, payload_events[0])
        self.assertEqual(
            "PROGRAMS.REF.SUPER_COOL",
            appliance.attributes["parameters"]["prStr"].value,
        )

    def test_send_exact_does_not_broadly_sync_shadow(self) -> None:
        from custom_components.addhon.client.engine.attributes import HonAttribute

        api = FakeApi()
        app = NaAppliance(api, dict(_INFO), zone=0)
        command = NaCommand(
            "settings",
            {
                "parameters": {
                    "mode": _range(default="1", lo="0", hi="3", inc="1"),
                    "light": _enum("on", ["off", "on"]),
                }
            },
            app,
        )
        app._commands = {"settings": command}
        app._attributes = {
            "parameters": {
                "mode": HonAttribute({"parNewVal": "old"}),
                "light": HonAttribute({"parNewVal": "old-light"}),
            }
        }

        result = _run(command.send_exact({"mode": "2"}))

        self.assertIs(result, True)
        self.assertEqual(api.sent[0][1], {"mode": "2"})
        self.assertEqual(app.attributes["parameters"]["mode"].value, "old")
        self.assertEqual(app.attributes["parameters"]["light"].value, "old-light")

    def _full_send_app(self, api):
        from custom_components.addhon.client.engine.attributes import HonAttribute

        app = NaAppliance(api, dict(_INFO), zone=0)
        command = NaCommand(
            "settings",
            {"parameters": {"mode": _range(default="1", lo="0", hi="3", inc="1")}},
            app,
        )
        app._commands = {"settings": command}
        app._attributes = {"parameters": {"mode": HonAttribute({"parNewVal": "1"})}}
        command.settings["mode"].value = "2"
        return app, command

    def test_a_refused_full_send_leaves_the_shadow_alone(self) -> None:
        # Decision F2 of 2026-10-06 (from the lucasgiovanny/addhOn fork): the optimistic
        # mirror used to run BEFORE the cloud call, so a refused command still showed
        # as applied for the shield window plus a poll, then "reverted by itself".
        from custom_components.addhon.client.engine.exceptions import ApiError

        class RefusingApi(FakeApi):
            async def send_command(self, *args, **kwargs):
                return False

        app, command = self._full_send_app(RefusingApi())
        with self.assertRaises(ApiError):
            _run(command.send())
        mode = app.attributes["parameters"]["mode"]
        self.assertEqual(1, mode.value)
        self.assertFalse(mode.lock)

    def test_a_full_send_that_raises_leaves_the_shadow_alone(self) -> None:
        class DownApi(FakeApi):
            async def send_command(self, *args, **kwargs):
                raise TimeoutError("cloud down")

        app, command = self._full_send_app(DownApi())
        with self.assertRaises(TimeoutError):
            _run(command.send())
        mode = app.attributes["parameters"]["mode"]
        self.assertEqual(1, mode.value)
        self.assertFalse(mode.lock)

    def test_an_accepted_full_send_mirrors_and_shields_the_shadow(self) -> None:
        app, command = self._full_send_app(FakeApi())
        self.assertIs(True, _run(command.send()))
        mode = app.attributes["parameters"]["mode"]
        self.assertEqual(2, mode.value)
        self.assertTrue(mode.lock)

    def _ac_settings_app(self, api):
        from custom_components.addhon.client.engine.attributes import HonAttribute

        app = NaAppliance(api, dict(_INFO), zone=0)
        settings = NaCommand(
            "settings",
            {"parameters": {
                "tempSel": _range(default="22", lo="16", hi="30", inc="1"),
                "windSpeed": _range(default="1", lo="0", hi="5", inc="1"),
            }},
            app,
        )
        app._commands = {"settings": settings}
        app._attributes = {"parameters": {
            "tempSel": HonAttribute({"parNewVal": "22"}),
            "windSpeed": HonAttribute({"parNewVal": "1"}),
            "tempIndoor": HonAttribute({"parNewVal": "25"}),
        }}
        return app, settings

    @staticmethod
    def _push_unrelated_key(app) -> None:
        # What mqtt.py does for a push of a key nobody is writing: update it, then
        # resync the settings command from the shadow.
        app.attributes["parameters"]["tempIndoor"].update(
            {"parName": "tempIndoor", "parNewVal": "24"}
        )
        app.sync_params_to_command("settings")

    def test_a_push_during_an_accepted_send_does_not_mirror_the_old_values(self) -> None:
        # PR #121 review (Greptile, commands.py:537): with the mirror after the await,
        # a push landing while the cloud has not answered resynced the command from
        # the OLD shadow, and the mirror then copied those old values and shielded
        # them. The shadow must hold what was sent, and the command must follow it.
        holder = {}

        class SlowApi(FakeApi):
            async def send_command(self, *args, **kwargs):
                ClusterBehaviorTest._push_unrelated_key(holder["app"])
                return await super().send_command(*args, **kwargs)

        api = SlowApi()
        app, settings = self._ac_settings_app(api)
        holder["app"] = app
        settings.settings["tempSel"].value = "26"
        self.assertIs(True, _run(settings.send()))
        self.assertEqual("26", str(api.sent[0][1]["tempSel"]))
        temp = app.attributes["parameters"]["tempSel"]
        self.assertEqual(26, temp.value)
        self.assertTrue(temp.lock)
        self.assertEqual("26", str(settings.settings["tempSel"].value))

    def test_the_next_send_after_a_push_during_a_send_keeps_the_accepted_value(
        self,
    ) -> None:
        holder = {"calls": 0}

        class SlowApi(FakeApi):
            async def send_command(self, *args, **kwargs):
                holder["calls"] += 1
                if holder["calls"] == 1:
                    ClusterBehaviorTest._push_unrelated_key(holder["app"])
                return await super().send_command(*args, **kwargs)

        api = SlowApi()
        app, settings = self._ac_settings_app(api)
        holder["app"] = app
        settings.settings["tempSel"].value = "26"
        _run(settings.send())
        # Only the fan changes next, with no push in between: the temperature on the
        # wire must still be the accepted 26, not the 22 the push had put back.
        settings.settings["windSpeed"].value = "3"
        _run(settings.send())
        self.assertEqual("26", str(api.sent[1][1]["tempSel"]))
        self.assertEqual("3", str(api.sent[1][1]["windSpeed"]))

    def test_an_accepted_start_program_does_not_resync_the_settings_command(
        self,
    ) -> None:
        # Decision of 2026-10-06: the command is realigned to the shadow only when
        # the one sent IS `settings` (the only one a push rewrites); any other send
        # keeps the behaviour it had before decision F2.
        app, settings = self._ac_settings_app(FakeApi())
        start = NaCommand(
            "startProgram",
            {"parameters": {"tempSel": _range(default="22", lo="16", hi="30", inc="1")}},
            app,
        )
        app._commands["startProgram"] = start
        settings.settings["windSpeed"].value = "4"  # pending, never sent
        start.settings["tempSel"].value = "27"
        self.assertIs(True, _run(start.send()))
        self.assertEqual(27, app.attributes["parameters"]["tempSel"].value)
        self.assertEqual("22", str(settings.settings["tempSel"].value))
        self.assertEqual("4", str(settings.settings["windSpeed"].value))

    def test_dispatch_rollback_preserves_concurrent_mqtt_update(self) -> None:
        from custom_components.addhon.client.engine.attributes import HonAttribute

        started = asyncio.Event()
        release = asyncio.Event()

        class BlockingFailApi(FakeApi):
            async def send_command(
        self, appliance, name, params, ancillary, category, *, wire_command=None, energy_label=True
    ):
                started.set()
                await release.wait()
                raise RuntimeError("cloud send failed")

        api = BlockingFailApi()
        app = NaAppliance(api, dict(_INFO), zone=0)
        command = NaCommand(
            "settings",
            {
                "parameters": {
                    "mode": _range(default="1", lo="0", hi="3", inc="1"),
                    "light": _enum("off", ["off", "on"]),
                }
            },
            app,
        )
        app._commands = {"settings": command}
        app._attributes = {
            "parameters": {
                "mode": HonAttribute({"parNewVal": "old"}),
                "light": HonAttribute({"parNewVal": "off"}),
            }
        }

        async def scenario() -> None:
            task = asyncio.create_task(
                CommandDispatcher().dispatch(
                    app,
                    CommandPatch("settings", {"mode": "2"}, action="set_mode"),
                )
            )
            await asyncio.wait_for(started.wait(), timeout=1)

            # What the awscrt MQTT thread does while send_exact is suspended
            # awaiting the cloud: write the shadow directly, then re-apply it
            # onto whichever command is currently live via the SAME production
            # method mqtt.py calls (sync_params_to_command). "light" is a real
            # device-reported value, not something this transaction touched.
            app.attributes["parameters"]["light"].update("on", shield=True)
            app.sync_params_to_command("settings")

            release.set()
            with self.assertRaises(RuntimeError):
                await task

        _run(scenario())

        # The concurrent MQTT-driven update survives the failed send's rollback,
        # on both the shadow and the live command parameter it pushed into.
        self.assertEqual(app.attributes["parameters"]["light"].value, "on")
        self.assertEqual(command.parameters["light"].value, "on")
        # Our own untouched-since prepare()-time write is still correctly undone.
        self.assertEqual(command.parameters["mode"].value, 1)
        self.assertEqual(app.attributes["parameters"]["mode"].value, "old")

    def test_targeted_shadow_sync_updates_payload_keys_only(self) -> None:
        from custom_components.addhon.client.engine.attributes import HonAttribute

        app = NaAppliance(FakeApi(), dict(_INFO), zone=0)
        app._attributes = {
            "parameters": {
                "mode": HonAttribute({"parNewVal": "old"}),
                "light": HonAttribute({"parNewVal": "old-light"}),
            }
        }

        app.sync_payload_to_params({"mode": "2"})

        self.assertEqual(app.attributes["parameters"]["mode"].value, 2)
        self.assertEqual(app.attributes["parameters"]["light"].value, "old-light")

    def test_targeted_shadow_sync_ignores_missing_key(self) -> None:
        from custom_components.addhon.client.engine.attributes import HonAttribute

        app = NaAppliance(FakeApi(), dict(_INFO), zone=0)
        app._attributes = {
            "parameters": {"mode": HonAttribute({"parNewVal": "old"})}
        }

        app.sync_payload_to_params({"missing": "2"})

        self.assertEqual({"mode"}, set(app.attributes["parameters"]))
        self.assertEqual("old", app.attributes["parameters"]["mode"].value)

    def test_targeted_shadow_sync_ignores_non_updateable_value(self) -> None:
        marker = object()
        app = NaAppliance(FakeApi(), dict(_INFO), zone=0)
        app._attributes = {"parameters": {"mode": marker}}

        app.sync_payload_to_params({"mode": "2"})

        self.assertIs(marker, app.attributes["parameters"]["mode"])

    def test_ids_excludes_iot_and_sorted(self) -> None:
        snap = _native_snapshot()
        self.assertEqual(snap["rich_ids"], {1: "super_cool", 5: "super_freeze"})
        self.assertEqual(snap["ids_order"], [(1, "small"), (9, "big")])

    def test_prstr_uppercased(self) -> None:
        self.assertEqual(_native_snapshot()["prstr_mixed"], "PROGRAMS.REF.MIXED_CASE")

    def test_program_selection(self) -> None:
        self.assertEqual(_native_snapshot()["program_selection_category"], "PROGRAMS.REF.SUPER_FREEZE")

    def test_program_value_invalid_raises(self) -> None:
        ap = _build(NaAppliance, DictApi(_RICH_COMMANDS))
        with self.assertRaises(ValueError):
            ap.commands["startProgram"].parameters["program"].value = "nope"

    def test_favourite_added(self) -> None:
        self.assertIn("MyFav", _native_snapshot()["rich_favourites_categories"])

    def test_favourite_names_finds_what_the_loader_filed(self) -> None:
        # End to end through the real `_add_favourites`: the diagnostics dump masks
        # exactly these names, so the marker it rests on must be the one the loader
        # actually injects -- and a catalogue program must never be reported.
        from custom_components.addhon.ref_programs import favourite_names

        app = _build(NaAppliance, DictApi(_RICH_COMMANDS, favourites=_RICH_FAVOURITES))
        self.assertEqual(frozenset({"MyFav"}), favourite_names(app))
        plain = _build(NaAppliance, DictApi(_RICH_COMMANDS))
        self.assertEqual(frozenset(), favourite_names(plain))

    def test_favourite_does_not_corrupt_base_program(self) -> None:
        # Regression: `_add_favourites` shallow-copied the base command, sharing its
        # `_parameters` dict AND parameter objects. Applying MyFav (tempSel=7 on
        # SUPER_COOL) then mutated the REAL super_cool program -> it got tempSel=7 and
        # a favourite="1" flag, and `HonParameterProgram.ids` (which drops favourites)
        # hid it entirely. HonCommand.__copy__ now isolates the parameters.
        app = _build(NaAppliance, DictApi(_RICH_COMMANDS, favourites=_RICH_FAVOURITES))
        start = app.commands["startProgram"]
        base = start.categories["super_cool"]  # the real program, not the MyFav copy
        # base keeps its own default, untouched by the favourite's tempSel=7
        self.assertEqual(float(base.parameters["tempSel"].value), 5.0)
        # base is NOT flagged as a favourite...
        self.assertNotIn("favourite", base.parameters)
        # ...so it still appears in the selectable program ids (prCode 1 -> super_cool)
        self.assertEqual(start.parameters["program"].ids.get(1), "super_cool")
        # the favourite itself is a distinct command carrying tempSel=7 + favourite=1
        fav = start.categories["MyFav"]
        self.assertEqual(float(fav.parameters["tempSel"].value), 7.0)
        self.assertEqual(str(fav.parameters["favourite"].value), "1")

    def _favourite_temp(self, favourite: dict) -> float:
        app = _build(NaAppliance, DictApi(_RICH_COMMANDS, favourites=[favourite]))
        return float(app.commands["startProgram"].categories["MyFav"].parameters["tempSel"].value)

    def test_a_favourite_with_its_values_inside_the_command_applies_them(self) -> None:
        # The shape another hOn client read on a real washer: the groups sit inside
        # `command`, beside commandName and programName.
        self.assertEqual(6.0, self._favourite_temp({
            "favouriteName": "MyFav",
            "command": {"commandName": "startProgram",
                        "programName": "PROGRAMS.REF.SUPER_COOL",
                        "parameters": {"tempSel": "6"}}}))

    def test_the_values_inside_the_command_win_over_those_beside_it(self) -> None:
        self.assertEqual(6.0, self._favourite_temp({
            "favouriteName": "MyFav",
            "command": {"commandName": "startProgram",
                        "programName": "PROGRAMS.REF.SUPER_COOL",
                        "parameters": {"tempSel": "6"}},
            "parameters": {"tempSel": "7"}}))

    def test_a_null_value_keeps_the_programme_s_own(self) -> None:
        self.assertEqual(5.0, self._favourite_temp({
            "favouriteName": "MyFav",
            "command": {"commandName": "startProgram",
                        "programName": "PROGRAMS.REF.SUPER_COOL",
                        "parameters": {"tempSel": None}}}))

    def test_a_favourite_knows_its_own_name(self) -> None:
        # Issue #112: a washer start sends a favourite's name as `prStr`, and the copy
        # still carries its base's category key, so the loader has to hand it over.
        app = _build(NaAppliance, DictApi(_RICH_COMMANDS, favourites=_RICH_FAVOURITES))
        start = app.commands["startProgram"]
        self.assertEqual("MyFav", start.categories["MyFav"].favourite_name)
        self.assertEqual("PROGRAMS.REF.SUPER_COOL", start.categories["MyFav"].category)
        self.assertEqual("", start.categories["super_cool"].favourite_name)

    def test_favourite_copy_rules_do_not_corrupt_base(self) -> None:
        # Regression: isolating `_parameters` in __copy__ was not enough. A shallow-copied
        # parameter SHARED its trigger table with the base, and every rule callback closed
        # over the BASE command. Applying a favourite sets values on the copy (see
        # command_loader._update_base_command_with_data), which fires check_trigger -> the
        # rule ran against the BASE program and mutated it. __copy__ now gives the copy its
        # own trigger tables + rule sets bound to itself.
        attrs = {
            "parameters": {
                "mode": _enum("cold", ["cold", "hot"]),
                "temp": _range(default="20", lo="16", hi="30", inc="1"),
            },
            "rules": {"r": _rule({"temp": {"mode": {"hot": {"typology": "fixed", "fixedValue": "28"}}}})},
        }
        base = NaCommand("c", json.loads(json.dumps(attrs)), FakeAppliance())
        fav = copy(base)
        # Applying the favourite fires the rule ON THE COPY: mode=hot -> temp=28.
        fav.parameters["mode"].value = "hot"
        self.assertEqual(fav.parameters["temp"].value, 28)  # the copy IS constrained
        # ...and the base program keeps its own default, uncorrupted.
        self.assertEqual(base.parameters["temp"].value, 20)  # bug: became 28
        self.assertEqual(base.parameters["mode"].value, "cold")
        # White-box: the copy's rule set is a distinct object bound to the copy, and the
        # copied parameter's trigger table is not shared with the base.
        self.assertIsNot(fav._rules[0], base._rules[0])
        self.assertIsNot(fav.parameters["mode"]._triggers, base.parameters["mode"]._triggers)

    def test_malformed_fixed_value_rule_skipped_at_runtime(self) -> None:
        # A rule whose fixedValue is non-numeric for a RANGE target must NOT raise out
        # of the runtime trigger (the range setter rejects "x" with ValueError). The
        # rule is skipped and the parameter keeps its value; setup is not aborted.
        attrs = {
            "parameters": {
                "mode": _enum("cold", ["cold", "hot"]),
                "temp": _range(default="20", lo="16", hi="30", inc="1"),
            },
            "rules": {"r": _rule({"temp": {"mode": {"hot": {"typology": "fixed", "fixedValue": "not-a-number"}}}})},
        }
        cmd = NaCommand("c", json.loads(json.dumps(attrs)), FakeAppliance())
        cmd.parameters["mode"].value = "hot"  # fires the bad rule -> must be swallowed
        self.assertEqual(cmd.parameters["temp"].value, 20)  # unchanged

    def test_a_trigger_value_equal_to_the_default_is_not_applied_at_construction(self) -> None:
        # The trigger value equals the parameter's DEFAULT. pyhOn applied the rule right
        # there, while building the command; the app has no build-time programRules pass
        # at all (its one generic pass reads the trigger off the appliance record,
        # `updateProgramRulesParameters` @decomp.txt:1028648). Constructing must leave
        # the target alone -- and an explicit write must still pin it. Issue #99.
        attrs = {
            "parameters": {
                "mode": _enum("hot", ["cold", "hot"]),  # default already == trigger
                "temp": _range(default="20", lo="16", hi="30", inc="1"),
            },
            "rules": {"r": _rule({"temp": {"mode": {"hot": {"typology": "fixed", "fixedValue": "26"}}}})},
        }
        cmd = NaCommand("c", json.loads(json.dumps(attrs)), FakeAppliance())
        self.assertEqual(cmd.parameters["temp"].value, 20)  # untouched at build
        cmd.parameters["mode"].value = "hot"
        self.assertEqual(cmd.parameters["temp"].value, 26)  # still pinned on a real write

    def test_copy_rebinds_program_param_backrefs(self) -> None:
        # A HonParameterProgram carries `_command` (the base command); its value-setter
        # does `self._command.category = value` (swapping appliance.commands). A shallow
        # copy shares that back-reference, so a write on the copy's program parameter
        # could reach the base. __copy__ now rebinds `_command`/`_programs` to the copy.
        from custom_components.addhon.client.engine.parameter.program import (
            HonParameterProgram,
        )

        app = _build(NaAppliance, DictApi(_RICH_COMMANDS, favourites=_RICH_FAVOURITES))
        base = app.commands["startProgram"].categories["super_cool"]
        self.assertIsInstance(base.parameters["program"], HonParameterProgram)
        fav = copy(base)
        fav_prog = fav.parameters["program"]
        self.assertIs(fav_prog._command, fav)       # rebound to the copy...
        self.assertIsNot(fav_prog._command, base)   # ...not the base command
        self.assertIs(fav_prog._programs, fav.categories)

    def test_favourites_malformed_do_not_crash(self) -> None:
        # Stale/malformed favourites payloads must not stop the loader.
        bad_favs = [
            {"command": {"commandName": "doesNotExist", "programName": "X"}},  # removed command -> KeyError
            {"favouriteName": "NoCmd"},  # no command key
            {"favouriteName": "BadCmd", "command": "not-a-dict"},  # non-dict command
            {"favouriteName": "BadData",  # non-dict data -> .items() AttributeError
             "command": {"commandName": "startProgram", "programName": "PROGRAMS.REF.SUPER_COOL"},
             "parameters": ["not", "a", "dict"]},
        ]
        app = _build(NaAppliance, DictApi(_RICH_COMMANDS, favourites=bad_favs))
        cats = app.commands["startProgram"].categories
        self.assertIn("BadData", cats)  # the valid-but-with-dirty-data one is added
        self.assertNotIn("doesNotExist", cats)

    def test_nested_rule_extras_not_cross_contaminated(self) -> None:
        # ORACLE: two branches of the same trigger (ecoMode 1 and 2), each with a
        # nested condition on machMode, must stay independent. Bug: `extra` was
        # mutated and shared across iterations -> the ecoMode=1 branch rule got
        # corrupted to ecoMode=2, so setting ecoMode=1 no longer fired.
        attrs = {
            "parameters": {
                "ecoMode": _range(default="0", lo="0", hi="2", inc="1"),
                "machMode": {"typology": "fixed", "category": "command", "mandatory": 1, "fixedValue": "5"},
                "temp": _range(default="20", lo="16", hi="30", inc="1"),
            },
            "rules": {"r": _rule({"temp": {"ecoMode": {
                "1": {"machMode": {"5": {"typology": "fixed", "fixedValue": "25"}}},
                "2": {"machMode": {"5": {"typology": "fixed", "fixedValue": "28"}}},
            }}})},
        }
        c1 = NaCommand("c", json.loads(json.dumps(attrs)), FakeAppliance())
        c1.parameters["ecoMode"].value = "1"
        self.assertEqual(c1.parameters["temp"].value, 25)  # bug: stayed 20
        c2 = NaCommand("c", json.loads(json.dumps(attrs)), FakeAppliance())
        c2.parameters["ecoMode"].value = "2"
        self.assertEqual(c2.parameters["temp"].value, 28)
        # White-box: the two machMode-trigger rules must have DISTINCT extras, each with
        # the right value for its own branch (pins the per-branch copy, not just end-to-end).
        class _Cmd:
            appliance = FakeAppliance()
        rs = HonRuleSet(_Cmd(), {"temp": {"ecoMode": {
            "1": {"machMode": {"5": {"typology": "fixed", "fixedValue": "25"}}},
            "2": {"machMode": {"5": {"typology": "fixed", "fixedValue": "28"}}},
        }}})
        mach_rules = rs.rules["machMode"]
        self.assertEqual([r.extras for r in mach_rules], [{"ecoMode": "1"}, {"ecoMode": "2"}])
        self.assertIsNot(mach_rules[0].extras, mach_rules[1].extras)

    def test_range_rule_preserves_decimal(self) -> None:
        # ORACLE: a decimal fixedValue rule ("22.5") on a range with a decimal step
        # must set 22.5, not 22. Bug: _apply_fixed passed float(value) to the setter,
        # which does str_to_float(22.5)=int(22.5)=22 -> silently truncates (with step 0.5
        # the truncated 22 also passes the off-step check, so no error).
        attrs = {
            "parameters": {
                "mode": _enum("cold", ["cold", "hot"]),
                "temp": _range(default="20", lo="16", hi="30", inc="0.5"),
            },
            "rules": {"r": _rule({"temp": {"mode": {"hot": {"typology": "fixed", "fixedValue": "22.5"}}}})},
        }
        c = NaCommand("c", json.loads(json.dumps(attrs)), FakeAppliance())
        c.parameters["mode"].value = "hot"
        self.assertEqual(c.parameters["temp"].value, 22.5)

    def test_sync_params_to_command_preserves_half_degree(self) -> None:
        # ORACLE (Bug3 at its call-site): a half-degree setpoint (22.5) coming from the
        # attributes must survive sync_params_to_command into the command settings, not
        # be truncated to 22. The old code assigned float(new.value) to the range setter,
        # and str_to_float(22.5)=int(22.5)=22 truncates silently (step 0.5 makes the
        # truncated 22 pass the off-step check, so no ValueError surfaced). The fix
        # assigns str(new.value). Without this test a regression to float() would still
        # leave all other tests green.
        from custom_components.addhon.client.engine.attributes import HonAttribute

        command = NaCommand(
            "settings",
            {"parameters": {"temp": _range(default="20", lo="16", hi="30", inc="0.5")}},
            FakeAppliance(),
        )
        app = NaAppliance(FakeApi(), dict(_INFO), zone=0)
        app._commands = {"settings": command}
        app._attributes = {"parameters": {"temp": HonAttribute({"parNewVal": "22.5"})}}
        app.sync_params_to_command("settings")
        self.assertEqual(command.settings["temp"].value, 22.5)

    def test_sync_params_to_command_snaps_off_grid_shadow(self) -> None:
        # REGRESSION (discussion #62): a wine cooler reports its setpoint OFF-GRID in the
        # shadow (a measured 17.2 for a step-1 tempSel). The old code let the range setter
        # raise on 17.2 and then SKIPPED the key, leaving the command at its load-time
        # default (min=5). A later full-command send (fired by the light switch) then wrote
        # 5C back to the device, clobbering the real setpoint. The fix snaps the off-grid
        # shadow value onto the grid so the command carries the true setpoint (17), not 5.
        from custom_components.addhon.client.engine.attributes import HonAttribute

        command = NaCommand(
            "settings",
            {"parameters": {"tempSel": _range(default="5", lo="5", hi="20", inc="1")}},
            FakeAppliance(),
        )
        app = NaAppliance(FakeApi(), dict(_INFO), zone=0)
        app._commands = {"settings": command}
        # sanity: without a sync the command sits at the min default, not the real setpoint
        self.assertEqual(command.settings["tempSel"].value, 5)
        app._attributes = {"parameters": {"tempSel": HonAttribute({"parNewVal": "17.2"})}}
        app.sync_params_to_command("settings")
        self.assertEqual(command.settings["tempSel"].value, 17)

    def test_sync_params_out_of_range_shadow_keeps_command_value(self) -> None:
        # GUARD (PR #66 review): an OUT-OF-RANGE shadow value (stale local metadata) must NOT
        # be snapped/clamped into the command, or a later send would overwrite the command's
        # current (here user-set) value with a boundary guess. Sync leaves the command as-is.
        from custom_components.addhon.client.engine.attributes import HonAttribute

        command = NaCommand(
            "settings",
            {"parameters": {"tempSel": _range(default="5", lo="5", hi="20", inc="1")}},
            FakeAppliance(),
        )
        app = NaAppliance(FakeApi(), dict(_INFO), zone=0)
        app._commands = {"settings": command}
        command.settings["tempSel"].value = "18"   # a good, user-set value on the command
        app._attributes = {"parameters": {"tempSel": HonAttribute({"parNewVal": "25"})}}
        app.sync_params_to_command("settings")
        self.assertEqual(command.settings["tempSel"].value, 18)  # preserved, not clamped to 20

    def test_unsyncable_shadow_value_is_reported_at_info_once(self) -> None:
        # Issue #115 (phroc's debug log): an HW schema types timingPowerOn as range 0..1
        # while the shadow reports "00:00", so every poll and every MQTT push logged the
        # same INFO line -- three a minute on every heat pump water heater. The first sight
        # of a key/value pair stays INFO; repeats drop to DEBUG; a NEW value is news again.
        from custom_components.addhon.client.engine.attributes import HonAttribute

        command = NaCommand(
            "settings",
            {"parameters": {"timingPowerOn": _range(default="0", lo="0", hi="1", inc="1")}},
            FakeAppliance(),
        )
        app = NaAppliance(FakeApi(), dict(_INFO), zone=0)
        app._commands = {"settings": command}
        app._attributes = {
            "parameters": {"timingPowerOn": HonAttribute({"parNewVal": "00:00"})}
        }
        logger = "custom_components.addhon.client.engine.appliance"
        with self.assertLogs(logger, level="DEBUG") as logs:
            app.sync_params_to_command("settings")
            app.sync_params_to_command("settings")
            app._attributes["parameters"]["timingPowerOn"] = HonAttribute(
                {"parNewVal": "07:30"}
            )
            app.sync_params_to_command("settings")
        levels = [
            (record.levelname, record.getMessage().split(" - ")[0])
            for record in logs.records
            if "Can't sync" in record.getMessage()
        ]
        self.assertEqual(
            [
                ("INFO", "Can't sync timingPowerOn from shadow '00:00'"),
                ("DEBUG", "Can't sync timingPowerOn from shadow '00:00'"),
                ("INFO", "Can't sync timingPowerOn from shadow '07:30'"),
            ],
            levels,
        )

    def test_ac_eco_nested_rule_fires(self) -> None:
        # REAL AC structure (apk/dump/ac_live): ecoMode=1 with machMode fixed=1
        # must constrain tempSel to 26 and the wind-direction (nested extra-condition).
        # Pin of the `_extra_rules_matches` fix validated live: pyhOn left tempSel at 22.
        c = NaCommand("c", json.loads(json.dumps(_AC_IOT_COOL)), FakeAppliance(),
                      category_name="PROGRAMS.AC.IOT_COOL")
        self.assertEqual(c.parameters["tempSel"].value, 22)
        c.parameters["ecoMode"].value = "1"
        self.assertEqual(c.parameters["tempSel"].value, 26)
        self.assertEqual(c.parameters["windDirectionHorizontal"].value, "4")
        self.assertEqual(c.parameters["windDirectionVertical"].value, "3")

    def test_a_wash_and_dry_program_keeps_its_dry_levels(self) -> None:
        # REAL washer-dryer W+D+S category (apk/decomp.txt:3496065-3496305). The app
        # keeps dryLevel at its defaultValue here: it zeroes the dry parameters from
        # `programType` (W / W+S only) and never runs the `dryOption` rule on its send
        # path. We flatten ancillaryParameters into the one `parameters` dict, so
        # `dryOption` becomes a trigger-carrying parameter and the rule fires at
        # CONSTRUCTION (`add_trigger` fires immediately when the current value already
        # equals the trigger value, and dryOption defaults to "0"). The enum collapses
        # to ['0'] and a wash-and-dry program starts as wash-only. Issue #99.
        c = NaCommand("startProgram", json.loads(json.dumps(_WD_WASH_DRY_REAL)),
                      FakeAppliance(),
                      category_name="PROGRAMS.WM_WD.IOT_WASH_RESISTANT_COLORED")
        self.assertEqual(c.parameters["dryLevel"].values, ["0", "1", "3", "4"])
        self.assertEqual(c.parameters["dryLevel"].value, "1")



# REAL AC IOT_COOL ancillary block (apk/dump/ac_live), minus programRules which has its
# own coverage. Four of the five keys carry a value the schema itself states; the fifth,
# windDirectionVerticalPositionSequence, declares neither defaultValue nor fixedValue --
# it is a pure descriptor, and the app drops such keys instead of inventing a value.
_AC_ANCILLARY_REAL = {
    "description": "d",
    "protocolType": "MQTT",
    "parameters": {
        "onOffStatus": {"typology": "fixed", "category": "command", "mandatory": 1, "fixedValue": "1"},
    },
    "ancillaryParameters": {
        "ecoMode": {"typology": "range", "category": "general", "mandatory": 1,
                    "defaultValue": "0", "minimumValue": "0", "maximumValue": "1", "incrementValue": "1"},
        "programFamily": {"typology": "enum", "category": "cluster", "mandatory": 1,
                          "defaultValue": "[dashboard|standard]", "enumValues": ["dashboard", "standard"]},
        "remoteActionable": {"typology": "fixed", "category": "general", "mandatory": 0, "fixedValue": "1"},
        "remoteVisible": {"typology": "fixed", "category": "general", "mandatory": 0, "fixedValue": "1"},
        "windDirectionVerticalPositionSequence": {"typology": "enum", "category": "general",
                                                  "mandatory": 0, "enumValues": [2, 4, 5, 6, 8]},
    },
}


class _SendingAppliance(FakeAppliance):
    def __init__(self) -> None:
        super().__init__()
        self.api = FakeApi()

    def sync_payload_to_params(self, params) -> None:
        pass

    def sync_params_to_command(self, name, sent=None) -> None:
        pass


class AncillaryPayloadTest(unittest.TestCase):
    """What leaves in `ancillaryParameters`.

    An enum whose schema states no defaultValue has nothing to send. The engine still
    materializes one, because HonParameterEnum falls back to "0" so that reads never
    return None -- but "0" is not even among that parameter's own enumValues, and on
    windDirectionVerticalPositionSequence the app expects the louvre position sequence
    there, not a scalar. Sending a fabricated value writes noise into a slot the real
    client leaves untouched, so the payload builder drops keys the schema never valued.

    The four keys that DO carry a schema value stay, verbatim -- including
    programFamily's bracketed "[dashboard|standard]", which is the cloud's own way of
    writing that option list and not a value to be normalized.
    """

    def _send(self, schema: dict) -> dict:
        appliance = _SendingAppliance()
        command = NaCommand(
            "startProgram",
            json.loads(json.dumps(schema)),
            appliance,
            category_name="PROGRAMS.AC.IOT_COOL",
        )
        asyncio.run(command.send())
        _, _, ancillary, _ = appliance.api.sent[0]
        return ancillary

    def test_valued_keys_survive_verbatim(self) -> None:
        ancillary = self._send(_AC_ANCILLARY_REAL)
        self.assertEqual("[dashboard|standard]", ancillary["programFamily"])
        self.assertEqual("1", ancillary["remoteActionable"])
        self.assertEqual("1", ancillary["remoteVisible"])
        self.assertIn("ecoMode", ancillary)

    def test_key_the_schema_never_valued_is_dropped(self) -> None:
        ancillary = self._send(_AC_ANCILLARY_REAL)
        self.assertNotIn("windDirectionVerticalPositionSequence", ancillary)

    def test_a_zero_the_schema_asked_for_still_goes(self) -> None:
        # Discriminates "dropped because valueless" from "dropped because falsy": ecoMode
        # defaults to "0" by declaration and must survive, exactly as the app sends it.
        schema = json.loads(json.dumps(_AC_ANCILLARY_REAL))
        schema["ancillaryParameters"] = {"ecoMode": schema["ancillaryParameters"]["ecoMode"]}
        ancillary = self._send(schema)
        self.assertEqual(["ecoMode"], list(ancillary))
        self.assertEqual(0.0, float(ancillary["ecoMode"]))


class ProgramRulesEchoTest(unittest.TestCase):
    """`programRules` rides a washer-dryer or air-conditioner start, as the app's. #150.

    The app's WD starts in the #150 diagnostics carry the category's rule tree, the
    node's `fixedValue`, as an object in `ancillaryParameters`; so do its AC starts.
    Every other command and type keeps leaving it out.
    """

    def _ancillary(
        self, schema: dict, appliance_type: str, *, name: str = "startProgram",
        category: str = "PROGRAMS.WM_WD.IOT_WASH_RESISTANT_COLORED",
    ) -> tuple[dict, NaCommand]:
        appliance = _SendingAppliance()
        appliance.appliance_type = appliance_type
        command = NaCommand(name, json.loads(json.dumps(schema)), appliance,
                            category_name=category)
        asyncio.run(command.send())
        _, _, ancillary, _ = appliance.api.sent[-1]
        return ancillary, command

    def test_a_washer_dryer_start_carries_the_rule_tree_as_an_object(self) -> None:
        ancillary, _ = self._ancillary(_WD_WASH_DRY_REAL, "WD")
        self.assertEqual(
            _WD_WASH_DRY_REAL["ancillaryParameters"]["programRules"]["fixedValue"],
            ancillary["programRules"],
        )

    def test_an_air_conditioner_start_carries_the_rule_tree(self) -> None:
        ancillary, _ = self._ancillary(_AC_IOT_COOL, "AC", category="PROGRAMS.AC.IOT_COOL")
        self.assertEqual(
            _AC_IOT_COOL["ancillaryParameters"]["programRules"]["fixedValue"],
            ancillary["programRules"],
        )

    def test_the_sent_tree_is_a_copy(self) -> None:
        # A later change to what went out must not reach the rules the command applies.
        ancillary, command = self._ancillary(_WD_WASH_DRY_REAL, "WD")
        ancillary["programRules"]["dryLevel"].clear()
        self.assertEqual(
            _WD_WASH_DRY_REAL["ancillaryParameters"]["programRules"]["fixedValue"],
            command.parameters["programRules"].value,
        )

    def test_other_types_and_commands_leave_it_out(self) -> None:
        for appliance_type, name in (("WM", "startProgram"), ("TD", "startProgram"),
                                     ("REF", "startProgram"), ("WD", "settings"),
                                     ("AC", "settings")):
            with self.subTest(type=appliance_type, command=name):
                ancillary, _ = self._ancillary(_WD_WASH_DRY_REAL, appliance_type, name=name)
                self.assertNotIn("programRules", ancillary)

    def test_a_rule_node_without_a_tree_is_left_out(self) -> None:
        schema = json.loads(json.dumps(_WD_WASH_DRY_REAL))
        schema["ancillaryParameters"]["programRules"] = {
            "typology": "fixed", "category": "command", "mandatory": 0, "fixedValue": "0"}
        ancillary, _ = self._ancillary(schema, "WD")
        self.assertNotIn("programRules", ancillary)


# The resumeProgram schema of the washer-dryer in the #150 diagnostics (ivanmerga,
# 2026-11-23); robmoss's and paps42's carry the same two nodes.
_WD_RESUME_REAL = {
    "parameters": {
        "pause": {"typology": "fixed", "category": "command", "mandatory": 1, "fixedValue": "0"},
        "restartGN": {"typology": "fixed", "category": "command", "mandatory": 0, "fixedValue": "1"},
    },
}


class ResumeRestartTest(unittest.TestCase):
    """A washer resume carries `restartGN` only after a night wash, as the app's.

    `getWmWdSendCommandPayload` (apk2 decomp.txt:1361985-1362041): `{pause: 0}`, plus
    `restartGN '1'` when the shadow's `nightWashStatus` is '1' and the schema has it.
    """

    def _sent(self, appliance_type: str, night_wash=None, *, schema=None) -> tuple[dict, dict]:
        appliance = _SendingAppliance()
        appliance.appliance_type = appliance_type
        shadow = {} if night_wash is None else {"nightWashStatus": night_wash}
        appliance.attributes = {"parameters": shadow}
        payload = json.loads(json.dumps(schema or _WD_RESUME_REAL))
        command = NaCommand("resumeProgram", payload, appliance)
        asyncio.run(command.send())
        _, params, _, _ = appliance.api.sent[-1]
        return params, command.parameter_groups["parameters"]

    def test_a_resume_without_night_wash_sends_pause_alone(self) -> None:
        for appliance_type in ("WM", "WD"):
            for night_wash in (None, "0"):
                with self.subTest(type=appliance_type, night_wash=night_wash):
                    params, _ = self._sent(appliance_type, night_wash)
                    self.assertEqual({"pause": "0"}, params)

    def test_a_resume_after_a_night_wash_keeps_restart(self) -> None:
        params, _ = self._sent("WD", "1")
        self.assertEqual({"pause": "0", "restartGN": "1"}, params)

    def test_the_command_keeps_its_restart_node(self) -> None:
        # Only the body loses the key: the next resume after a night wash still has it.
        _, group = self._sent("WM", "0")
        self.assertIn("restartGN", group)

    def test_other_types_are_unchanged(self) -> None:
        params, _ = self._sent("TD", "0")
        self.assertEqual({"pause": "0", "restartGN": "1"}, params)

    def test_a_schema_without_restart_is_unchanged(self) -> None:
        schema = {"parameters": {"pause": _WD_RESUME_REAL["parameters"]["pause"]}}
        params, _ = self._sent("WM", "0", schema=schema)
        self.assertEqual({"pause": "0"}, params)


class DryTimePayloadTest(unittest.TestCase):
    """What leaves as `dryTime` on a washer, washer-dryer or dryer start. Issues #99, #133.

    The REAL W+D+S category (`PROGRAMS.WM_WD.IOT_WASH_RESISTANT_COLORED` of the app's
    bundled catalogue, apk2 decomp.txt:3236056-3236296) declares `dryTime` 1..4 with no
    defaultValue (@3236072-3236073), and 1..4 is 30/60/90/120 minutes of TIMED drying:
    its `remainingTimes.dryTime` adds 30/60/90/120 minutes (@3236172-3236180), and the
    app draws `dryTime-1`..`dryTime-4` with its `drying-30`..`drying-120` icons
    (@1372676). Sending the range's own min, 1, turned an Eco 40-60 wash-and-dry into
    wash + 30 minutes by the clock (issue #99); sending null (5.26.0-beta4) got an HTTP
    500 from the cloud. We now send what the app's new programme screen sends: an unset
    `dryTime` is left out, as `_normalize` leaves out a value the app does not have
    (@2632008-2632067); a level and a time both above 0 become `dryTime "0"` plus
    `dryProgFlag "1"` (`checkDryAndAutodoseOptions`, @1363771-1363818), except on a
    drying-only programme (@2632516-2632523); a time without a level goes as it is.
    Only on `startProgram`, only for WM, WD and TD. This replaces our #99 port of the
    classic screen's rule (@4277166-4277256), which sent "0" for an unset time and no
    `dryProgFlag`.
    """

    def _command(
        self,
        schema: dict = _WD_WASH_DRY_REAL,
        *,
        appliance_type: str = "WD",
        name: str = "startProgram",
    ) -> tuple[NaCommand, _SendingAppliance]:
        appliance = _SendingAppliance()
        appliance.appliance_type = appliance_type
        command = NaCommand(
            name,
            json.loads(json.dumps(schema)),
            appliance,
            category_name="PROGRAMS.WM_WD.IOT_WASH_RESISTANT_COLORED",
        )
        return command, appliance

    @staticmethod
    def _sent(command: NaCommand, appliance: _SendingAppliance) -> dict:
        asyncio.run(command.send())
        _, params, _, _ = appliance.api.sent[-1]
        return params

    @staticmethod
    def _schema(**changes: dict) -> dict:
        schema = json.loads(json.dumps(_WD_WASH_DRY_REAL))
        for group, nodes in changes.items():
            schema[group].update(nodes)
        return schema

    def test_an_unset_dry_time_with_a_dry_level_is_left_out(self) -> None:
        # The #99 case: Eco W+D, dryLevel at its default "1", dryTime without a default.
        command, appliance = self._command()
        self.assertEqual(1, command.parameters["dryTime"].value)  # reads still see the min
        params = self._sent(command, appliance)
        self.assertNotIn("dryTime", params)
        self.assertNotIn("dryProgFlag", params)

    def test_a_written_dry_time_with_a_dry_level_goes_as_zero_with_the_flag(self) -> None:
        # Level and time together: the app's level mode, dryTime "0" and dryProgFlag "1".
        command, appliance = self._command()
        command.parameters["dryTime"].value = "2"
        params = self._sent(command, appliance)
        self.assertEqual(("0", "1"), (params["dryTime"], params["dryProgFlag"]))

    def test_a_written_dry_time_without_a_dry_level_goes_verbatim(self) -> None:
        # Timed drying proper: dryLevel "0", dryTime 2 = 60 minutes by the clock.
        command, appliance = self._command()
        command.parameters["dryLevel"].value = "0"
        command.parameters["dryTime"].value = "2"
        params = self._sent(command, appliance)
        self.assertEqual("2", params["dryTime"])
        self.assertNotIn("dryProgFlag", params)

    def test_an_unset_dry_time_without_a_dry_level_is_left_out(self) -> None:
        command, appliance = self._command()
        command.parameters["dryLevel"].value = "0"
        self.assertNotIn("dryTime", self._sent(command, appliance))

    def test_a_dry_time_the_schema_valued_yields_to_a_dry_level(self) -> None:
        schema = self._schema(parameters={"dryTime": dict(
            _WD_WASH_DRY_REAL["parameters"]["dryTime"], defaultValue="3")})
        command, appliance = self._command(schema)
        params = self._sent(command, appliance)
        self.assertEqual(("0", "1"), (params["dryTime"], params["dryProgFlag"]))
        command, appliance = self._command(schema)
        command.parameters["dryLevel"].value = "0"
        params = self._sent(command, appliance)
        self.assertEqual("3", params["dryTime"])
        self.assertNotIn("dryProgFlag", params)

    def test_a_drying_only_program_keeps_its_dry_time(self) -> None:
        # programType "D": the app leaves dryTime to the program even with a level set.
        schema = self._schema(ancillaryParameters={"programType": dict(
            _WD_WASH_DRY_REAL["ancillaryParameters"]["programType"], fixedValue="D")})
        command, appliance = self._command(schema)
        command.parameters["dryTime"].value = "2"
        params = self._sent(command, appliance)
        self.assertEqual("2", params["dryTime"])
        self.assertNotIn("dryProgFlag", params)
        command, appliance = self._command(schema)
        self.assertNotIn("dryTime", self._sent(command, appliance))

    def test_a_drying_only_program_is_recognised_when_program_type_is_an_enum(self) -> None:
        # Every programType seen so far is `fixed`, but an enum reads back lower-cased
        # (`clean_value`), so "D" must be matched on the raw value, as the app does.
        schema = self._schema(ancillaryParameters={"programType": {
            "typology": "enum", "category": "general", "mandatory": 1,
            "defaultValue": "D", "enumValues": ["D"]}})
        command, appliance = self._command(schema)
        command.parameters["dryTime"].value = "2"
        params = self._sent(command, appliance)
        self.assertEqual("2", params["dryTime"])
        self.assertNotIn("dryProgFlag", params)

    def test_a_program_without_dry_level_counts_as_no_level(self) -> None:
        schema = json.loads(json.dumps(_WD_WASH_DRY_REAL))
        del schema["parameters"]["dryLevel"]
        del schema["ancillaryParameters"]["programRules"]
        command, appliance = self._command(schema)
        command.parameters["dryTime"].value = "2"
        params = self._sent(command, appliance)
        self.assertEqual("2", params["dryTime"])
        self.assertNotIn("dryProgFlag", params)

    def test_a_rebuild_from_schema_makes_it_unset_again(self) -> None:
        command, appliance = self._command()
        command.parameters["dryLevel"].value = "0"
        command.parameters["dryTime"].value = "2"
        self.assertTrue(command.rebuild_from_schema())
        command.parameters["dryLevel"].value = "0"
        self.assertNotIn("dryTime", self._sent(command, appliance))

    def test_no_payload_carries_a_null_dry_time(self) -> None:
        # The beta4 regression, pinned: whatever the drawer holds, never JSON null.
        for level in ("0", "1"):
            command, appliance = self._command()
            command.parameters["dryLevel"].value = level
            params = self._sent(command, appliance)
            self.assertTrue("dryTime" not in params or params["dryTime"] is not None, params)

    def test_a_payload_without_dry_time_does_not_gain_one(self) -> None:
        # dryTime is mandatory 0, so a mandatory-only send leaves it out; the rule
        # replaces a value that is going out, never adds a key that is not.
        command, appliance = self._command()
        asyncio.run(command.send(only_mandatory=True))
        _, params, _, _ = appliance.api.sent[-1]
        self.assertNotIn("dryTime", params)

    def test_the_rule_is_for_washers_washer_dryers_and_dryers_only(self) -> None:
        # Scope pin: a dishwasher, or a type we do not know, keeps what it always sent.
        for appliance_type in ("DW", ""):
            command, appliance = self._command(appliance_type=appliance_type)
            self.assertEqual("1", self._sent(command, appliance)["dryTime"])
        for appliance_type in ("WM", "WD", "TD"):
            command, appliance = self._command(appliance_type=appliance_type)
            self.assertNotIn("dryTime", self._sent(command, appliance))
            command, appliance = self._command(appliance_type=appliance_type)
            command.parameters["dryTime"].value = "2"
            params = self._sent(command, appliance)
            self.assertEqual(("0", "1"), (params["dryTime"], params["dryProgFlag"]))

    def test_the_rule_is_for_start_program_only(self) -> None:
        command, appliance = self._command(name="settings")
        self.assertEqual("1", self._sent(command, appliance)["dryTime"])

    def test_a_dry_time_that_is_not_a_range_still_yields_to_a_dry_level(self) -> None:
        enum_dry_time = {"typology": "enum", "category": "command", "mandatory": 0,
                         "defaultValue": "2", "enumValues": [0, 1, 2]}
        schema = self._schema(parameters={"dryTime": enum_dry_time})
        command, appliance = self._command(schema)
        params = self._sent(command, appliance)
        self.assertEqual(("0", "1"), (params["dryTime"], params["dryProgFlag"]))
        command, appliance = self._command(schema)
        command.parameters["dryLevel"].value = "0"
        self.assertEqual("2", self._sent(command, appliance)["dryTime"])

    def test_other_ranges_without_a_default_are_left_out_too(self) -> None:
        # Not a dryTime rule: a start leaves out every parameter without a value, as
        # the app's `_normalize` does; a dishwasher still sends the range's min.
        schema = json.loads(json.dumps(_WD_WASH_DRY_REAL))
        schema["parameters"]["steamTime"] = dict(schema["parameters"]["dryTime"])
        command, appliance = self._command(schema)
        self.assertNotIn("steamTime", self._sent(command, appliance))
        command, appliance = self._command(schema, appliance_type="DW")
        self.assertEqual("1", self._sent(command, appliance)["steamTime"])



class NativeEnumEdgeBehaviorTest(unittest.TestCase):
    """Pin of the BABYCARE fix that the cluster exposes on favourites/recover/rule-default:
    the native side accepts a re-cased enum and keeps the raw value in intern_value."""

    def test_cased_enum_value_accepted(self) -> None:
        from custom_components.addhon.client.engine.parameter.enum import HonParameterEnum as NaEnum
        data = {"category": "command", "typology": "enum", "mandatory": 0,
                "defaultValue": "[dashboard]", "enumValues": ["dashboard"]}
        na = NaEnum("pf", dict(data), "ancillaryParameters")
        na.value = "DASHBOARD"
        self.assertEqual(na.value, "dashboard")
        self.assertEqual(na.intern_value, "DASHBOARD")


# REAL `$installationType` rule (AC IOT_SELF_CLEAN, anonymized): static device config.
# Validated on the live AC (unitConfiguration='1to1' -> inert) + app model.
_AC_SELF_CLEAN = {
    "description": "d", "protocolType": "MQTT",
    "ancillaryParameters": {
        "remoteActionable": {"typology": "range", "category": "general", "mandatory": 0,
                             "defaultValue": "1", "minimumValue": "0", "maximumValue": "1", "incrementValue": "1"},
        "remoteVisible": {"typology": "range", "category": "general", "mandatory": 0,
                          "defaultValue": "1", "minimumValue": "0", "maximumValue": "1", "incrementValue": "1"},
        "programRules": {"category": "rule", "typology": "fixed", "mandatory": 0, "fixedValue": {
            "remoteActionable": {"$installationType": {"1toN": {"fixedValue": "0", "typology": "fixed"}}},
            "remoteVisible": {"$installationType": {"1toN": {"fixedValue": "0", "typology": "fixed"}}},
        }},
    },
}


class _ConfigApp:
    zone = 0
    options: dict = {}
    commands: dict = {}

    def __init__(self, unit_config) -> None:
        self.info = {"unitConfiguration": unit_config} if unit_config is not None else {}


class ConfigRuleTest(unittest.TestCase):
    """`$installationType` rules: static device config, app model resolved against
    `appliance.info['unitConfiguration']` (app maps $installationType->unitConfiguration).
    Real AC = 1to1 -> no branch -> inert (correct); 1toN -> the rule fires."""

    def _build(self, unit_config):
        return NaCommand("c", json.loads(json.dumps(_AC_SELF_CLEAN)), _ConfigApp(unit_config),
                         category_name="PROGRAMS.AC.IOT_SELF_CLEAN")

    def test_1to1_inert(self) -> None:
        c = self._build("1to1")  # real device: only the 1toN branch -> no match -> default
        self.assertEqual(c.parameters["remoteActionable"].value, 1)
        self.assertEqual(c.parameters["remoteVisible"].value, 1)

    def test_1toN_fires(self) -> None:
        c = self._build("1toN")  # multi-split: the rule fires
        self.assertEqual(c.parameters["remoteActionable"].value, 0)
        self.assertEqual(c.parameters["remoteVisible"].value, 0)

    def test_missing_unitconfig_inert(self) -> None:
        c = self._build(None)  # field absent -> does not fire (fallback like the app)
        self.assertEqual(c.parameters["remoteActionable"].value, 1)

    def test_malformed_config_rule_skipped_not_aborting_build(self) -> None:
        # A $installationType config rule whose fixedValue is non-numeric for a RANGE
        # target must NOT raise out of HonCommand construction: patch() runs in
        # __init__ and the loader does not wrap it, so an escaping ValueError would drop
        # every command -- and thus every entity -- of the device. The bad rule is
        # skipped per-iteration (like the runtime trigger path) while a sibling good
        # config rule still fires.
        bad = json.loads(json.dumps(_AC_SELF_CLEAN))
        bad["ancillaryParameters"]["programRules"]["fixedValue"] = {
            "remoteActionable": {
                "$installationType": {"1toN": {"fixedValue": "not-a-number",
                                               "typology": "fixed"}}},
            "remoteVisible": {
                "$installationType": {"1toN": {"fixedValue": "0", "typology": "fixed"}}},
        }
        c = NaCommand("c", bad, _ConfigApp("1toN"),
                      category_name="PROGRAMS.AC.IOT_SELF_CLEAN")
        # Construction did not raise; all params built; the malformed rule was skipped
        # (target keeps its default 1) but the sibling good rule still applied (-> 0).
        self.assertEqual(c.parameters["remoteActionable"].value, 1)
        self.assertEqual(c.parameters["remoteVisible"].value, 0)

    def test_malformed_config_rule_rolls_back_partial_mutation(self) -> None:
        # A fixedValue BEYOND max AND off the min/step grid widens the range's max
        # (numeric > max) BEFORE the value setter rejects it as off-grid. Skipping the
        # rule is not enough: without a rollback the param is left with the widened max
        # and the old value, so the entity would expose a wrong range. The guard must
        # restore the pre-apply state; a sibling well-formed rule still fires.
        bad = json.loads(json.dumps(_AC_SELF_CLEAN))
        bad["ancillaryParameters"]["programRules"]["fixedValue"] = {
            "remoteActionable": {
                "$installationType": {"1toN": {"fixedValue": "1.5", "typology": "fixed"}}},
            "remoteVisible": {
                "$installationType": {"1toN": {"fixedValue": "0", "typology": "fixed"}}},
        }
        c = NaCommand("c", bad, _ConfigApp("1toN"),
                      category_name="PROGRAMS.AC.IOT_SELF_CLEAN")
        ra = c.parameters["remoteActionable"]
        # Rolled back: max is the original 1 (NOT the transiently-widened 1.5) and the
        # value is untouched. The sibling well-formed config rule still applied (-> 0).
        self.assertEqual(ra.max, 1)
        self.assertEqual(ra.value, 1)
        self.assertEqual(c.parameters["remoteVisible"].value, 0)


class RebuildFromSchemaTest(unittest.TestCase):
    """`HonCommand.rebuild_from_schema()`: put a program category back to the state it was
    built in, which is what the hOn app gets for free.

    The app rebuilds its whole parameter map from `dictionaryParameters` every time a
    program is opened (`openProgramEpic` @3618118-3618266) and throws it away on unmount,
    so what it displays and what it sends can never drift apart. Our categories instead
    live for the whole config entry and are written by the Start path, by the command
    history recovery and by the favourites, with nothing ever resetting one.

    Full analysis: apk/analysis/issue98-99-program-options-and-wd-dry.md section 9.
    """

    _ATTRS = {
        "parameters": {
            "spinSpeed": {"typology": "enum", "category": "command", "mandatory": 0,
                          "defaultValue": "400", "enumValues": ["0", "400", "1400"]},
            "temp": _range(default="20", lo="16", hi="30", inc="1"),
        },
    }

    def _command(self) -> NaCommand:
        return NaCommand("startProgram", json.loads(json.dumps(self._ATTRS)),
                         FakeAppliance(), category_name="PROGRAMS.WM.DELICATE")

    def test_a_value_a_previous_start_left_behind_is_put_back(self) -> None:
        # The section 8.5.3 repro: the user ran this program at 1400 once, and every later
        # Start carried 1400 because nothing resets the category.
        command = self._command()
        command.parameters["spinSpeed"].value = "1400"
        self.assertTrue(command.rebuild_from_schema())
        self.assertEqual("400", command.parameters["spinSpeed"].intern_value)

    def test_the_rebuild_keeps_the_category_identity(self) -> None:
        command = self._command()
        command.mark_selected_explicitly()
        command.rebuild_from_schema()
        self.assertEqual("PROGRAMS.WM.DELICATE", command.category)
        self.assertTrue(command.selected_explicitly)

    def test_the_program_parameter_survives_the_rebuild(self) -> None:
        # `HonParameterProgram` is a VIEW over the command's categories, built on an empty
        # attributes dict: resetting it from its schema would blank the selected program
        # and its typology, and `name_for_code` trusts both.
        app = _build(NaAppliance, DictApi(_RICH_COMMANDS))
        start = app.commands["startProgram"]
        program = start.parameters["program"]
        selected = program.value
        start.rebuild_from_schema()
        self.assertEqual(selected, program.value)
        self.assertEqual("enum", program.typology)

    def test_a_favourite_category_is_refused(self) -> None:
        # A favourite IS the user's saved choice, so rebuilding it would erase the thing
        # the user asked for. The app agrees: opening a favourite feeds the saved values
        # into `setValue`'s highest-precedence slot instead of reading the schema.
        app = _build(NaAppliance, DictApi(_RICH_COMMANDS, favourites=_RICH_FAVOURITES))
        fav = app.commands["startProgram"].categories["MyFav"]
        self.assertFalse(fav.rebuild_from_schema())
        self.assertEqual(7.0, float(fav.parameters["tempSel"].value))

    def test_the_static_config_pin_is_reapplied(self) -> None:
        # `$installationType` is a persistent device property, not a user choice: a plain
        # reset would hand back the schema default and undo the pin.
        command = NaCommand("c", json.loads(json.dumps(_AC_SELF_CLEAN)), _ConfigApp("1toN"),
                            category_name="PROGRAMS.AC.IOT_SELF_CLEAN")
        self.assertEqual(0, command.parameters["remoteVisible"].value)
        command.rebuild_from_schema()
        self.assertEqual(0, command.parameters["remoteVisible"].value)

    def test_the_rebuild_does_not_duplicate_the_triggers(self) -> None:
        # Re-running the whole `patch()` would re-register every rule on top of the ones
        # `__init__` already attached, so one write would fire its cascade twice.
        attrs = {
            "parameters": {
                "mode": _enum("cold", ["cold", "hot"]),
                "temp": _range(default="20", lo="16", hi="30", inc="1"),
            },
            "rules": {"r": _rule({"temp": {"mode": {"hot": {"typology": "fixed", "fixedValue": "28"}}}})},
        }
        command = NaCommand("c", json.loads(json.dumps(attrs)), FakeAppliance())
        before = len(command.parameters["mode"]._triggers.get("hot", []))
        self.assertEqual(1, before)
        command.rebuild_from_schema()
        self.assertEqual(before, len(command.parameters["mode"]._triggers.get("hot", [])))


class _HassStub:
    async def async_add_executor_job(self, fn, *a):
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            return ex.submit(fn, *a).result(timeout=5)


class _ClientStub:
    def run_command_sync(self, coro) -> None:
        asyncio.run(coro)


class _FailApi:
    async def send_command(self, *a, **k):
        raise RuntimeError("send boom")


class _RuleApp:
    zone = 0

    def __init__(self) -> None:
        self.options: dict = {}
        self.info: dict = {}
        self.api = _FailApi()
        self.commands: dict = {}

    def sync_payload_to_params(self, params) -> None:
        pass


class RollbackAfterRuleCascadeTest(unittest.TestCase):
    """If a sent parameter is a rule trigger, the assignment narrows the `.values`
    of a sibling parameter (cascade). A failed send() MUST restore the exact command
    state (value AND values), not just the values via the setter (which would
    re-trigger the rules and leave values narrowed -> corrupted state)."""

    def test_send_failure_restores_full_param_state(self) -> None:
        from custom_components.addhon.hon_commands import async_send_command

        app = _RuleApp()
        cmd = NaCommand("settings", json.loads(json.dumps(_AC_IOT_COOL)), app,
                        category_name="PROGRAMS.AC.IOT_COOL")
        app.commands["settings"] = cmd
        wdh = cmd.parameters["windDirectionHorizontal"]
        eco = cmd.parameters["ecoMode"]
        eco_before = eco.value
        wdh_value_before = wdh.value
        wdh_values_before = list(wdh.values)

        with self.assertRaises(RuntimeError):
            asyncio.run(async_send_command(_HassStub(), _ClientStub(), app, "settings",
                                           {"ecoMode": "1"}))

        # ecoMode=1 had narrowed windDirectionHorizontal to ["4"]; after the rollback
        # value AND values must go back to the initial ones.
        self.assertEqual(eco.value, eco_before)
        self.assertEqual(wdh.value, wdh_value_before)
        self.assertEqual(list(wdh.values), wdh_values_before)


class ProtocolConformanceTest(unittest.TestCase):
    def test_native_objects_satisfy_protocols(self) -> None:
        na = _build(NaAppliance, FakeApi())
        self.assertIsInstance(na, interfaces.Appliance)
        for command in na.commands.values():
            self.assertIsInstance(command, interfaces.Command)
            for param in command.parameters.values():
                self.assertIsInstance(param, interfaces.Parameter)



class ProgramNameRecoveryTest(unittest.TestCase):
    """Recovery from the command's `programName` when the payload names no category.

    A category-split startProgram can carry its programme BY the category, with no
    `program` parameter in the payload; the recovery must then select the category
    named by `programName`, or the schema's FIRST category stays active and the next
    write re-labels the appliance with a programme it is not running. A `program`
    parameter, where present, still wins. From the lucasgiovanny/addhOn fork (decision
    F5 of 2026-10-06); its HW premise -- app history entries carrying
    {machMode, onOffStatus, tempSel} next to programName -- did NOT hold on the dumps
    checked (apk2/analysis/fork-lucasgiovanny-v6.2.0/1-scritture-water-heater.md §6),
    so the cases here use the fridge catalogue.
    """

    def _recovered(self, history):
        return _build(NaAppliance, DictApi(_RICH_COMMANDS, history=history))

    @staticmethod
    def _entry(program_name, parameters=None):
        return [
            {
                "command": {
                    "commandName": "startProgram",
                    "programName": program_name,
                    "parameters": parameters or {"tempSel": "63"},
                }
            }
        ]

    def test_program_name_selects_the_category(self) -> None:
        app = self._recovered(self._entry("PROGRAMS.REF.SUPER_FREEZE"))
        self.assertEqual(
            "PROGRAMS.REF.SUPER_FREEZE", app.commands["startProgram"].category
        )

    def test_it_differs_from_the_default_category(self) -> None:
        # The regression guard: without the fallback the default (first) category
        # survives untouched.
        default = _build(NaAppliance, DictApi(_RICH_COMMANDS))
        self.assertNotEqual(
            default.commands["startProgram"].category,
            self._recovered(self._entry("PROGRAMS.REF.SUPER_FREEZE"))
            .commands["startProgram"]
            .category,
        )

    def test_a_program_parameter_still_wins(self) -> None:
        # The payload is the stronger signal where it exists; programName is the fallback.
        history = self._entry(
            "PROGRAMS.REF.SUPER_FREEZE", {"program": "PROGRAMS.REF.SUPER_COOL"}
        )
        app = self._recovered(history)
        self.assertEqual(
            "PROGRAMS.REF.SUPER_COOL", app.commands["startProgram"].category
        )

    def test_an_unknown_program_name_keeps_the_default(self) -> None:
        default = _build(NaAppliance, DictApi(_RICH_COMMANDS))
        self.assertEqual(
            default.commands["startProgram"].category,
            self._recovered(self._entry("PROGRAMS.REF.GONE"))
            .commands["startProgram"]
            .category,
        )

    def test_no_program_name_at_all_keeps_the_default(self) -> None:
        default = _build(NaAppliance, DictApi(_RICH_COMMANDS))
        self.assertEqual(
            default.commands["startProgram"].category,
            self._recovered(self._entry(None)).commands["startProgram"].category,
        )


class AcShadowUnsyncedTest(unittest.TestCase):
    """Issue #152: an AC's `echoStatus` is never copied from the shadow into a command.

    Live test of 2026-11-23 on a real AC: a delivered `settings` send with
    echoStatus=1 left the shadow at 0, its lastUpdate frozen since 2025-02-10. A copy
    from the shadow would put that 0 back into `settings`, and every whole-group send
    (temperature, fan, any switch) would undo the value Home Assistant wrote.
    """

    def _app(self, appliance_type: str, api=None):
        from custom_components.addhon.client.engine.attributes import HonAttribute

        info = dict(_INFO, applianceTypeName=appliance_type)
        app = NaAppliance(api or FakeApi(), info, zone=0)
        settings = NaCommand(
            "settings",
            {"parameters": {
                "tempSel": _range(default="22", lo="16", hi="30", inc="1"),
                "echoStatus": _range(default="0", lo="0", hi="1", inc="1"),
            }},
            app,
        )
        app._commands = {"settings": settings}
        app._attributes = {"parameters": {
            "tempSel": HonAttribute({"parNewVal": "24"}),
            "echoStatus": HonAttribute({"parNewVal": "0"}),
        }}
        return app, settings

    def test_ac_sync_keeps_the_written_echo_status(self) -> None:
        app, settings = self._app("AC")
        settings.settings["echoStatus"].value = "1"
        app.sync_params_to_command("settings")
        self.assertEqual("1", str(settings.settings["echoStatus"].value))
        # Every other key still follows the shadow.
        self.assertEqual("24", str(settings.settings["tempSel"].value))

    def test_other_types_still_sync_echo_status(self) -> None:
        app, settings = self._app("WC")
        settings.settings["echoStatus"].value = "1"
        app.sync_params_to_command("settings")
        self.assertEqual("0", str(settings.settings["echoStatus"].value))

    def test_ac_next_send_carries_the_written_value_after_a_stale_push(self) -> None:
        api = FakeApi()
        app, settings = self._app("AC", api)
        settings.settings["echoStatus"].value = "1"
        self.assertIs(True, _run(settings.send()))
        # Once the 10 s shield is over, a push re-reports the stale 0, as the live
        # shadow did, then resyncs.
        app.attributes["parameters"]["echoStatus"]._lock_timestamp = None
        app.attributes["parameters"]["echoStatus"].update(
            {"parName": "echoStatus", "parNewVal": "0"}
        )
        app.sync_params_to_command("settings")
        settings.settings["tempSel"].value = "25"
        self.assertIs(True, _run(settings.send()))
        self.assertEqual("1", str(api.sent[1][1]["echoStatus"]))
        self.assertEqual("25", str(api.sent[1][1]["tempSel"]))

    def test_shadow_unsynced_is_ac_echo_status_only(self) -> None:
        from custom_components.addhon.client.engine.appliance import shadow_unsynced

        self.assertTrue(shadow_unsynced("AC", "echoStatus"))
        self.assertTrue(shadow_unsynced("ac", "echoStatus"))
        self.assertFalse(shadow_unsynced("AC", "screenDisplayStatus"))
        self.assertFalse(shadow_unsynced("WC", "echoStatus"))
        self.assertFalse(shadow_unsynced(None, "echoStatus"))


class NonMappingTriggerDataTest(unittest.TestCase):
    """A rule trigger whose data is not a mapping is skipped with a DEBUG line; the
    catalog still loads and the other rules still apply (synthetic catalog)."""

    def _attrs(self) -> dict:
        return {
            "parameters": {
                "mode": _enum("cold", ["cold", "hot"]),
                "fan": _enum("1", ["1", "2"]),
                "temp": _range(default="20", lo="16", hi="30"),
            },
            "rules": {"r": _rule({
                "temp": {
                    "mode": {"hot": {"typology": "fixed", "fixedValue": "25"}},
                    # Top-level trigger data that is not a mapping.
                    "fan": "2",
                    "$installationType": ["x"],
                },
                # Nested extra-condition data that is not a mapping either.
                "fan": {"mode": {"hot": {"temp": None}}},
            })},
        }

    def test_the_catalog_loads_and_the_valid_rule_applies(self) -> None:
        logger = "custom_components.addhon.client.engine.rules"
        with self.assertLogs(logger, level="DEBUG") as logs:
            c = NaCommand("c", json.loads(json.dumps(self._attrs())), FakeAppliance())
        c.parameters["mode"].value = "hot"
        self.assertEqual(25, c.parameters["temp"].value)
        skipped = [line for line in logs.output if "skipped" in line]
        self.assertEqual(3, len(skipped))
        self.assertTrue(all(line.startswith("DEBUG:") for line in skipped))
        self.assertTrue(any("trigger fan data is str" in line for line in skipped))
        self.assertTrue(any("trigger temp data is NoneType" in line for line in skipped))


class NonMappingRuleTargetTest(unittest.TestCase):
    """A rule whose target parameter value is not a mapping is skipped with a DEBUG
    line; the catalog still loads and the other rules still apply (synthetic catalog)."""

    def _attrs(self) -> dict:
        return {
            "parameters": {
                "mode": _enum("cold", ["cold", "hot"]),
                "fan": _enum("1", ["1", "2"]),
                "temp": _range(default="20", lo="16", hi="30"),
            },
            "rules": {"r": _rule({
                "temp": {"mode": {"hot": {"typology": "fixed", "fixedValue": "25"}}},
                # Target parameter values that are not a mapping.
                "fan": "2",
                "mode": ["cold"],
            })},
        }

    def test_the_catalog_loads_and_the_valid_rule_applies(self) -> None:
        logger = "custom_components.addhon.client.engine.rules"
        with self.assertLogs(logger, level="DEBUG") as logs:
            c = NaCommand("c", json.loads(json.dumps(self._attrs())), FakeAppliance())
        c.parameters["mode"].value = "hot"
        self.assertEqual(25, c.parameters["temp"].value)
        skipped = [line for line in logs.output if "skipped" in line]
        self.assertEqual(2, len(skipped))
        self.assertTrue(all(line.startswith("DEBUG:") for line in skipped))
        self.assertTrue(any("Rule on fan skipped: its value is str" in line for line in skipped))
        self.assertTrue(any("Rule on mode skipped: its value is list" in line for line in skipped))


if __name__ == "__main__":
    unittest.main()
