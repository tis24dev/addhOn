# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A push naming a numbered option slot the catalog maps is recorded for the dump.

The hOn app never translates an `optN` it reads (apk2 decomp.txt @993275-993371,
@3217930-3217960). Our dumps show `optN` in the shadow only on slots the catalog does
not map, so a mapped one is recorded (slot, mapped name, when) for Download
Diagnostics only: nothing is renamed and the value is not touched.
"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _golden import install_stubs  # noqa: E402

install_stubs()

from custom_components.addhon import diagnostics  # noqa: E402
from test_pushed_keys import _appliance  # noqa: E402
from test_follow_started_elsewhere import CloudDouble  # noqa: E402
from test_running_cycle_name import _WM_COMMANDS, _shadow  # noqa: E402
# Imported through the MQTT tests, which stub `awscrt` before loading the transport.
from test_transport_mqtt import (  # noqa: E402
    FakeAppliance,
    FakeHon,
    NativeMqttClient,
    _packet,
)

_TOPIC = "haier/things/MAC/event/appliancestatus/update"


class EngineRecordTest(unittest.TestCase):
    def setUp(self) -> None:
        self.app = _appliance(CloudDouble(_WM_COMMANDS, [], _shadow("115", "1")))
        self.app._appliance_model = {
            "options": {"opt1": "prewash", "opt2": "", "opt3": 7, "opt4": "opt4"},
        }

    def test_a_mapped_slot_is_recorded_with_its_name_and_instant(self) -> None:
        before = datetime.now(timezone.utc)
        self.app.note_pushed_option_slot("opt1")
        rows = self.app.pushed_option_slots
        self.assertEqual(["opt1"], list(rows))
        self.assertEqual("prewash", rows["opt1"]["name"])
        self.assertGreaterEqual(rows["opt1"]["at"], before)
        self.assertEqual(timezone.utc, rows["opt1"]["at"].tzinfo)

    def test_anything_else_is_not_recorded(self) -> None:
        # Unmapped, empty, non-string, self-named, out of opt1..opt9, not a slot.
        for name in ("opt2", "opt3", "opt4", "opt5", "opt10", "opt0", "temp", "xopt1"):
            self.app.note_pushed_option_slot(name)
        self.assertEqual({}, self.app.pushed_option_slots)

    def test_a_broken_catalog_never_raises(self) -> None:
        self.app._appliance_model = {"options": ["opt1"]}
        self.app.note_pushed_option_slot("opt1")
        self.assertEqual({}, self.app.pushed_option_slots)

    def test_the_dump_gets_a_copy(self) -> None:
        self.app.note_pushed_option_slot("opt1")
        self.app.pushed_option_slots["opt1"]["name"] = "changed"
        self.assertEqual("prewash", self.app.pushed_option_slots["opt1"]["name"])


class _SlotAppliance(FakeAppliance):
    def __init__(self, topic: str) -> None:
        super().__init__(topic)
        self.noted: list[str] = []

    def note_pushed_option_slot(self, name: str) -> None:
        self.noted.append(name)


class MqttHookTest(unittest.TestCase):
    def test_every_pushed_name_is_offered_and_the_value_is_untouched(self) -> None:
        app = _SlotAppliance(_TOPIC)
        hon = FakeHon([app])
        NativeMqttClient(hon, "MID")._on_message(_packet(_TOPIC, {"parameters": [
            {"parName": "opt1", "parValue": "1"},
            {"parName": "temp", "parValue": "5"},
            {"parValue": "x"},
        ]}))
        self.assertEqual(["opt1", "temp"], app.noted)
        self.assertEqual(
            {"parName": "temp", "parValue": "5"},
            app.attributes["parameters"]["temp"].updated,
        )
        self.assertEqual(1, hon.notified)

    def test_an_appliance_without_the_hook_still_takes_the_push(self) -> None:
        app = FakeAppliance(_TOPIC)
        hon = FakeHon([app])
        NativeMqttClient(hon, "MID")._on_message(
            _packet(_TOPIC, {"parameters": [{"parName": "opt1", "parValue": "1"}]})
        )
        self.assertEqual(1, hon.notified)


class _DumpAppliance:
    def __init__(self, rows) -> None:
        self.pushed_option_slots = rows


class DiagnosticsSectionTest(unittest.TestCase):
    def test_slot_name_and_utc_instant(self) -> None:
        at = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
        out = diagnostics._pushed_option_slots(
            _DumpAppliance({"opt1": {"name": "prewash", "at": at}})
        )
        self.assertEqual(
            {"opt1": {"name": "prewash", "at": "2026-12-01T10:00:00+00:00"}}, out
        )

    def test_empty_and_unknown_are_told_apart(self) -> None:
        self.assertEqual({}, diagnostics._pushed_option_slots(_DumpAppliance({})))
        self.assertIsNone(diagnostics._pushed_option_slots(object()))
        self.assertIsNone(diagnostics._pushed_option_slots(_DumpAppliance(None)))

    def test_a_malformed_row_is_dropped(self) -> None:
        out = diagnostics._pushed_option_slots(
            _DumpAppliance({"opt1": "prewash", "opt2": {"name": "steam", "at": None}})
        )
        self.assertEqual({"opt2": {"name": "steam", "at": None}}, out)


if __name__ == "__main__":
    unittest.main()
