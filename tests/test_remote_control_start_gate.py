# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The program start refused while remote control is off on the panel.

User decision of 2026-12-01 (apk2/analysis/repo-esterni-2026-12-01-giro2/README.md,
point 6): only the START is gated, only when `remoteCtrValid` is exactly "0", on WM, WD,
TD, DW, OV, MW and LC (one flag per LC unit). An absent flag or any other value leaves
the start free; options, pause, stop and the hob power limit are never gated.
"""
from __future__ import annotations

import json
import types
import unittest
from pathlib import Path

from tests.test_program_options import (
    FakeClient,
    FakeCoordinator,
    FakeHass,
    Param,
    RecordingCommand,
)

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "addhon"

GATED = ("WM", "WD", "TD", "DW", "OV", "MW", "LC")
# The types the Start button exists for (APPLIANCE_PROGRAM_GROUP).
BUTTON_TYPES = ("WM", "WD", "TD", "DW")


def _getter(attributes: dict):
    return attributes.get


class StartBlockedTest(unittest.TestCase):
    def test_every_gated_type_blocks_only_on_zero(self) -> None:
        from custom_components.addhon.remote_control import start_blocked

        for app_type in GATED:
            with self.subTest(app_type=app_type):
                self.assertTrue(start_blocked(app_type, _getter({"remoteCtrValid": "0"})))
                self.assertFalse(start_blocked(app_type, _getter({"remoteCtrValid": "1"})))
                self.assertFalse(start_blocked(app_type, _getter({})))

    def test_numeric_zero_reads_like_the_string(self) -> None:
        from custom_components.addhon.remote_control import start_blocked

        for raw in (0, 0.0, " 0 "):
            with self.subTest(raw=raw):
                self.assertTrue(start_blocked("WM", _getter({"remoteCtrValid": raw})))

    def test_any_other_value_leaves_the_start_free(self) -> None:
        from custom_components.addhon.remote_control import start_blocked

        for raw in (None, "", "2", "00", "off", 1):
            with self.subTest(raw=raw):
                self.assertFalse(start_blocked("WM", _getter({"remoteCtrValid": raw})))

    def test_types_outside_the_decision_are_never_gated(self) -> None:
        from custom_components.addhon.remote_control import start_blocked

        for app_type in ("AC", "REF", "HW", "HO", "IH", "AP", "WC", None):
            with self.subTest(app_type=app_type):
                self.assertFalse(start_blocked(app_type, _getter({"remoteCtrValid": "0"})))

    def test_laundry_centre_reads_one_flag_per_unit(self) -> None:
        from custom_components.addhon.remote_control import start_blocked

        washer_off = _getter({"WMremoteCtrValid": "0", "TDremoteCtrValid": "1"})
        self.assertTrue(start_blocked("LC", washer_off, "WM"))
        self.assertFalse(start_blocked("LC", washer_off, "TD"))

        dryer_off = _getter({"WMremoteCtrValid": "1", "TDremoteCtrValid": "0"})
        self.assertFalse(start_blocked("LC", dryer_off, "WM"))
        self.assertTrue(start_blocked("LC", dryer_off, "TD"))

        # Absent per-unit flag: free, even with the unprefixed one at "0".
        unprefixed = _getter({"remoteCtrValid": "0"})
        self.assertFalse(start_blocked("LC", unprefixed, "WM"))
        self.assertFalse(start_blocked("LC", unprefixed, "TD"))
        self.assertFalse(start_blocked("LC", _getter({}), "WM"))

    def test_refusal_is_the_translated_error(self) -> None:
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.addhon.const import DOMAIN
        from custom_components.addhon.remote_control import raise_if_start_blocked

        with self.assertRaises(HomeAssistantError) as ctx:
            raise_if_start_blocked("DW", _getter({"remoteCtrValid": "0"}))
        self.assertEqual(DOMAIN, ctx.exception.translation_domain)
        self.assertEqual("remote_control_off", ctx.exception.translation_key)
        raise_if_start_blocked("DW", _getter({"remoteCtrValid": "1"}))
        raise_if_start_blocked("DW", _getter({}))


def _coordinator(app_type: str, commands: dict, attributes: dict) -> FakeCoordinator:
    return FakeCoordinator({
        "dev-1": {
            "type": app_type,
            "name": "Appliance",
            "appliance": types.SimpleNamespace(commands=commands),
            "attributes": attributes,
            "settings": {},
        }
    })


def _button(coordinator, command_name: str):
    from custom_components.addhon.button import HonProgramCommandButton

    if command_name == "startProgram":
        kwargs = dict(unique_suffix="start_program", translation_key="start_program",
                      icon="mdi:play-circle")
    else:
        kwargs = dict(unique_suffix="stop_program", translation_key="stop_program",
                      icon="mdi:stop-circle", command_parameters={"onOffStatus": "0"})
    button = HonProgramCommandButton(
        coordinator, "dev-1", FakeClient(), command_name=command_name, **kwargs
    )
    button.hass = FakeHass()
    return button


class StartButtonGateTest(unittest.IsolatedAsyncioTestCase):
    async def test_start_refused_with_flag_zero_sends_nothing(self) -> None:
        from homeassistant.exceptions import HomeAssistantError

        for app_type in BUTTON_TYPES:
            with self.subTest(app_type=app_type):
                start = RecordingCommand(
                    {"program": Param(values={"1": "A", "2": "B"}), "spinSpeed": Param("0")}
                )
                coordinator = _coordinator(
                    app_type, {"startProgram": start}, {"remoteCtrValid": "0"}
                )
                coordinator.pending_programs = {"dev-1": "2"}
                coordinator.pending_options = {"dev-1": {"spinSpeed": "800"}}
                button = _button(coordinator, "startProgram")

                with self.assertRaises(HomeAssistantError) as ctx:
                    await button.async_press()

                self.assertEqual("remote_control_off", ctx.exception.translation_key)
                self.assertEqual(0, start.send_calls)
                # Nothing touched: the program and the options stay for a later Start.
                self.assertIsNone(start.parameters["program"].value)
                self.assertEqual("0", start.parameters["spinSpeed"].value)
                self.assertEqual({"dev-1": "2"}, coordinator.pending_programs)
                self.assertEqual({"dev-1": {"spinSpeed": "800"}}, coordinator.pending_options)
                self.assertEqual(0, coordinator.refreshes)

    async def test_start_sent_with_flag_one_or_absent(self) -> None:
        for app_type in BUTTON_TYPES:
            for attributes in ({"remoteCtrValid": "1"}, {}):
                with self.subTest(app_type=app_type, attributes=attributes):
                    start = RecordingCommand({"program": Param(values={"1": "A"})})
                    coordinator = _coordinator(app_type, {"startProgram": start}, attributes)
                    await _button(coordinator, "startProgram").async_press()
                    self.assertEqual(1, start.send_calls)

    async def test_stop_is_never_gated(self) -> None:
        for app_type in BUTTON_TYPES:
            with self.subTest(app_type=app_type):
                stop = RecordingCommand({"onOffStatus": Param("1")})
                coordinator = _coordinator(
                    app_type, {"stopProgram": stop}, {"remoteCtrValid": "0"}
                )
                await _button(coordinator, "stopProgram").async_press()
                self.assertEqual(1, stop.send_calls)
                self.assertEqual("0", stop.parameters["onOffStatus"].value)


class RemoteControlOffTranslationTest(unittest.TestCase):
    def test_message_in_strings_and_every_shipped_language(self) -> None:
        files = [COMPONENT / "strings.json"] + [
            COMPONENT / "translations" / f"{lang}.json"
            for lang in ("en", "it", "fr", "pt", "pt-BR")
        ]
        for path in files:
            with self.subTest(file=path.name):
                data = json.loads(path.read_text(encoding="utf-8"))
                message = data["exceptions"]["remote_control_off"]["message"]
                self.assertTrue(message.strip())


if __name__ == "__main__":
    unittest.main()
