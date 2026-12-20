# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The air conditioner's Eco mode switch (`ac_eco.py`, `switch.HonAcEcoModeSwitch`).

The app (apk2 decomp.txt, 2.30.7) sends Eco as `ancillaryParameters.ecoMode` of the
current programme's `startProgram` only, with the eco rule's setpoint and louvres and
the programme's first fan speed in clear, and shows it on while the last command said
'1' and the shadow still matches the rule. The end-to-end cases POST through the real
`HonAppliance`, `HonCommand` and `HonApi`, from a catalog shaped on the real IOT_COOL
category (tests/test_engine_cluster.py `_AC_IOT_COOL`).
"""
from __future__ import annotations

import copy
import types
import unittest

from tests.test_wm_wd_energy_label import _Client, _Connection, _Coordinator, _Hass

from custom_components.addhon import ac_eco, switch  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402

_RULES = {
    "tempSel": {"ecoMode": {"1": {"machMode": {
        "1": {"fixedValue": "26", "typology": "fixed"},
        "4": {"fixedValue": "20", "typology": "fixed"}}}}},
    "windDirectionHorizontal": {"ecoMode": {"1": {"machMode": {
        "1|4": {"fixedValue": "4", "typology": "fixed"}}}}},
    "windDirectionVertical": {"ecoMode": {"1": {"machMode": {
        "1|4": {"fixedValue": "3", "typology": "fixed"}}}}},
    "windSpeed": {"ecoMode": {"1": {"machMode": {
        "1|4": {"defaultValue": "5", "enumValues": "1|2|3|5", "typology": "enum"}}}}},
}


def _flag(default: str) -> dict:
    return {"typology": "enum", "category": "command", "mandatory": 1,
            "defaultValue": default, "enumValues": ["0", "1"]}


def _program(mach_mode: str, *, eco: bool = True) -> dict:
    ancillaries: dict = {
        "remoteActionable": {"typology": "fixed", "category": "general", "mandatory": 1,
                             "fixedValue": "1"},
    }
    if eco:
        ancillaries["ecoMode"] = {
            "typology": "range", "category": "general", "mandatory": 1,
            "defaultValue": "0", "minimumValue": "0", "maximumValue": "1",
            "incrementValue": "1"}
        ancillaries["programRules"] = {"category": "rule", "mandatory": 0,
                                       "typology": "fixed", "fixedValue": _RULES}
    return {
        "description": "", "protocolType": "",
        "parameters": {
            "onOffStatus": {"typology": "fixed", "category": "command", "mandatory": 1,
                            "fixedValue": "1"},
            "machMode": {"typology": "fixed", "category": "command", "mandatory": 1,
                         "fixedValue": mach_mode},
            "tempSel": {"typology": "range", "category": "command", "mandatory": 1,
                        "defaultValue": "22", "minimumValue": "16", "maximumValue": "30",
                        "incrementValue": "1"},
            "windSpeed": {"typology": "enum", "category": "command", "mandatory": 1,
                          "defaultValue": "5", "enumValues": [1, 2, 3, 5]},
            "windDirectionHorizontal": {"typology": "enum", "category": "command",
                                        "mandatory": 1, "defaultValue": "0",
                                        "enumValues": [0, 3, 4, 5, 6, 7]},
            "windDirectionVertical": {"typology": "enum", "category": "command",
                                      "mandatory": 1, "defaultValue": "5",
                                      "enumValues": [2, 3, 4, 5, 6, 8]},
            "rapidMode": _flag("1"),
            "silentSleepStatus": _flag("1"),
            "muteStatus": _flag("1"),
        },
        "ancillaryParameters": ancillaries,
    }


def _catalog(*, dry_eco: bool = False) -> dict:
    return {
        "applianceModel": {"attributes": []},
        "startProgram": {
            "PROGRAMS.AC.IOT_COOL": _program("1"),
            "PROGRAMS.AC.IOT_HEAT": _program("4"),
            "PROGRAMS.AC.IOT_DRY": _program("2", eco=dry_eco),
        },
    }


async def _appliance(connection):
    from custom_components.addhon.client.engine.appliance import HonAppliance
    from custom_components.addhon.client.transport.api import HonApi

    appliance = HonAppliance(HonApi(connection), {
        "applianceTypeName": "AC", "applianceModelId": "1", "macAddress": "aa-bb-cc-dd-ee-98",
        "code": "1", "modelName": "AS35", "brand": "haier", "nickName": "AC",
    })
    await appliance.load_commands()
    return appliance


_ON_COOL = {"onOffStatus": "1", "machMode": "1", "tempSel": "24", "windSpeed": "5",
            "windDirectionHorizontal": "0", "windDirectionVertical": "5"}


async def _switch(connection, attributes: dict):
    appliance = await _appliance(connection)
    uid = appliance.unique_id
    coordinator = _Coordinator({uid: {"type": "AC", "name": "AC", "appliance": appliance,
                                      "attributes": dict(attributes), "settings": {}}})
    entity = switch.HonAcEcoModeSwitch(coordinator, uid, _Client())
    entity.hass = _Hass()
    return entity, appliance, coordinator


class EcoRuleTest(unittest.TestCase):
    def test_cool_and_heat_rules(self) -> None:
        self.assertEqual(
            {"tempSel": "26", "windDirectionHorizontal": "4", "windDirectionVertical": "3",
             "windSpeed": ["1", "2", "3", "5"]},
            ac_eco.eco_rule(_RULES, "1"),
        )
        self.assertEqual("20", ac_eco.eco_rule(_RULES, 4)["tempSel"])

    def test_other_modes_have_no_louvre_or_fan_rule(self) -> None:
        # getEcoMode reads them under "1|4" for machMode 1 or 4 only, "" otherwise.
        rule = ac_eco.eco_rule(_RULES, "2")
        self.assertEqual(
            {"tempSel": None, "windDirectionHorizontal": None,
             "windDirectionVertical": None, "windSpeed": None}, rule)

    def test_rules_as_a_json_string_and_no_rules(self) -> None:
        import json

        self.assertEqual("26", ac_eco.eco_rule(json.dumps(_RULES), "1")["tempSel"])
        self.assertIsNone(ac_eco.eco_rule(None, "1"))

    def test_shadow_matches_rule(self) -> None:
        eco = {"machMode": "1", "tempSel": "26.0", "windSpeed": "3",
               "windDirectionHorizontal": 4, "windDirectionVertical": "3"}
        self.assertTrue(ac_eco.shadow_matches_rule(_RULES, eco))
        for key, value in (("tempSel", "25"), ("windSpeed", "4"),
                           ("windDirectionHorizontal", "0"), ("windDirectionVertical", "8")):
            with self.subTest(key=key):
                self.assertFalse(ac_eco.shadow_matches_rule(_RULES, {**eco, key: value}))
        self.assertFalse(ac_eco.shadow_matches_rule(_RULES, {**eco, "machMode": "2"}))


class LastStartTest(unittest.TestCase):
    @staticmethod
    def _row(timestamp: str, eco: str, name: str = "startProgram") -> dict:
        return {"command": {"commandName": name, "timestamp": timestamp,
                            "programName": "PROGRAMS.AC.IOT_COOL",
                            "ancillaryParameters": {"ecoMode": eco}}}

    def test_newer_wins(self) -> None:
        history = [self._row("2026-12-01T10:00:00.000Z", "1", "settings"),
                   self._row("2026-12-01T09:00:00.000Z", "1")]
        appliance = types.SimpleNamespace(
            command_history=history,
            last_sent_start=self._row("2026-12-01T09:30:00.000Z", "0"))
        self.assertEqual("0", ac_eco.last_start(appliance)["ancillaryParameters"]["ecoMode"])
        appliance.last_sent_start = self._row("2026-12-01T08:00:00.000Z", "0")
        self.assertEqual("1", ac_eco.last_start(appliance)["ancillaryParameters"]["ecoMode"])
        appliance.last_sent_start = None
        appliance.command_history = []
        self.assertIsNone(ac_eco.last_start(appliance))

    def test_a_start_of_another_client_in_the_context_slot_is_seen(self) -> None:
        appliance = types.SimpleNamespace(
            command_history=[self._row("2026-12-01T09:00:00.000Z", "0")],
            last_sent_start=self._row("2026-12-01T09:30:00.000Z", "0"),
            attributes={"commandHistory": self._row("2026-12-01T10:00:00.000Z", "1")},
        )
        self.assertEqual("1", ac_eco.last_start(appliance)["ancillaryParameters"]["ecoMode"])
        # An older slot loses to the newer start sent from here.
        appliance.attributes["commandHistory"] = self._row("2026-12-01T09:10:00.000Z", "1")
        self.assertEqual("0", ac_eco.last_start(appliance)["ancillaryParameters"]["ecoMode"])

    def test_a_settings_command_in_the_slot_is_not_a_start(self) -> None:
        appliance = types.SimpleNamespace(
            command_history=[self._row("2026-12-01T09:00:00.000Z", "1")],
            last_sent_start=None,
            attributes={
                "commandHistory": self._row("2026-12-01T10:00:00.000Z", "0", "settings")
            },
        )
        self.assertEqual("1", ac_eco.last_start(appliance)["ancillaryParameters"]["ecoMode"])
        for slot in (None, {}, {"command": "x"}, "garbage"):
            with self.subTest(slot=slot):
                appliance.attributes = {"commandHistory": slot}
                self.assertEqual(
                    "1", ac_eco.last_start(appliance)["ancillaryParameters"]["ecoMode"]
                )


class EcoSwitchEndToEndTest(unittest.IsolatedAsyncioTestCase):
    async def test_turn_on_sends_the_apps_start(self) -> None:
        connection = _Connection(_catalog())
        entity, appliance, coordinator = await _switch(connection, _ON_COOL)
        self.assertTrue(entity.available)
        self.assertFalse(entity.is_on)
        await entity.async_turn_on()
        self.assertEqual(1, len(connection.posts))
        body = connection.posts[0]
        self.assertEqual("startProgram", body["commandName"])
        self.assertEqual("PROGRAMS.AC.IOT_COOL", body["programName"])
        self.assertEqual("1", body["ancillaryParameters"]["ecoMode"])
        self.assertIn("programRules", body["ancillaryParameters"])
        params = body["parameters"]
        self.assertEqual("26", params["tempSel"])
        self.assertEqual("4", params["windDirectionHorizontal"])
        self.assertEqual("3", params["windDirectionVertical"])
        # The first speed the programme lists (@4539345-4539389), not the rule default.
        self.assertEqual("1", params["windSpeed"])
        for flag in ac_eco.ECO_CLEARED_FLAGS:
            self.assertEqual("0", params[flag], flag)
        # For this send only: the programme keeps its own values for the next start.
        cool = appliance.commands["startProgram"].categories["iot_cool"]
        self.assertEqual("0", str(cool.parameters["ecoMode"].intern_value))
        self.assertEqual("22", str(cool.parameters["tempSel"].intern_value))
        self.assertEqual("1", cool.parameters["rapidMode"].value)
        # State: the sent start said '1'; the shadow, once it shows the rule, is Eco.
        self.assertFalse(entity.is_on)
        coordinator.data[entity._appliance_id]["attributes"].update(
            {"tempSel": "26", "windSpeed": "1", "windDirectionHorizontal": "4",
             "windDirectionVertical": "3"})
        self.assertTrue(entity.is_on)
        # A later temperature change leaves the rule: the app shows Eco off.
        coordinator.data[entity._appliance_id]["attributes"]["tempSel"] = "24"
        self.assertFalse(entity.is_on)

    async def test_turn_off_sends_eco_zero_with_the_programme_values(self) -> None:
        connection = _Connection(_catalog())
        entity, _appliance_, _coordinator = await _switch(
            connection, {**_ON_COOL, "tempSel": "26", "windSpeed": "1",
                         "windDirectionHorizontal": "4", "windDirectionVertical": "3"})
        await entity.async_turn_off()
        body = connection.posts[0]
        self.assertEqual("0", body["ancillaryParameters"]["ecoMode"])
        self.assertEqual("22", str(body["parameters"]["tempSel"]))
        self.assertEqual("5", body["parameters"]["windSpeed"])
        self.assertFalse(entity.is_on)

    async def _switch_with_settings(self, values: dict):
        catalog = _catalog()
        cool = catalog["startProgram"]["PROGRAMS.AC.IOT_COOL"]["parameters"]
        cool["screenDisplayStatus"] = _flag("1")
        params = copy.deepcopy(cool)
        params["machMode"] = {"typology": "enum", "category": "command", "mandatory": 1,
                              "defaultValue": "0", "enumValues": [0, 1, 2, 4, 6]}
        catalog["settings"] = {"setParameters": {"description": "", "protocolType": "",
                                                 "parameters": params}}
        connection = _Connection(catalog)
        entity, appliance, _coordinator = await _switch(
            connection, {**_ON_COOL, "tempSel": "26", "windSpeed": "1",
                         "windDirectionHorizontal": "4", "windDirectionVertical": "3"})
        for key, value in values.items():
            appliance.commands["settings"].parameters[key].value = value
        return entity, connection

    async def test_turn_off_gives_the_eco_values_back_and_keeps_the_rest(self) -> None:
        # Issue #160: the unit runs Eco (26, fan 1, louvres 4/3) with mute on.
        entity, connection = await self._switch_with_settings(
            {"tempSel": "26", "windSpeed": "1", "windDirectionHorizontal": "4",
             "windDirectionVertical": "3", "muteStatus": "1"})
        await entity.async_turn_off()
        body = connection.posts[0]
        self.assertEqual("0", body["ancillaryParameters"]["ecoMode"])
        self.assertEqual(
            ("22", "5", "0", "5", "1"),
            (str(body["parameters"]["tempSel"]), body["parameters"]["windSpeed"],
             body["parameters"]["windDirectionHorizontal"],
             body["parameters"]["windDirectionVertical"], body["parameters"]["muteStatus"]),
        )

    async def test_turn_off_after_a_restart_still_gives_the_programme_values(self) -> None:
        # After a restart the category holds the last start recovered from the history,
        # an Eco start included (26, fan 1, louvres 4/3): off still sends the schema's.
        entity, connection = await self._switch_with_settings(
            {"tempSel": "26", "windSpeed": "1"})
        appliance = entity.coordinator.data[entity._appliance_id]["appliance"]
        category = appliance.commands["startProgram"].categories["iot_cool"].parameters
        for key, value in {"tempSel": "26", "windSpeed": "1",
                           "windDirectionHorizontal": "4", "windDirectionVertical": "3"}.items():
            category[key].value = value
        await entity.async_turn_off()
        body = connection.posts[0]["parameters"]
        self.assertEqual(
            ("22", "5", "0", "5"),
            (str(body["tempSel"]), body["windSpeed"], body["windDirectionHorizontal"],
             body["windDirectionVertical"]),
        )

    async def test_turn_on_keeps_the_unit_settings_under_the_eco_values(self) -> None:
        # Issue #160: louvre 6 and setpoint 18 give way to the rule; the night flag the
        # unit has is cleared by Eco itself, as the app does.
        entity, connection = await self._switch_with_settings(
            {"tempSel": "18", "windSpeed": "2", "windDirectionVertical": "6",
             "silentSleepStatus": "1", "screenDisplayStatus": "0"})
        await entity.async_turn_on()
        body = connection.posts[0]
        expected = {
            "ecoMode": "1", "tempSel": "26", "windSpeed": "1",
            "windDirectionHorizontal": "4", "windDirectionVertical": "3",
            "silentSleepStatus": "0",
            # Eco leaves the display alone: the settings' 0, not the programme's 1.
            "screenDisplayStatus": "0",
        }
        sent = {**body["ancillaryParameters"], **body["parameters"]}
        self.assertEqual(expected, {key: str(sent[key]) for key in expected})

    async def test_heat_uses_the_heat_rule(self) -> None:
        connection = _Connection(_catalog())
        entity, _appliance_, _coordinator = await _switch(
            connection, {**_ON_COOL, "machMode": "4"})
        await entity.async_turn_on()
        body = connection.posts[0]
        self.assertEqual("PROGRAMS.AC.IOT_HEAT", body["programName"])
        self.assertEqual("20", str(body["parameters"]["tempSel"]))

    async def test_unavailable_when_off_or_without_eco(self) -> None:
        connection = _Connection(_catalog())
        entity, _appliance_, coordinator = await _switch(
            connection, {**_ON_COOL, "onOffStatus": "0"})
        self.assertFalse(entity.available)
        with self.assertRaises(HomeAssistantError):
            await entity.async_turn_on()
        self.assertEqual([], connection.posts)
        attributes = coordinator.data[entity._appliance_id]["attributes"]
        attributes.update({"onOffStatus": "1", "machMode": "2"})  # dry: no ecoMode
        self.assertFalse(entity.available)

    async def test_created_only_where_a_programme_lists_eco(self) -> None:
        catalog = _catalog()
        appliance = await _appliance(_Connection(catalog))
        self.assertTrue(switch.HonAcEcoModeSwitch.supports(appliance))
        bare = copy.deepcopy(catalog)
        for name in ("PROGRAMS.AC.IOT_COOL", "PROGRAMS.AC.IOT_HEAT"):
            bare["startProgram"][name] = _program("1", eco=False)
        appliance = await _appliance(_Connection(bare))
        self.assertFalse(switch.HonAcEcoModeSwitch.supports(appliance))

    async def test_history_start_with_eco_reads_on(self) -> None:
        connection = _Connection(_catalog())
        entity, appliance, _coordinator = await _switch(
            connection, {**_ON_COOL, "tempSel": "26", "windSpeed": "1",
                         "windDirectionHorizontal": "4", "windDirectionVertical": "3"})
        # An app start without the echoed rule: the catalog's rule is used.
        appliance._command_history = [{"command": {
            "commandName": "startProgram", "programName": "PROGRAMS.AC.IOT_COOL",
            "timestamp": "2026-12-01T10:00:00.000Z",
            "ancillaryParameters": {"ecoMode": "1"}}}]
        self.assertTrue(entity.is_on)

    async def test_an_eco_start_from_another_client_reads_on_after_the_poll(self) -> None:
        connection = _Connection(_catalog())
        entity, appliance, _coordinator = await _switch(
            connection, {**_ON_COOL, "tempSel": "26", "windSpeed": "1",
                         "windDirectionHorizontal": "4", "windDirectionVertical": "3"})
        self.assertFalse(entity.is_on)
        # The poll's context read brings the app's start in its commandHistory slot;
        # /history is not read again.
        appliance._attributes["commandHistory"] = {"command": {
            "commandName": "startProgram", "programName": "PROGRAMS.AC.IOT_COOL",
            "timestamp": "2026-12-01T10:00:00.000Z",
            "ancillaryParameters": {"ecoMode": "1"}}}
        self.assertTrue(entity.is_on)


_ECHO = {"typology": "range", "category": "command", "mandatory": 1, "defaultValue": "0",
         "minimumValue": "0", "maximumValue": "1", "incrementValue": "1"}


def _echo_catalog() -> dict:
    """`_catalog()` with the key beep where the real AC declares it (issue #152).

    The dumps of mik (2026-08-15) and aires (2026-11-09) declare `echoStatus` in
    `settings`, in every `startProgram` category and in `stopProgram`, mandatory,
    range 0..1, default 0.
    """
    catalog = _catalog()
    for program in catalog["startProgram"].values():
        program["parameters"]["echoStatus"] = dict(_ECHO)
    catalog["settings"] = {"setParameters": {
        "description": "", "protocolType": "", "parameters": {"echoStatus": dict(_ECHO)}}}
    catalog["stopProgram"] = {"description": "", "protocolType": "", "parameters": {
        "onOffStatus": {"typology": "fixed", "category": "command", "mandatory": 1,
                        "fixedValue": "0"},
        "echoStatus": dict(_ECHO)}}
    return catalog


class KeyBeepOnProgramsTest(unittest.IsolatedAsyncioTestCase):
    """Issue #152: the Eco start carries the key beep Home Assistant set.

    maybejoe (2026-12-05): with the beep off, a start beeped, because `startProgram`
    went out with its own `echoStatus` default 0. The climate sends are covered in
    tests/test_ac_write_path.py `AcKeyBeepOnProgramsTest`.
    """

    async def test_the_eco_start_carries_the_silenced_beep(self) -> None:
        connection = _Connection(_echo_catalog())
        entity, appliance, _coordinator = await _switch(connection, _ON_COOL)
        appliance.commands["settings"].parameters["echoStatus"].value = "1"
        await entity.async_turn_on()
        body = connection.posts[-1]
        self.assertEqual("1", body["ancillaryParameters"]["ecoMode"])
        self.assertEqual("1", str(body["parameters"]["echoStatus"]))
        # For this send only: the programme keeps its own default for the next start.
        cool = appliance.commands["startProgram"].categories["iot_cool"]
        self.assertEqual("0", str(cool.parameters["echoStatus"].value))

    async def test_never_set_from_home_assistant_sends_the_default(self) -> None:
        connection = _Connection(_echo_catalog())
        entity, _appliance_, _coordinator = await _switch(connection, _ON_COOL)
        await entity.async_turn_on()
        self.assertEqual("0", str(connection.posts[-1]["parameters"]["echoStatus"]))


class NoteSentCommandTest(unittest.TestCase):
    def test_only_starts_are_kept(self) -> None:
        from custom_components.addhon.client.engine.appliance import HonAppliance

        appliance = HonAppliance(None, {"applianceTypeName": "AC", "macAddress": "x"})
        appliance.note_sent_command({"commandName": "settings", "parameters": {}})
        self.assertIsNone(appliance.last_sent_start)
        appliance.note_sent_command({
            "commandName": "startProgram", "programName": "P", "timestamp": "t",
            "parameters": {"tempSel": "26"}, "ancillaryParameters": {"ecoMode": "1"},
            "device": {"mobileId": "secret"}})
        self.assertEqual(
            {"command": {"commandName": "startProgram", "programName": "P",
                         "timestamp": "t", "parameters": {"tempSel": "26"},
                         "ancillaryParameters": {"ecoMode": "1"}}},
            appliance.last_sent_start)


if __name__ == "__main__":
    unittest.main()
