# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Issue #160 through the real engine: what an AC start carries from `settings`.

`ac_command.program_settings` tries every value on the programme's own setter, in the
order the sender assigns them, with the rules firing as they do on the wire. These
cases POST through the real `HonAppliance`, `HonCommand` and `HonApi` (the harness of
`test_ac_eco`), so a value the setter would refuse, or a rule an earlier value fires,
shows up as the body sent or as the start aborted.
"""
from __future__ import annotations

import unittest

from tests.test_ac_eco import _appliance
from tests.test_wm_wd_energy_label import _Client, _Connection, _Hass

from custom_components.addhon import ac_command, program_options  # noqa: E402

_LOUVRE_V = [1, 2, 3, 4, 5, 6, 7, 8]


def _enum(default: str, values: list) -> dict:
    return {"typology": "enum", "category": "command", "mandatory": 1,
            "defaultValue": default, "enumValues": values}


def _start(*, mach_mode_free: bool, rules: dict | None = None) -> dict:
    mach_mode = (
        _enum("0", [0, 1, 2, 4, 6]) if mach_mode_free
        else {"typology": "fixed", "category": "command", "mandatory": 1, "fixedValue": "4"}
    )
    ancillaries: dict = {}
    if rules:
        ancillaries["programRules"] = {"category": "rule", "mandatory": 0,
                                       "typology": "fixed", "fixedValue": rules}
    return {
        "description": "", "protocolType": "",
        "parameters": {
            "onOffStatus": {"typology": "fixed", "category": "command", "mandatory": 1,
                            "fixedValue": "1"},
            "machMode": mach_mode,
            "tempSel": {"typology": "range", "category": "command", "mandatory": 1,
                        "defaultValue": "22", "minimumValue": "16", "maximumValue": "30",
                        "incrementValue": "1"},
            "windSpeed": _enum("5", [1, 2, 3, 5]),
            "windDirectionVertical": _enum("5", [1, 2, 3, 4, 5, 6, 8]),
            "selfCleaningStatus": _enum("0", [0, 1]),
        },
        "ancillaryParameters": ancillaries,
    }


def _settings() -> dict:
    return {"setParameters": {"description": "", "protocolType": "", "parameters": {
        "onOffStatus": _enum("0", [0, 1]),
        "machMode": _enum("0", [0, 1, 2, 4, 6]),
        "tempSel": {"typology": "range", "category": "command", "mandatory": 1,
                    "defaultValue": "22", "minimumValue": "16", "maximumValue": "30",
                    "incrementValue": "0.5"},
        "windSpeed": _enum("5", [1, 2, 3, 5]),
        "windDirectionVertical": _enum("5", [0, *_LOUVRE_V]),
        "selfCleaningStatus": _enum("0", [0, 1]),
    }}}


async def _send(start: dict, program: str, settings_values: dict, extra=None):
    connection = _Connection({
        "applianceModel": {"attributes": []},
        "startProgram": {f"PROGRAMS.AC.{program.upper()}": start},
        "settings": _settings(),
    })
    appliance = await _appliance(connection)
    for key, value in settings_values.items():
        appliance.commands["settings"].parameters[key].value = value
    await program_options.async_send_program(
        _Hass(), _Client(), appliance, program,
        ac_command.program_settings(appliance, program, extra=extra),
    )
    return connection.posts[-1]["parameters"], appliance


class AcProgramSettingsEngineTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_start_carries_the_unit_settings(self) -> None:
        sent, _ = await _send(
            _start(mach_mode_free=False), "iot_heat",
            {"tempSel": "18", "windSpeed": "2", "windDirectionVertical": "7"},
        )
        # 7 is not among this programme's louvre values: the safe fixed position.
        self.assertEqual(
            ("4", "18", "2", "2", "1"),
            (str(sent["machMode"]), str(sent["tempSel"]), sent["windSpeed"],
             sent["windDirectionVertical"], sent["onOffStatus"]),
        )

    async def test_the_last_mode_is_resumed_and_self_clean_stays_off(self) -> None:
        sent, _ = await _send(
            _start(mach_mode_free=True), "iot_simple_start",
            {"machMode": "4", "onOffStatus": "0", "selfCleaningStatus": "1"},
        )
        self.assertEqual(
            ("4", "1", "0"),
            (sent["machMode"], sent["onOffStatus"], sent["selfCleaningStatus"]),
        )

    async def test_a_mode_programme_keeps_its_own_mode(self) -> None:
        # A mode's programme that left machMode free must still start that mode, not
        # the one the unit runs (owner's decision of 2026-12-17).
        sent, _ = await _send(_start(mach_mode_free=True), "iot_heat", {"machMode": "1"})
        self.assertEqual("0", sent["machMode"])

    async def test_an_off_grid_setpoint_keeps_the_programme_value(self) -> None:
        sent, _ = await _send(_start(mach_mode_free=False), "iot_heat", {"tempSel": "22.5"})
        self.assertEqual("22", str(sent["tempSel"]))

    async def test_a_rule_an_earlier_value_fires_is_not_undone(self) -> None:
        # machMode 6 fixes the fan at 1; the fan's own "5" from settings is then refused
        # by the setter, so it is left out instead of aborting the start.
        rules = {"windSpeed": {"machMode": {"6": {"typology": "fixed", "fixedValue": "1"}}}}
        sent, _ = await _send(
            _start(mach_mode_free=True, rules=rules), "iot_simple_start",
            {"machMode": "6", "windSpeed": "5"},
        )
        self.assertEqual(("6", "1"), (sent["machMode"], sent["windSpeed"]))

    async def test_the_trial_leaves_the_programme_as_it_was(self) -> None:
        _, appliance = await _send(
            _start(mach_mode_free=False), "iot_heat", {"tempSel": "18", "windSpeed": "2"}
        )
        params = appliance.commands["startProgram"].parameters
        self.assertEqual(("22", "5"), (str(params["tempSel"].value), params["windSpeed"].value))

    async def test_extra_goes_on_top(self) -> None:
        sent, _ = await _send(
            _start(mach_mode_free=False), "iot_heat", {"tempSel": "18"},
            extra={"tempSel": "25"},
        )
        self.assertEqual("25", str(sent["tempSel"]))
