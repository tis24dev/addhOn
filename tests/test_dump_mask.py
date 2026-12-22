# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The appliance-level attributes in the diagnostics file (#158), for every type.

Names are shown, values only for the keys known to be a version or a type; the rest
gives its type and length.
"""
from __future__ import annotations

import json
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _golden import install_stubs  # noqa: E402

install_stubs()

import _aw  # noqa: E402
from custom_components.addhon import const, diagnostics, dump_mask  # noqa: E402

# A real heat-pump water heater's attributes, and what the app's own sample adds.
ATTRIBUTES = {
    "acuVersion": "0.0.0",
    "chipset": 1,
    "dictionaryId": 491,
    "eppParserSet": 1,
    "fwLabel": "iotfw_epp_ulg",
    "idfVersion": "4.4.5",
    "kernelVersion": "10.4.3",
    "lang": "it-IT",
    "uiVersion": "01.00.00",
    "userId": "0011q00000xXxXxXAA",
    "httpEndpoint": "https://example.invalid",
    "configSetup": "05",
}


def _block(info, app_type: str = "HW") -> dict:
    appliance = types.SimpleNamespace(info=info, commands={}, attributes={})
    data = {"appliance": appliance, "type": app_type, "attributes": {}}
    return diagnostics._appliance_block("id-1", data)["appliance_attributes"]


class ApplianceAttributesTest(unittest.TestCase):
    def test_every_name_shows_and_only_the_known_values_do(self) -> None:
        block = _block({"attributes": ATTRIBUTES})
        self.assertEqual("present", block["state"])
        self.assertEqual("object", block["form"])
        self.assertEqual(
            {
                "acuVersion": "0.0.0",
                "chipset": 1,
                "dictionaryId": {"type": "int", "len": 3},
                "eppParserSet": {"type": "int", "len": 1},
                "fwLabel": "iotfw_epp_ulg",
                "idfVersion": "4.4.5",
                "kernelVersion": "10.4.3",
                "lang": {"type": "str", "len": 5},
                "uiVersion": "01.00.00",
                "userId": {"type": "str", "len": 18},
                "httpEndpoint": {"type": "str", "len": 23},
                "configSetup": "05",
            },
            block["values"],
        )

    def test_every_type_has_the_block(self) -> None:
        kinds = [v for k, v in vars(const).items() if k.startswith("APPLIANCE_")
                 and isinstance(v, str)]
        self.assertIn("AW", kinds)
        for kind in (*kinds, "ZZ"):
            with self.subTest(type=kind):
                values = _block({"attributes": ATTRIBUTES}, kind)["values"]
                self.assertEqual(set(ATTRIBUTES), set(values))
                self.assertNotIn("0011q", json.dumps(values))

    def test_the_states_are_told_apart(self) -> None:
        rows = [{"parName": "dhwType", "parValue": "1"}, {"parName": "x", "parValue": 7}]
        cases = (
            ({}, {"state": "absent", "values": {}}),
            (None, {"state": "absent", "values": {}}),
            ({"attributes": None}, {"state": "null", "values": {}}),
            ({"attributes": []}, {"state": "empty", "form": "list", "values": {}}),
            ({"attributes": {}}, {"state": "empty", "form": "object", "values": {}}),
            (
                {"attributes": rows},
                {
                    "state": "present",
                    "form": "list",
                    "values": {"dhwType": "1", "x": {"type": "int", "len": 1}},
                },
            ),
            (
                {"attributes": ["loose"]},
                {
                    "state": "unexpected",
                    "found": {"type": "list", "len": 1},
                    "values": {},
                },
            ),
            (
                {"attributes": "text"},
                {
                    "state": "unexpected",
                    "found": {"type": "str", "len": 4},
                    "values": {},
                },
            ),
        )
        for info, expected in cases:
            with self.subTest(info=info):
                block = _block(info)
                self.assertEqual("setup", block.pop("as_of"))
                self.assertIn("set up", block.pop("caveat"))
                self.assertEqual(expected, block)

    def test_an_appliance_without_info_has_no_attributes(self) -> None:
        block = diagnostics._appliance_block("id-1", {"type": "HW", "attributes": {}})
        self.assertEqual("absent", block["appliance_attributes"]["state"])

    def test_the_real_engine_hands_over_the_list_it_was_given(self) -> None:
        app = _aw.appliance(
            info={"attributes": [{"parName": "zone1Type", "parValue": "4"}]}
        )
        block = diagnostics._appliance_block("id-1", _aw.snapshot(app)[app.unique_id])
        self.assertEqual({"zone1Type": "4"}, block["appliance_attributes"]["values"])

    def test_the_block_is_json(self) -> None:
        json.dumps(_block({"attributes": {"a": object(), "b": [1], 3: {"c": 1}}}))
        rows = [{"parName": ["odd"], "parValue": 1}]
        self.assertEqual("present", _block({"attributes": rows})["state"])


class NamesTest(unittest.TestCase):
    def test_a_name_shaped_like_a_mac_is_hidden(self) -> None:
        names = (
            "aa-bb-cc-dd-ee-ff", "AA:BB:CC:DD:EE:FF", "aabbccddeeff", "aabb.ccdd.eeff",
            "aa_bb_cc_dd_ee_ff", "macAABBCCDDEEFF", "010203040506",
        )
        for name in names:
            with self.subTest(name=name):
                self.assertEqual("***", dump_mask.visible_name(name))
        values = _block({"attributes": dict.fromkeys(names, "x")})["values"]
        self.assertEqual(len(names), len(values))
        self.assertTrue(all(name.startswith("***") for name in values))

    def test_the_known_names_are_not(self) -> None:
        for name in (*ATTRIBUTES, *dump_mask.CLEAR_ATTRIBUTES, *_aw.FIXTURE["shadow"]):
            with self.subTest(name=name):
                self.assertEqual(name, dump_mask.visible_name(name))

    def test_no_identity_network_or_position_key_is_ever_allowed(self) -> None:
        import re

        bad = re.compile(
            r"user|account|serial|mac|ssid|ip$|wifi|endpoint|lat|lon|address|mail|lang",
            re.I,
        )
        self.assertEqual(
            [], [name for name in dump_mask.CLEAR_ATTRIBUTES if bad.search(name)]
        )
        self.assertFalse(
            {name.lower() for name in dump_mask.CLEAR_ATTRIBUTES}
            & diagnostics._TO_REDACT
        )


class ValuesTest(unittest.TestCase):
    def test_a_mac_inside_a_value_in_clear_is_hidden(self) -> None:
        for text in (
            "aa-bb-cc-dd-ee-ff", "AA:BB:CC:DD:EE:FF", "aabbccddeeff", "aabb.ccdd.eeff",
            "aa_bb_cc_dd_ee_ff", "macAABBCCDDEEFF", "010203040506",
        ):
            with self.subTest(text=text):
                self.assertNotIn(text[-6:], dump_mask.clear(f"v1 {text}"))

    def test_dates_and_versions_are_left_alone(self) -> None:
        for text in (
            "2026-12-05T13:05:23.000Z", "2026-11-03 14:00", "2026-12-05 13:05:23",
            "10.4.3", "25.04.27", "00:00", "1796473915989", "0B", "iotfw_epp_ulg",
        ):
            with self.subTest(text=text):
                self.assertEqual(text, dump_mask.clear(text))

    def test_a_text_too_long_or_with_an_address_gives_its_shape(self) -> None:
        self.assertEqual({"type": "str", "len": 65}, dump_mask.clear("x" * 65))
        self.assertEqual({"type": "str", "len": 7}, dump_mask.clear("a@b.com"))
        self.assertEqual({"type": "object", "len": 1}, dump_mask.clear({"a": 1}))

    def test_null_and_empty_stay(self) -> None:
        self.assertIsNone(dump_mask.shape(None))
        self.assertEqual("", dump_mask.shape(""))
        self.assertEqual({"type": "bool"}, dump_mask.shape(False))
        self.assertEqual({"type": "int", "len": 1}, dump_mask.shape(0))


if __name__ == "__main__":
    unittest.main()
