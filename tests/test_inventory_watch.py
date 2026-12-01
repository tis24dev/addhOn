# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The inventory notice's signature and its two-read confirmation (client/inventory.py)."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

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

    def test_removed_names_the_macs_of_a_confirmed_list_only(self) -> None:
        # C2-3: the appliances that stop being polled.
        new = inventory.inventory_signature([_entry("A", fw="2.0"), _entry("C")])
        self.assertEqual(frozenset(), self.watch.removed)
        self.watch.observe(new)
        self.assertEqual(frozenset(), self.watch.removed)  # not confirmed yet
        self.watch.observe(new)
        self.assertEqual(frozenset({"B"}), self.watch.removed)
        self.watch.observe(inventory.inventory_signature([_entry("A")]))
        self.assertEqual(frozenset({"B"}), self.watch.removed)  # unconfirmed: unchanged
        self.watch.observe(dict(self.base))
        self.assertEqual(frozenset(), self.watch.removed)



def _module(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = sys.modules[name] = types.ModuleType(name)
    return module


class WatchStartTest(unittest.TestCase):
    """`_start_inventory_watch` (__init__.py): which baselines it watches."""

    def setUp(self) -> None:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        from _golden import install_stubs

        install_stubs()
        ir = _module("homeassistant.helpers.issue_registry")
        ir.IssueSeverity = getattr(
            ir, "IssueSeverity", type("IssueSeverity", (), {"WARNING": "warning"})
        )
        _module("homeassistant.helpers").issue_registry = ir
        helpers_event = _module("homeassistant.helpers.event")
        self.issues: list = []
        self.checks: list = []
        patches = (
            mock.patch.object(ir, "async_delete_issue", lambda *a, **k: None, create=True),
            mock.patch.object(
                ir,
                "async_create_issue",
                lambda hass, domain, issue_id, **kw: self.issues.append(
                    (issue_id, kw.get("translation_placeholders"))
                ),
                create=True,
            ),
            mock.patch.object(
                helpers_event,
                "async_track_time_interval",
                lambda hass, action, interval: self.checks.append(action) or (lambda: None),
                create=True,
            ),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        from custom_components import addhon

        self.start = addhon._start_inventory_watch

    def _start(self, baseline, reads=()):
        reads = list(reads)

        class Hass:
            async def async_add_executor_job(self, job):
                return job()

        client = types.SimpleNamespace(
            inventory_signature=baseline, read_inventory_signature=lambda: reads.pop(0)
        )
        entry = types.SimpleNamespace(entry_id="E1", async_on_unload=lambda unsub: None)
        self.start(Hass(), entry, client)

    def test_an_account_with_no_appliances_is_watched(self) -> None:
        added = inventory.inventory_signature([_entry("A")])
        self._start({}, reads=[added, added])
        self.assertEqual(1, len(self.checks))
        for _ in range(2):
            asyncio.run(self.checks[0](None))
        self.assertEqual(
            [("inventory_changed_E1", {"added": "1", "removed": "0", "updated": "0"})],
            self.issues,
        )

    def test_no_baseline_read_is_not_watched(self) -> None:
        self._start(None)
        self.assertEqual([], self.checks)


if __name__ == "__main__":
    unittest.main()
