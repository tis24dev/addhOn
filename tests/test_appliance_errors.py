# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The `errors` register decoded as the hOn app's `errorBitmask` decodes it.

Every dump we hold reads 0 there, so these are synthetic values. The expected results
were produced by running a line-by-line JS transcription of `errorBitmask`
(apk2 decomp.txt @1551402-1551498) over the same inputs.
"""
from __future__ import annotations

import unittest

# Installs the Home Assistant stubs the integration package needs at import.
from tests.test_sensor_per_type import FakeCoordinator, FakeEntry, FakeHass

from custom_components.addhon.appliance_errors import (
    decode_errors,
    error_codes,
    error_state,
    is_no_error,
)

# raw -> (state the app keeps, every code)
_APP_CASES = {
    "04": ("04", ["04"]),
    "4": ("04", ["04"]),
    "10": ("10", ["10"]),
    "80": ("80", ["80"]),
    "8": ("08", ["08"]),
    "03": ("01", ["01", "02"]),
    "0C": ("04", ["04", "08"]),
    "A": ("02", ["02", "08"]),
    "ff": ("01", ["01", "02", "04", "08", "10", "20", "40", "80"]),
    "100": ("100", ["100"]),
    "101": ("01", ["01", "100"]),
    "-3": ("01", ["01", "02"]),
    "1g": ("1g", ["1g"]),
    "xyz": ("xyz", []),
    "0x3": ("x3", []),
}


class DecodeErrorsTest(unittest.TestCase):
    def test_matches_the_app(self) -> None:
        for raw, expected in _APP_CASES.items():
            with self.subTest(raw=raw):
                self.assertEqual(decode_errors(raw), expected)

    def test_zero_is_padded_like_the_app(self) -> None:
        for raw in ("0", "00", "0000"):
            with self.subTest(raw=raw):
                self.assertEqual(decode_errors(raw), ("00", []))

    def test_values_the_app_does_not_decode_come_back_untouched(self) -> None:
        for raw in (None, "", 4, 0):
            with self.subTest(raw=raw):
                self.assertEqual(decode_errors(raw), (raw, []))


class ErrorStateTest(unittest.TestCase):
    def test_no_fault_keeps_its_spelling(self) -> None:
        for raw in ("0", "00", "0000"):
            with self.subTest(raw=raw):
                self.assertTrue(is_no_error(raw))
                self.assertEqual(error_state(raw), raw)
                self.assertEqual(error_codes(raw), [])

    def test_a_fault_shows_the_app_code(self) -> None:
        self.assertEqual(error_state("03"), "01")
        self.assertEqual(error_codes("03"), ["01", "02"])
        self.assertEqual(error_state("4"), "04")
        self.assertEqual(error_codes("4"), ["04"])

    def test_missing_and_non_string_values(self) -> None:
        self.assertIsNone(error_state(None))
        self.assertTrue(is_no_error(None))
        self.assertEqual(error_state(0), "0")
        self.assertTrue(is_no_error(0))
        self.assertEqual(error_state(4), "4")
        self.assertFalse(is_no_error(4))
        self.assertEqual(error_codes(4), [])


class ErrorsSensorTest(unittest.IsolatedAsyncioTestCase):
    """The table wiring: WM/WD/TD decode, the Laundry Centre rows stay raw."""

    async def _entities(self, app_type: str, attributes: dict) -> dict:
        from custom_components.addhon import sensor
        from custom_components.addhon.const import DOMAIN

        uid = f"{app_type.lower()}-1"
        data = {
            uid: {
                "type": app_type,
                "name": app_type,
                "attributes": attributes,
                "settings": {},
            }
        }
        coordinator = FakeCoordinator(data)
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator}}})
        added: list = []
        await sensor.async_setup_entry(hass, FakeEntry(), added.extend)
        return {e._attr_unique_id: e for e in added}

    async def test_washer_dryer_and_dryer_decode(self) -> None:
        from custom_components.addhon.sensor import HonErrorsSensor

        for app_type in ("WM", "WD", "TD"):
            with self.subTest(app_type=app_type):
                entities = await self._entities(app_type, {"errors": "0C"})
                entity = entities[f"{app_type.lower()}-1_errors"]
                self.assertIsInstance(entity, HonErrorsSensor)
                self.assertEqual(entity.native_value, "04")
                self.assertEqual(entity.extra_state_attributes["codes"], ["04", "08"])

    async def test_no_fault_is_unchanged(self) -> None:
        entities = await self._entities("WM", {"errors": "0"})
        entity = entities["wm-1_errors"]
        self.assertEqual(entity.native_value, "0")
        self.assertEqual(entity.extra_state_attributes["codes"], [])

    async def test_laundry_centre_rows_stay_raw(self) -> None:
        from custom_components.addhon.sensor import HonErrorsSensor

        entities = await self._entities("LC", {"WMerrors": "0C", "TDerrors": "03"})
        rows = [e for uid, e in entities.items() if uid and uid.endswith("_errors")]
        self.assertEqual(len(rows), 2)
        for entity in rows:
            self.assertNotIsInstance(entity, HonErrorsSensor)
        self.assertEqual(sorted(e.native_value for e in rows), ["03", "0C"])


if __name__ == "__main__":
    unittest.main()
