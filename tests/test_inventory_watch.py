# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The inventory notice's signature and its two-read confirmation (client/inventory.py)."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "custom_components/addhon/client/inventory.py"
_spec = importlib.util.spec_from_file_location("addhon_inventory", _PATH)
inventory = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inventory)


def _entry(mac, fw="1.0", series="s1"):
    return {"macAddress": mac, "firmwareId": "f", "fwVersion": fw, "series": series,
            "seriesVersion": "v"}


class SignatureTest(unittest.TestCase):
    def test_entries_without_a_mac_are_left_out(self) -> None:
        sig = inventory.inventory_signature(
            [_entry("A"), {"macAddress": ""}, {"nickName": "vwc"}, "junk", _entry("B")]
        )
        self.assertEqual({"A", "B"}, set(sig))

    def test_not_a_list_is_empty(self) -> None:
        self.assertEqual({}, inventory.inventory_signature(None))


class WatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.base = inventory.inventory_signature([_entry("A"), _entry("B")])
        self.watch = inventory.InventoryWatch(self.base)

    def test_unchanged_reports_nothing(self) -> None:
        self.assertEqual({}, self.watch.observe(dict(self.base)))

    def test_a_change_is_reported_on_the_second_read_in_a_row(self) -> None:
        new = inventory.inventory_signature([_entry("A", fw="2.0"), _entry("C")])
        self.assertIsNone(self.watch.observe(new))
        self.assertEqual({"added": 1, "removed": 1, "updated": 1}, self.watch.observe(new))

    def test_a_change_that_flips_back_is_never_reported(self) -> None:
        new = inventory.inventory_signature([_entry("A")])
        self.assertIsNone(self.watch.observe(new))
        self.assertEqual({}, self.watch.observe(dict(self.base)))
        self.assertIsNone(self.watch.observe(new))   # confirmation starts again

    def test_two_different_changes_in_a_row_wait_for_confirmation(self) -> None:
        one = inventory.inventory_signature([_entry("A")])
        two = inventory.inventory_signature([_entry("B")])
        self.assertIsNone(self.watch.observe(one))
        self.assertIsNone(self.watch.observe(two))


if __name__ == "__main__":
    unittest.main()
