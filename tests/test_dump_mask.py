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

    def test_the_setup_of_an_air_to_water_heat_pump_shows(self) -> None:
        # All that the app reads for an AW from the attributes of the appliance.
        setup = {
            "configSetup": "05",
            "zone1Type": "1",
            "zone2Type": "4",
            "dhwType": "1",
            "bufferTankStatus": "0",
            "dhwTankHeaterStatus": "1",
            "auxiliaryHeatSource": "2",
            "tempDeltaDhw": "-10",
        }
        self.assertEqual(setup, _block({"attributes": setup}, "AW")["values"])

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


    def test_a_name_holding_an_address_is_hidden(self) -> None:
        for name in ("anna@example.invalid", "@anna", "id@7"):
            with self.subTest(name=name):
                self.assertEqual("***", dump_mask.visible_name(name))

    def test_a_field_name_is_told_from_an_id(self) -> None:
        for name in ("errorCode", "zone1", "D", "tempSelTempCon16"):
            self.assertEqual(name, dump_mask.safe_name(name))
        for name in ("Mia Casa", "eu-west-1", "room12345", "x" * 41, "1abc"):
            with self.subTest(name=name):
                self.assertEqual("***", dump_mask.safe_name(name))


class ValuesTest(unittest.TestCase):
    def test_a_mac_inside_a_value_in_clear_is_hidden(self) -> None:
        for text in (
            "aa-bb-cc-dd-ee-ff", "AA:BB:CC:DD:EE:FF", "aabbccddeeff", "aabb.ccdd.eeff",
            "aa_bb_cc_dd_ee_ff", "macAABBCCDDEEFF", "010203040506", "aabbcc-ddeeff",
            "AABBCC:DDEEFF",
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

    def test_a_number_of_twelve_digits_is_hidden(self) -> None:
        self.assertEqual("***", dump_mask.clear(112233445566))
        self.assertEqual("***", dump_mask.clear(112233445566.0))
        for number in (0, 26.5, -10, 1796473915989, 11223344556, True):
            with self.subTest(number=number):
                self.assertIs(number, dump_mask.clear(number))

    def test_decimals_are_not_a_mac(self) -> None:
        # Seen in a local file: a float with exactly twelve decimals.
        for number in (1.900000000202, 0.123456789012, 1.234567890123e-05, 112233445566.7):
            with self.subTest(number=number):
                self.assertIs(number, dump_mask.clear(number))
        self.assertEqual("0.123456789012", dump_mask.clear("0.123456789012"))

    def test_an_error_register_is_a_bit_mask_and_not_a_mac(self) -> None:
        # '100000000000' is what a washer sent for an error (#138, 2026-11-21).
        for name in (
            "errors", "error", "WMerrors", "TDerrors", "errorZ1", "errorZ6",
            "errorProbe1", "errorProbe2", "errorsTempCon1", "errorsTempCon16",
        ):
            for value in ("100000000000", 100000000000, "0004000000c0"):
                with self.subTest(name=name, value=value):
                    self.assertEqual(value, dump_mask.without_mac(value, name))
        self.assertEqual("***", dump_mask.without_mac("100000000000", "sgType"))

    def test_a_text_about_an_error_is_no_register(self) -> None:
        for name in (
            "errorDescription", "errorMessage", "lastErrorText", "errorCode", "errorType",
            "last_error", "Errors", "errorsTempCon17", "myerrors", "errors2",
        ):
            for mac in ("aa:bb:cc:dd:ee:ff", "aa-bb-cc-dd-ee-ff", "aabbccddeeff"):
                with self.subTest(name=name, mac=mac):
                    text = f"unit {mac} not found"
                    self.assertEqual(
                        "unit *** not found", dump_mask.without_mac(text, name)
                    )
                    self.assertEqual("***", dump_mask.without_mac(mac, name))
                    self.assertEqual("unit *** not found", dump_mask.clear(text, name))

    def test_a_register_with_anything_but_hex_digits_in_it_is_no_mask(self) -> None:
        for value, shown in (
            ("aa:bb:cc:dd:ee:ff", "***"),
            ("AA-BB-CC-DD-EE-FF", "***"),
            ("aabb.ccdd.eeff", "***"),
            ("aabbcc-ddeeff", "***"),
            ("unit aabbccddeeff", "unit ***"),
            ("00 aabbccddeeff", "00 ***"),
        ):
            with self.subTest(value=value):
                self.assertEqual(shown, dump_mask.without_mac(value, "errors"))

    def test_zeros_and_compact_dates_are_not_a_mac(self) -> None:
        for value in ("000000000000", "202611031400", "202611031400-0000001688"):
            self.assertEqual(value, dump_mask.without_mac(value, "date"))
        self.assertEqual("***", dump_mask.without_mac("202699031400", "date"))

    def test_the_text_sent_decides_for_a_number_that_lost_its_zeros(self) -> None:
        self.assertEqual("***", dump_mask.without_mac(1122334455, "x", "001122334455"))
        self.assertEqual(1122334455, dump_mask.without_mac(1122334455, "x", "1122334455"))
        self.assertEqual(5, dump_mask.without_mac(5, "x", "05"))

    def test_null_and_empty_stay(self) -> None:
        self.assertIsNone(dump_mask.shape(None))
        self.assertEqual("", dump_mask.shape(""))
        self.assertEqual({"type": "bool"}, dump_mask.shape(False))
        self.assertEqual({"type": "int", "len": 1}, dump_mask.shape(0))


class PlainMacTest(unittest.TestCase):
    """A MAC without separators in the sections every type has (decision 2026-12-22)."""

    def _block(self, shadow: dict, app_type: str = "AW", **extra) -> dict:
        app = _aw.appliance(shadow)
        app._command_history = extra.get("history", [])
        entry = {**_aw.snapshot(app)[app.unique_id], "type": app_type}
        entry["attributes"].update(extra.get("attributes", {}))
        entry["statistics"] = extra.get("statistics", {})
        return diagnostics._appliance_block("id-1", entry)

    def test_it_does_not_leave_the_attributes_as_text_or_as_a_number(self) -> None:
        shadow = {
            "a": "001122334455",
            "b": "112233445566",
            "c": "aabbccddeeff",
            "d": "x aabb.ccdd.eeff y",
            "sgType": "aabbcc-ddeeff",
        }
        for app_type in ("AW", "WM", "AC", "REF", "ZZ"):
            with self.subTest(type=app_type):
                attributes = self._block(shadow, app_type)["attributes"]
                self.assertEqual(
                    {"a": "***", "b": "***", "c": "***", "d": "x *** y", "sgType": "***"},
                    {name: attributes[name] for name in shadow},
                )

    def test_nor_through_the_mirror_of_a_setting(self) -> None:
        # The engine copies the shadow into the setting of the same name.
        block = self._block(
            {"turboModeTime": "001122334455"},
            attributes={"settings.turboModeTime": 1122334455, "settings.machMode": 2},
        )
        self.assertEqual("***", block["attributes"]["settings.turboModeTime"])
        self.assertEqual(2, block["attributes"]["settings.machMode"])

    def test_a_setting_with_a_value_of_its_own_stays_readable(self) -> None:
        # Only the copy of the hidden value is hidden, not every setting of that name.
        block = self._block(
            {"turboModeTime": "001122334455"},
            attributes={"settings.turboModeTime": 30},
        )
        self.assertEqual("***", block["attributes"]["turboModeTime"])
        self.assertEqual(30, block["attributes"]["settings.turboModeTime"])

    def test_nor_from_what_is_nested_in_them(self) -> None:
        block = self._block(
            {}, attributes={"activity": {"note": ["aabbccddeeff", 112233445566, 7]}}
        )
        self.assertEqual({"note": ["***", "***", 7]}, block["attributes"]["activity"])

    def test_nor_from_the_command_history_or_the_statistics(self) -> None:
        block = self._block(
            {},
            history=[{"command": {"parameters": {"x": "001122334455", "y": "2"}}}],
            statistics={"x": 112233445566, "washes": 43, "packageId": "aabbccddeeff"},
        )
        self.assertEqual(
            {"x": "***", "y": "2"},
            block["command_history"]["entries"][0]["command"]["parameters"],
        )
        self.assertEqual(
            {"x": "***", "washes": 43, "packageId": "***"}, block["statistics"]
        )

    def test_nor_from_a_text_about_an_error(self) -> None:
        shadow = {
            "errors": "aa:bb:cc:dd:ee:ff",
            "errorDescription": "unit aabbccddeeff not found",
            "lastErrorText": "unit aa:bb:cc:dd:ee:ff not found",
        }
        attributes = self._block(shadow)["attributes"]
        self.assertEqual(
            {
                "errors": "***",
                "errorDescription": "unit *** not found",
                "lastErrorText": "unit *** not found",
            },
            {name: attributes[name] for name in shadow},
        )

    def test_every_other_value_is_printed_as_before(self) -> None:
        shadow = {
            "errors": "100000000000", "counter": "12345678901", "stamp": "1796473915989",
            "date": "2026-12-05", "long": "ABCDEF0123G456789", "half": "26,5",
            "compact": "202611031400", "zeros": "000000000000",
        }
        attributes = self._block(shadow)["attributes"]
        self.assertEqual(
            {
                "errors": 100000000000, "counter": 12345678901, "stamp": 1796473915989,
                "date": "2026-12-05", "long": "ABCDEF0123G456789", "half": 26.5,
                "compact": 202611031400, "zeros": 0,
            },
            {name: attributes[name] for name in shadow},
        )

    def test_the_raw_error_register_stays(self) -> None:
        raw = self._block({"errors": "000100000000"})["air_to_water"]["raw_shadow_values"]
        self.assertEqual({"errors": "000100000000"}, raw)


# A catalog that carries, by name or by value, everything the file must not show.
HOSTILE = {
    "userId": "SECRET-1",
    "ownerEmail": "secret@example.invalid",
    "latitude": 45.1234,
    "cognitoToken": "SECRET-2",
    "authInfo": {"cognitoTokenNew": "SECRET-3"},
    "note": "aabbccddeeff",
    "aa-bb-cc-dd-ee-ff": 1,
    "aabbccddeeff": {"x": "SECRET-4"},
    "applianceModel": {
        "id": 16600,
        "code": "SECRET-5",
        "userId": "SECRET-6",
        "cognitoToken": "SECRET-7",
        "latitude": 45.1234,
        "owner": {"id": "SECRET-8"},
        "attributes": [
            {"parName": "series", "parValue": "r290"},
            {"parName": "userId", "parValue": "SECRET-9"},
        ],
    },
    "settings": {
        "setParameters": {
            "description": "see aabbccddeeff",
            "parameters": {
                "machMode": {"typology": "fixed", "fixedValue": "2"},
                "accountId": {"typology": "fixed", "fixedValue": "SECRET-10"},
                "neutral": {"fixedValue": "0011q00000xXxXxXAA"},
                "contact": {"fixedValue": "secret@example.invalid"},
                "aa-bb-cc-dd-ee-ff": {"fixedValue": "aabbcc-ddeeff"},
                "number": {"fixedValue": 112233445566},
            },
        }
    },
}


class CatalogTest(unittest.TestCase):
    def test_the_real_catalog_loses_nothing(self) -> None:
        catalog = {
            **_aw.FIXTURE["commands"],
            # What the dump of #158 does not carry, as the cloud sends it for an AW.
            "applianceModel": {
                "id": 16600,
                "name": "ATW-A03N",
                "applianceTypeId": 27,
                "applianceTypeName": "AW",
                "brand": "haier",
                "connectivity": "wifi|ble",
                "attributes": [
                    {
                        "id": 147251,
                        "parName": name,
                        "parValue": value,
                        "status": 1,
                        "lastUpdate": "2024-10-07T21:55:56.123Z",
                    }
                    for name, value in _aw.FIXTURE["model_attributes"].items()
                ],
                "options": {},
            },
            "options": {},
            "dictionaryId": 645,
        }
        catalog["settings"] = {
            **catalog["settings"],
            "setConfig": {
                "description": "The message allows to set platform parameters",
                "parameters": {"httpEndpoint": {"fixedValue": ""}},
            },
        }
        catalog["stopProgram"] = {
            **catalog["stopProgram"],
            "description": "The message allows to change parameters values to "
            "enable/disable specific features ",
        }
        self.assertEqual(catalog, dump_mask.catalog(catalog))

    def test_a_hostile_catalog_shows_none_of_it(self) -> None:
        out = dump_mask.catalog(HOSTILE)
        text = json.dumps(out)
        for leak in ("SECRET", "example.invalid", "45.1234", "aabbcc", "ddeeff",
                     "aa-bb", "0011q", "112233445566"):
            with self.subTest(leak=leak):
                self.assertNotIn(leak, text)
        # And the rest is still there to read.
        self.assertEqual({"type": "str", "len": 8}, out["userId"])
        self.assertEqual({"type": "object", "len": 1}, out["authInfo"])
        self.assertEqual({"type": "str", "len": 12}, out["note"])
        parameters = out["settings"]["setParameters"]["parameters"]
        self.assertEqual({"typology": "fixed", "fixedValue": "2"}, parameters["machMode"])
        self.assertEqual({"type": "object", "len": 2}, parameters["accountId"])
        self.assertEqual("see ***", out["settings"]["setParameters"]["description"])
        self.assertEqual(
            [
                {"parName": "series", "parValue": "r290"},
                {"parName": "userId", "parValue": {"type": "str", "len": 8}},
            ],
            out["applianceModel"]["attributes"],
        )

    def test_a_rule_target_keeps_its_name_and_an_address_does_not(self) -> None:
        out = dump_mask.catalog({"startProgram": {"@allowCoolStatus": 1, "@a@b.it": 2}})
        self.assertEqual({"@allowCoolStatus": 1, "***": 2}, out["startProgram"])

    def test_names_that_identify_somebody(self) -> None:
        for name in ("userId", "USERID", "user_id", "ownerRef", "accountId", "eMail",
                     "lat", "lng", "gpsPosition", "geoHash", "homeAddress", "ssid",
                     "refreshToken", "personContactId", "nickName", "serialNumber",
                     "applianceId", "PK", "zipCode", "phoneNumber"):
            with self.subTest(name=name):
                self.assertTrue(dump_mask.identifies(name))
        real = {"machMode", "lastUpdate", "idTempCon1", "applianceModel", "parName",
                "applianceTypeId", "dictionaryId", "highOutdoorTempCurve1", "platform",
                "connectivity", "description", "mandatory", "status"}
        self.assertEqual(set(), {name for name in real if dump_mask.identifies(name)})


if __name__ == "__main__":
    unittest.main()
