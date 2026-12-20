# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Golden test of the native attribute (Phase 4). Freezes construction/update/lock
of HonAttribute on the REAL fridge shadow data + synthetic cases.

History: it used to be differential vs pyhOn; with `_vendor/` deleted it is golden
(native output proven == pyhOn at checkpoint 5a). Intentional divergence pinned:
lock with `datetime.now(timezone.utc)` (aware) instead of the deprecated `utcnow()`.
"""
from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _golden import REPO, frozen, install_stubs, normalize  # noqa: E402

install_stubs()
_DUMP = REPO / "tests" / "fixtures" / "ref_10136" / "attributes.json"

from custom_components.addhon.client.engine.attributes import HonAttribute as NaAttr  # noqa: E402


def _real_shadow_params() -> dict:
    data = json.loads(_DUMP.read_text(encoding="utf-8"))
    return data.get("shadow", {}).get("parameters", {})


def _snap(a) -> dict:
    return {"value": a.value, "str": str(a), "last_update": a.last_update, "lock": a.lock,
            "value_type": type(a.value).__name__}


def _native_snapshot() -> dict:
    params = _real_shadow_params()
    out: dict = {"construct": {}, "str_update": {}, "dict_update": {}}
    new = {"parNewVal": "7", "lastUpdate": "2024-05-01T12:00:00"}
    for name, data in params.items():
        out["construct"][name] = _snap(NaAttr(dict(data)))
        a = NaAttr(dict(data))
        a.update("42")
        out["str_update"][name] = _snap(a)
        b = NaAttr(dict(data))
        b.update(dict(new))
        out["dict_update"][name] = _snap(b)
    # synthetic cases
    out["synthetic_values"] = {
        v: _snap(NaAttr({"parNewVal": v}))
        for v in ["5.5", "5,5", "-3,25", "12.0", "abc", "00", "-16", " 5 ", ""]
    }
    out["missing_parnewval"] = [_snap(NaAttr({"lastUpdate": "2024-01-01T00:00:00"})), _snap(NaAttr({}))]
    out["nonstring"] = {str(v): NaAttr({"parNewVal": v}).value for v in (7, 5.5, True)}
    return out


class AttributeGoldenTest(unittest.TestCase):
    def test_dump_has_params(self) -> None:
        self.assertTrue(_real_shadow_params())

    def test_native_matches_golden(self) -> None:
        snap = _native_snapshot()
        self.assertEqual(normalize(snap), frozen("engine_attributes", snap))


class NativeAttributeBehaviorTest(unittest.TestCase):
    def test_invalid_last_update_after_valid_resets(self) -> None:
        a = NaAttr({"parNewVal": "1", "lastUpdate": "2024-01-01T00:00:00"})
        self.assertIsNotNone(a.last_update)
        a.update({"parNewVal": "2", "lastUpdate": "garbage"})
        self.assertIsNone(a.last_update)

    def test_nonstring_last_update_no_crash(self) -> None:
        # non-string lastUpdate from the cloud: fromisoformat raises TypeError, which
        # is now handled (last_update=None) instead of propagating during construction.
        a = NaAttr({"parNewVal": "5", "lastUpdate": 1717000000})
        self.assertIsNone(a.last_update)

    def test_missing_parnewval_on_update_resets(self) -> None:
        a = NaAttr({"parNewVal": "5", "lastUpdate": "2024-01-01T00:00:00"})
        a.update({"lastUpdate": "2024-02-02T00:00:00"})  # no parNewVal
        self.assertEqual(a._value, "")

    def test_a_null_reads_as_no_value(self) -> None:
        # It raised, and took the whole read or an accepted command with it (PR #162).
        a = NaAttr({"parNewVal": None})
        self.assertEqual(("", ""), (a.value, str(a)))
        self.assertIsNone(a._value)  # the cycle log still tells it from an empty one
        a.update({"parNewVal": "5"})
        self.assertEqual(5, a.value)

    def test_fresh_lock_blocks_nonshield_update(self) -> None:
        a = NaAttr({"parNewVal": "0"})
        self.assertTrue(a.update({"parNewVal": "5"}, shield=True))
        self.assertTrue(a.lock)
        self.assertFalse(a.update({"parNewVal": "999"}))  # rejected while locked
        self.assertEqual(a.value, 5)
        self.assertTrue(a.update({"parNewVal": "999"}, shield=True))  # shield passes through
        self.assertEqual(a.value, 999)

    def test_no_lock_by_default(self) -> None:
        self.assertFalse(NaAttr({"parNewVal": "0"}).lock)

    def test_stale_lock_expires(self) -> None:
        a = NaAttr({"parNewVal": "0"})
        a._lock_timestamp = datetime.now(timezone.utc) - timedelta(seconds=20)
        self.assertFalse(a.lock)
        self.assertTrue(a.update({"parNewVal": "3"}))

    def test_lock_timestamp_is_timezone_aware(self) -> None:
        a = NaAttr({"parNewVal": "0"})
        a.update({"parNewVal": "1"}, shield=True)
        self.assertIsNotNone(a._lock_timestamp.tzinfo)
        self.assertEqual(a._lock_timestamp.utcoffset(), timedelta(0))
        self.assertTrue(a.lock)


class ReceivedValueTest(unittest.TestCase):
    """When HA was handed the value it now holds, and by which road (issue #115).

    The cloud's `lastUpdate` comes only with the REST shadow: an MQTT delta changes the
    value and leaves the stamp behind (phroc, 2026-10-03: temp 55 -> 54 by MQTT at
    14:05:00Z, stamp still 11:45:54Z). The received mark answers what the stamp cannot.
    """

    def _aged(self, a: NaAttr) -> datetime:
        # Push the mark into the past so "unchanged" cannot pass by clock resolution.
        a._received_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        return a._received_at

    def test_a_rest_load_marks_the_value_received_by_rest(self) -> None:
        a = NaAttr({"parNewVal": "55", "lastUpdate": "2026-10-03T11:45:54+00:00"})
        self.assertEqual("rest", a.received_via)
        self.assertIsNotNone(a.received_at)
        self.assertEqual(timedelta(0), a.received_at.utcoffset())

    def test_a_poll_repeating_the_value_does_not_move_the_mark(self) -> None:
        a = NaAttr({"parNewVal": "55", "lastUpdate": "2026-10-03T11:45:54+00:00"})
        before = self._aged(a)
        a.update({"parNewVal": "55", "lastUpdate": "2026-10-03T11:45:54+00:00"})
        self.assertEqual(before, a.received_at)
        self.assertEqual("rest", a.received_via)

    def test_an_mqtt_delta_moves_the_mark_and_not_the_cloud_stamp(self) -> None:
        a = NaAttr({"parNewVal": "55", "lastUpdate": "2026-10-03T11:45:54+00:00"})
        before = self._aged(a)
        a.update({"parName": "temp", "parNewVal": "54"})
        self.assertEqual("mqtt", a.received_via)
        self.assertGreater(a.received_at, before)
        self.assertEqual(datetime(2026, 10, 3, 11, 45, 54, tzinfo=timezone.utc), a.last_update)

    def test_our_own_shielded_write_is_not_a_reception(self) -> None:
        a = NaAttr({"parNewVal": "0", "lastUpdate": "2026-09-18T15:26:19+00:00"})
        before = self._aged(a)
        a.update("1", shield=True)
        self.assertEqual(before, a.received_at)
        self.assertEqual("rest", a.received_via)

    def test_the_cloud_putting_back_the_value_before_our_write_is_a_reception(
        self,
    ) -> None:
        # PR #121 review (CodeRabbit): last received "0", our shielded write "1", the
        # cloud then restores "0". The value held changed, so the mark has to follow,
        # even though "0" equals the last value received before the write.
        a = NaAttr({"parNewVal": "0", "lastUpdate": "2026-10-03T11:45:54+00:00"})
        before = self._aged(a)
        a.update("1", shield=True)
        a._lock_timestamp = datetime(2000, 1, 1, tzinfo=timezone.utc)  # shield over
        self.assertTrue(a.update({"parName": "x", "parNewVal": "0"}))
        self.assertEqual(0, a.value)
        self.assertGreater(a.received_at, before)
        self.assertEqual("mqtt", a.received_via)

    def test_an_update_the_lock_rejects_is_not_a_reception(self) -> None:
        a = NaAttr({"parNewVal": "0", "lastUpdate": "2026-09-18T15:26:19+00:00"})
        a.update("1", shield=True)
        before = self._aged(a)
        self.assertFalse(a.update({"parNewVal": "7"}))
        self.assertEqual(before, a.received_at)


if __name__ == "__main__":
    unittest.main()
