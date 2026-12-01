# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The cycle log: what a washer did over its last cycles, for one dump (issue #138).

A dump is a photograph: the last value of each key, the last read a push asked for. The
beta3 protocol asks for three cycles and one dump, which must show over time what the
machine pushed -- the rows the 10 s shield of our own write refused too, since the echo
of a start's `stainType`/`antiCreaseStatus` arrives 3.5-5 s after it -- what each read of
the context returned, what was sent and how the cloud answered, and the reads at the
cycle's edges. The decisions of 2026-10-26: every raw push row kept and marked (R1), one
ring of about 2000 events, what it drops counted by kind (R2); always on for the types
whose cycles are followed, in memory, across a reload (D6).
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_running_cycle_name import _Harness, _activity  # noqa: E402  (stubs first)

from custom_components.addhon.client.engine import cycle_log  # noqa: E402
from custom_components.addhon.client.engine.attributes import HonAttribute  # noqa: E402
from custom_components.addhon.client.engine.cycle_log import (  # noqa: E402
    EVENT_LIMIT,
    TEXT_LIMIT,
    CycleLog,
    ShadowRow,
    context_summary,
)

_T0 = "2026-10-26T08:00:00Z"
_T1 = "2026-10-26T08:05:00Z"


class _Clock:
    """Home Assistant's clock, moved by the test."""

    def __init__(self) -> None:
        self.now = 1_793_000_000.0

    def __call__(self) -> float:
        return self.now

    def tick(self, seconds: float = 1.0) -> float:
        self.now += seconds
        return self.now


def _events(log, kind=None):
    return [e for e in log.snapshot()["events"] if kind is None or e["kind"] == kind]


def _rows(event):
    return event["rows"]


class _LogTest(unittest.TestCase):
    def setUp(self) -> None:
        cycle_log.forget_all()
        self.clock = _Clock()
        self.log = CycleLog(self.clock)


class ShadowRowsTest(_LogTest):
    """Which rows of a push, a read and a write of ours are kept, and how marked."""

    def test_every_push_row_is_kept_and_marked(self) -> None:
        self.log.shadow("mqtt", [
            ShadowRow("machMode", "1", "2", True),
            # The start's echo, inside the 10 s shield of our own write.
            ShadowRow("stainType", "19", "19", False),
            ShadowRow("temp", "40", "40", True),
            # The cloud's old value is not the one held: a push was missed.
            ShadowRow("prPhase", "0", "1", True, cloud_old="3"),
        ], cloud_at="2026-10-26T08:00:03.5Z", event_id=42)
        [event] = _events(self.log, "shadow")
        self.assertEqual("mqtt", event["road"])
        self.assertEqual("2026-10-26T08:00:03.5Z", event["cloud_at"])
        self.assertEqual("42", event["event_id"])
        self.assertEqual(
            [
                {"key": "machMode", "before": "1", "after": "2"},
                {"key": "stainType", "before": "19", "after": "19", "refused": True},
                {"key": "temp", "before": "40", "after": "40", "same": True},
                {"key": "prPhase", "before": "0", "after": "1", "cloud_from": "3"},
            ],
            _rows(event),
        )

    def test_a_held_number_is_logged_as_its_text_and_a_null_as_none(self) -> None:
        # `HonAttribute.__str__` raises on a value that is not a string.
        self.assertEqual("2", cycle_log.value_text(HonAttribute({"parNewVal": 2})))
        self.assertEqual("40", cycle_log.value_text(HonAttribute({"parNewVal": "40"})))
        self.assertIsNone(cycle_log.value_text(HonAttribute({"parNewVal": None})))
        self.assertEqual("x", cycle_log.value_text("x"))
        self.assertIsNone(cycle_log.value_text(None))

    def test_rest_rows_only_when_value_or_stamp_moved(self) -> None:
        self.log.shadow("rest", [
            ShadowRow("temp", "40", "40", True),
            ShadowRow("machMode", "1", "2", True, stamp=_T1),
            ShadowRow("prCode", "115", "115", True, stamp=_T1),  # only lastUpdate moved
            ShadowRow("stainType", "19", "0", False),
        ])
        [event] = _events(self.log, "shadow")
        self.assertEqual(
            [
                {"key": "machMode", "before": "1", "after": "2", "stamp": _T1},
                {"key": "prCode", "before": "115", "after": "115", "same": True, "stamp": _T1},
                {"key": "stainType", "before": "19", "after": "0", "refused": True},
            ],
            _rows(event),
        )
        self.log.shadow("rest", [ShadowRow("temp", "40", "40", True)])
        self.assertEqual(1, len(_events(self.log, "shadow")))

    def test_local_rows_only_when_changed(self) -> None:
        self.log.shadow("local", [
            ShadowRow("stainType", "0", "19", True),
            ShadowRow("temp", "40", "40", True),
        ])
        [event] = _events(self.log, "shadow")
        self.assertEqual("local", event["road"])
        self.assertEqual([{"key": "stainType", "before": "0", "after": "19"}], _rows(event))
        self.log.shadow("local", [ShadowRow("temp", "40", "40", True)])
        self.assertEqual(1, len(_events(self.log, "shadow")))

    def test_a_key_created_from_a_push_is_marked_new(self) -> None:
        self.log.shadow("mqtt", [ShadowRow("loosenStatus", None, "1", True, new=True)])
        row = self.log.snapshot()["events"][0]["rows"][0]
        self.assertEqual({"key": "loosenStatus", "before": None, "after": "1", "new": True}, row)

    def test_an_unseeded_key_is_listed(self) -> None:
        self.log.shadow("mqtt", [], unseeded=["newKey"])
        self.log.shadow("mqtt", [ShadowRow("temp", "40", "30", True)], unseeded=["other"])
        first, second = _events(self.log, "shadow")
        self.assertEqual(["newKey"], first["unseeded"])
        self.assertEqual([], first["rows"])
        self.assertEqual(["other"], second["unseeded"])
        self.assertEqual([{"key": "temp", "before": "40", "after": "30"}], _rows(second))

    def test_values_are_cut_and_mac_masked(self) -> None:
        # Masked first and only then cut: a MAC straddling the cut leaves no fragment.
        straddling = "x" * 55 + "AA:BB:CC:DD:EE:FF"
        self.log.shadow("mqtt", [
            ShadowRow("serialish", straddling, "y" * 200, True),
            ShadowRow("k" * 100, "1", "2", True),
        ])
        [event] = _events(self.log, "shadow")
        first, second = event["rows"]
        self.assertEqual("x" * 55 + "***", first["before"])
        self.assertEqual("y" * TEXT_LIMIT, first["after"])
        self.assertEqual("k" * TEXT_LIMIT, second["key"])
        self.assertNotIn("EE:FF", json.dumps(self.log.snapshot()))

    def test_rows_beyond_the_limit_are_cut_and_counted(self) -> None:
        rows = [ShadowRow(f"k{i}", "0", "1", True) for i in range(cycle_log.ROW_LIMIT + 5)]
        self.log.shadow("mqtt", rows)
        [event] = _events(self.log, "shadow")
        self.assertEqual(cycle_log.ROW_LIMIT, len(event["rows"]))
        self.assertEqual(5, event["truncated"])


class CounterRunTest(_LogTest):
    """Pushes that only step the countdown and consumption counters are one event."""

    def _push(self, *rows):
        self.clock.tick(60)
        self.log.shadow("mqtt", list(rows))

    def test_counter_steps_merge_into_one_run(self) -> None:
        for value in range(60, 55, -1):
            self._push(ShadowRow("remainingTimeMM", str(value), str(value - 1), True))
        [event] = _events(self.log, "shadow")
        self.assertEqual(5, event["steps"])
        self.assertEqual(self.clock.now, event["until"])
        self.assertEqual(self.clock.now - 240, event["at"])
        self.assertEqual([{"key": "remainingTimeMM", "before": "60", "after": "55"}], _rows(event))

    def test_consumption_and_cycle_time_step_together(self) -> None:
        self._push(ShadowRow("currentWaterUsed", "10", "12.5", True),
                   ShadowRow("currentCycleTime", "3", "4", True))
        self._push(ShadowRow("currentCycleTime", "4", "5", True),
                   ShadowRow("currentWaterUsed", "12.5", "13", True))
        [event] = _events(self.log, "shadow")
        self.assertEqual(2, event["steps"])
        self.assertEqual(
            [{"key": "currentWaterUsed", "before": "10", "after": "13"},
             {"key": "currentCycleTime", "before": "3", "after": "5"}],
            _rows(event),
        )

    def test_a_marked_row_breaks_the_run(self) -> None:
        self._push(ShadowRow("remainingTimeMM", "60", "59", True))
        self._push(ShadowRow("remainingTimeMM", "59", "58", True))
        # The same step with a refused row: an event of its own, and the run ends.
        self._push(ShadowRow("remainingTimeMM", "58", "57", True),
                   ShadowRow("stainType", "19", "19", False))
        self._push(ShadowRow("remainingTimeMM", "57", "56", True))
        # A jump is not a step; the step after it starts a new run.
        self._push(ShadowRow("remainingTimeMM", "56", "36", True))
        self._push(ShadowRow("remainingTimeMM", "36", "35", True))
        self._push(ShadowRow("remainingTimeMM", "35", "34", True))
        events = _events(self.log, "shadow")
        self.assertEqual([2, None, None, None, 2], [e.get("steps") for e in events])
        self.assertEqual("34", events[-1]["rows"][0]["after"])

    def test_any_other_event_between_breaks_the_run(self) -> None:
        self._push(ShadowRow("remainingTimeMM", "60", "59", True))
        self.log.command(name="pauseProgram", programme=None, sent=_T0, outcome="accepted")
        self._push(ShadowRow("remainingTimeMM", "59", "58", True))
        self.assertEqual(2, len(_events(self.log, "shadow")))


class RingTest(_LogTest):
    def test_the_ring_keeps_2000_and_counts_what_it_drops(self) -> None:
        for i in range(2100):
            self.clock.tick()
            if i % 2:
                self.log.command(name="settings", programme=None, sent=_T0, outcome="accepted")
            else:
                self.log.shadow("local", [ShadowRow("temp", str(i), str(i + 1), True)])
        snapshot = self.log.snapshot()
        self.assertEqual(EVENT_LIMIT, len(snapshot["events"]))
        self.assertEqual({"shadow": 50, "command": 50}, snapshot["dropped"])
        self.assertEqual(101, snapshot["events"][0]["seq"])
        self.assertEqual(2100, snapshot["events"][-1]["seq"])
        self.assertEqual(
            {"events": EVENT_LIMIT, "rows": cycle_log.ROW_LIMIT, "text": TEXT_LIMIT},
            snapshot["limits"],
        )
        json.dumps(snapshot)

    def test_concurrent_writers(self) -> None:
        errors: list[BaseException] = []
        log = CycleLog()

        def write(worker: int) -> None:
            try:
                for i in range(1000):
                    log.shadow("mqtt", [ShadowRow(f"w{worker}", str(i), str(i + 1), True)])
                    if i % 100 == 0:
                        json.dumps(log.snapshot())
            except BaseException as error:  # noqa: BLE001 - reported below
                errors.append(error)

        threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual([], errors)
        snapshot = log.snapshot()
        seqs = [event["seq"] for event in snapshot["events"]]
        self.assertEqual(len(seqs), len(set(seqs)))
        self.assertEqual(4000, snapshot["events"][-1]["seq"])
        self.assertEqual(4000 - EVENT_LIMIT, sum(snapshot["dropped"].values()))


class ContextTest(_LogTest):
    """Reads of the context: an event when something moved or the answer was dropped."""

    _IDLE = {"lastConnEvent": {"category": "CONNECTED"}, "commandHistory": None}

    def _read(self, order, activity, reason="poll", applied=True):
        self.clock.tick(60)
        self.log.context(
            reason=reason, order=order, asked=self.clock.now - 1, applied=applied,
            summary=context_summary(self._IDLE, activity) if applied else None,
        )

    def test_unchanged_context_reads_are_only_counted(self) -> None:
        self._read(1, {}, reason="load")
        self._read(2, {})
        self._read(3, {}, reason="cycle_read")
        [event] = _events(self.log, "context")
        self.assertEqual("load", event["reason"])
        self.assertEqual(2, event["unchanged"])
        self.assertEqual(self.clock.now, event["last_at"])
        self.assertEqual(
            {"activity": {}, "commandHistory": None, "connection": "CONNECTED"},
            event["summary"],
        )

    def test_a_changed_activity_is_an_event(self) -> None:
        self._read(1, {})
        opened = {"activityStarted": _T0, "attributes": {"programName": "HQD_COTTONS",
                                                         "stainType": "19"}}
        self._read(2, opened, reason="cycle_read")
        self._read(3, opened)
        first, second = _events(self.log, "context")
        self.assertEqual(("poll", 1, 0), (first["reason"], first["order"], first["unchanged"]))
        self.assertEqual(("cycle_read", 2, 1), (second["reason"], second["order"],
                                                second["unchanged"]))
        self.assertEqual(
            {"activityStarted": _T0, "activityExecutionStarted": None, "activityEnded": None,
             "completed": None,
             "attributes": {"programName": "HQD_COTTONS", "stainType": "19"}},
            second["summary"]["activity"],
        )

    def test_the_instant_the_machine_started_is_kept(self) -> None:
        # The app titles and times a cycle from `activityExecutionStarted ||
        # activityStarted` (apk2 decomp.txt @4175867, @4187993-4188011); the cloud
        # writes it with a space.
        opened = {"activityStarted": _T0, "attributes": {"programName": "HQD_COTTONS"}}
        self._read(1, opened)
        self._read(2, opened | {"activityExecutionStarted": "2026-10-26 08:00:04"})
        first, second = _events(self.log, "context")
        self.assertIsNone(first["summary"]["activity"]["activityExecutionStarted"])
        self.assertEqual("2026-10-26 08:00:04",
                         second["summary"]["activity"]["activityExecutionStarted"])

    def test_a_stale_answer_is_an_event(self) -> None:
        self._read(2, {})
        self._read(1, None, applied=False)
        self._read(3, {})
        first, stale = _events(self.log, "context")
        self.assertFalse(stale["applied"])
        self.assertEqual(1, stale["order"])
        self.assertNotIn("summary", stale)
        self.assertEqual(1, first["unchanged"])

    def test_a_context_without_an_activity_says_so(self) -> None:
        self.assertIsNone(context_summary(self._IDLE, None)["activity"])

    def test_identity_keys_never_enter_the_log(self) -> None:
        activity = {
            "activityStarted": _T0, "macAddress": "AA:BB:CC:00:11:22",
            "attributes": {
                "programName": "IOT_WASH_DARK", "principalUserId": "acct-0000-test",
                "secondaryUserId": "acct-0001-test", "prStrDisp": "Fav%20title",
                "prStr": "Fav title", "mobileId": "phone-0000", "mobileOs": "osname",
                "osVersion": "osver-99", "appVersion": "appver-99", "deviceModel": "devmodel-99",
                "macAddress": "AA:BB:CC:00:11:22",
            },
        }
        slot = {
            "timestampAccepted": _T0,
            "command": {
                "commandName": "startProgram", "programName": "PROGRAMS.WM_WD.IOT_WASH_DARK",
                "macAddress": "AA:BB:CC:00:11:22", "transactionId": "txn-mac-0000",
                "device": {"mobileId": "phone-0000"},
                "attributes": {"prStr": "Fav title"},
            },
        }
        self.log.context(reason="poll", order=1, asked=self.clock.now, applied=True,
                         summary=context_summary({"commandHistory": slot}, activity))
        blob = json.dumps(self.log.snapshot())
        for key in cycle_log.IDENTITY_KEYS:
            with self.subTest(key=key):
                self.assertNotIn(f'"{key}"', blob)
        for value in ("AA:BB:CC", "acct-", "Fav", "phone-0000", "osname", "osver-99",
                      "appver-99", "devmodel-99", "txn-mac"):
            with self.subTest(value=value):
                self.assertNotIn(value, blob)
        self.assertIn("IOT_WASH_DARK", blob)
        self.assertIn('"commandName": "startProgram"', blob)


class CommandTest(_LogTest):
    def test_command_outcomes(self) -> None:
        self.log.command(name="startProgram", programme="PROGRAMS.WM_WD.HQD_COTTONS",
                         sent="2026-10-26T08:00:00.000Z", outcome="accepted")
        self.log.command(name="settings", programme=None, sent=_T0, outcome="rejected",
                         code="7", error="Runtime.ImportModuleError")
        self.log.command(name="startProgram", programme=None, sent=_T0, outcome="raised",
                         error="RuntimeError")
        accepted, rejected, raised = _events(self.log, "command")
        self.assertEqual(
            {"name": "startProgram", "programme": "PROGRAMS.WM_WD.HQD_COTTONS",
             "sent": "2026-10-26T08:00:00.000Z", "outcome": "accepted"},
            {k: accepted[k] for k in ("name", "programme", "sent", "outcome")},
        )
        self.assertNotIn("result_code", accepted)
        self.assertEqual(("rejected", "7", "Runtime.ImportModuleError"),
                         (rejected["outcome"], rejected["result_code"], rejected["error"]))
        self.assertEqual(("raised", "RuntimeError"), (raised["outcome"], raised["error"]))

    def test_a_start_keeps_its_estimated_duration(self) -> None:
        self.log.command(name="startProgram", programme=None, sent=_T0, outcome="accepted",
                         estimated_min=86)
        self.log.command(name="startProgram", programme=None, sent=_T1, outcome="accepted",
                         estimated_min=None)
        self.log.command(name="startProgram", programme=None, sent=None, outcome="raised",
                         estimated_min="86")
        self.log.command(name="settings", programme=None, sent=None, outcome="accepted")
        events = _events(self.log, "command")
        self.assertEqual([86, None, None], [e["estimated_min"] for e in events[:3]])
        self.assertNotIn("estimated_min", events[3])

    def test_a_cycle_read_is_shown_as_the_transport_filled_it_in(self) -> None:
        record = {"edge": "start", "asked_at": "2026-10-26T08:00:04+00:00", "reads": []}
        self.log.cycle_read(record)
        record["reads"].append({"at": "2026-10-26T08:00:07+00:00", "settled": True})
        record["outcome"] = "settled"
        [event] = _events(self.log, "cycle_read")
        self.assertEqual(
            {"edge": "start", "asked_at": "2026-10-26T08:00:04+00:00",
             "reads": [{"at": "2026-10-26T08:00:07+00:00", "settled": True}],
             "outcome": "settled"},
            {k: event[k] for k in ("edge", "asked_at", "reads", "outcome")},
        )


class CommandOutcomeTest(_LogTest):
    """What became of a command, as the app reads it (issue #138): the context's
    `commandHistory` slot names it by the `timestamp` it was sent with; executed once
    `timestampExecuted` is set, not received when only `timestampAccepted` is, more than
    60 s after the send (the app's `_command_not_received_timeout`). The slot's times
    move with every command and its body only with a start or a stop, so its times speak
    for the body only when the acceptance lies within 60 s of the send."""

    _SENT = "2026-10-26T07:33:20.148Z"  # the clock reads 07:33:20
    _ACCEPTED = "2026-10-26T07:33:21.6Z"

    def _slot(self, sent=_SENT, accepted=_ACCEPTED, executed=None, **command):
        slot = {"command": {"commandName": "startProgram", "timestamp": sent,
                            "transactionId": f"AA:BB:CC:00:11:22_{sent}", **command}}
        if accepted is not None:
            slot["timestampAccepted"] = accepted
        if executed is not None:
            slot["timestampExecuted"] = executed
        return slot

    def _send(self, sent=_SENT, outcome="accepted", name="startProgram"):
        self.log.command(name=name, programme="PROGRAMS.WM_WD.HQD_COTTONS",
                         sent=sent, outcome=outcome)

    def _followups(self):
        return [e for e in _events(self.log, "command")
                if e["outcome"] in ("executed", "not_executed")]

    def test_an_executed_command_is_followed_up_once(self) -> None:
        self._send()
        self.log.command_outcome(self._slot(executed="2026-10-26T07:33:24.2Z"))
        self.log.command_outcome(self._slot(executed="2026-10-26T07:33:24.2Z"))
        [followup] = self._followups()
        self.assertEqual(
            {"kind": "command", "name": "startProgram", "sent": self._SENT,
             "outcome": "executed", "executed_at": "2026-10-26T07:33:24.2Z", "delay_s": 3},
            {k: followup[k] for k in ("kind", "name", "sent", "outcome", "executed_at",
                                      "delay_s")},
        )
        self.assertIs(int, type(followup["delay_s"]))
        self.assertNotIn("programme", followup)

    def test_not_executed_60_s_after_the_send_and_never_followed_again(self) -> None:
        # Measured on Home Assistant's clock from the send's own event: the cloud took
        # 50 s to accept, and 61 s after the send only 11 s have passed since then.
        self._send()
        accepted = "2026-10-26T07:34:10.148Z"
        self.clock.tick(59)
        self.log.command_outcome(self._slot(accepted=accepted))
        self.assertEqual([], self._followups())
        self.clock.tick(2)
        self.log.command_outcome(self._slot(accepted=accepted))
        self.clock.tick(30)
        self.log.command_outcome(self._slot(accepted=accepted,
                                            executed="2026-10-26T07:34:30Z"))
        [followup] = self._followups()
        self.assertEqual(("not_executed", self._SENT), (followup["outcome"], followup["sent"]))
        self.assertNotIn("executed_at", followup)
        self.assertNotIn("delay_s", followup)

    def test_an_empty_executed_counts_as_absent(self) -> None:
        self._send()
        self.log.command_outcome(self._slot(executed=""))
        self.assertEqual([], self._followups())
        self.clock.tick(61)
        self.log.command_outcome(self._slot(executed=""))
        [followup] = self._followups()
        self.assertEqual("not_executed", followup["outcome"])

    def test_a_raised_command_is_followed_up_too(self) -> None:
        self._send(outcome="raised")
        self.log.command_outcome(self._slot(executed="2026-10-26T07:33:24.2Z"))
        [followup] = self._followups()
        self.assertEqual("executed", followup["outcome"])

    def test_times_of_another_command_leave_the_command_waiting(self) -> None:
        cases = {
            # An air conditioner's slot (2026-08-15): the body of a start sent a month
            # before, the times of that day's command.
            "ac": ("2026-07-16T07:01:17.206Z", "2026-08-15T07:00:00.7Z",
                   "2026-08-15T07:00:01.5Z"),
            # A dishwasher's (2026-09-23): a start's body sent at 07:21:58, accepted at
            # 09:08:48.9, executed at 07:22:00.
            "dw": ("2026-09-23T07:21:58.148Z", "2026-09-23T09:08:48.9Z",
                   "2026-09-23T07:22:00.0Z"),
            # Within the window, but executed before accepted: not one command's times.
            "reversed": (self._SENT, "2026-10-26T07:33:30Z", "2026-10-26T07:33:25Z"),
            "late": (self._SENT, "2026-10-26T07:34:21.2Z", "2026-10-26T07:34:22Z"),
        }
        for case, (sent, accepted, executed) in cases.items():
            with self.subTest(case=case):
                self.setUp()
                self._send(sent=sent)
                self.log.command_outcome(self._slot(sent, accepted, executed))
                self.clock.tick(3600)
                self.log.command_outcome(self._slot(sent, accepted, executed))
                self.assertEqual([], self._followups())
                self.assertIn(sent, self.log._awaiting)

    def test_a_setting_after_a_start_does_not_answer_for_the_start(self) -> None:
        # The slot keeps the start's body and takes the setting's times.
        self._send()
        self.clock.tick(120)
        self._send(sent="2026-10-26T07:35:20.148Z", name="settings")
        self.log.command_outcome(self._slot(accepted="2026-10-26T07:35:20.6Z",
                                            executed="2026-10-26T07:35:21.6Z"))
        self.assertEqual([], self._followups())
        # Its own times still answer for it.
        self.log.command_outcome(self._slot(executed="2026-10-26T07:33:24.2Z"))
        [followup] = self._followups()
        self.assertEqual(("executed", self._SENT), (followup["outcome"], followup["sent"]))

    def test_an_acceptance_up_to_60_s_either_side_of_the_send_counts(self) -> None:
        for accepted, executed in (("2026-10-26T07:32:21Z", "2026-10-26T07:32:22Z"),
                                   ("2026-10-26T07:34:20Z", "2026-10-26T07:34:21Z")):
            with self.subTest(accepted=accepted):
                self.setUp()
                self._send()
                self.log.command_outcome(self._slot(accepted=accepted, executed=executed))
                [followup] = self._followups()
                self.assertEqual(1, followup["delay_s"])

    def test_an_unreadable_instant_gives_no_follow_up(self) -> None:
        for sent, accepted, executed in (
            (self._SENT, "not an instant", "2026-10-26T07:33:24.2Z"),
            (self._SENT, self._ACCEPTED, "not an instant"),
            ("not an instant", self._ACCEPTED, "2026-10-26T07:33:24.2Z"),
        ):
            with self.subTest(sent=sent, accepted=accepted, executed=executed):
                self.setUp()
                self._send(sent=sent)
                self.clock.tick(3600)
                self.log.command_outcome(self._slot(sent, accepted, executed))
                self.assertEqual([], self._followups())

    def test_nothing_without_a_command_of_ours_or_a_verdict(self) -> None:
        self._send()
        for slot in (
            None, "garbage", {}, {"command": None}, {"command": {"timestamp": None}},
            self._slot(sent="2026-10-26T07:30:00.000Z", executed="2026-10-26T07:30:02Z"),
            self._slot(accepted=None),  # neither accepted nor executed: no verdict
            # The transaction id carries the timestamp too, but only `timestamp` counts.
            {"command": {"transactionId": f"AA:BB:CC:00:11:22_{self._SENT}"},
             "timestampAccepted": self._ACCEPTED,
             "timestampExecuted": "2026-10-26T07:33:24.2Z"},
        ):
            with self.subTest(slot=slot):
                self.log.command_outcome(slot)
                self.assertEqual([], self._followups())
        self.clock.tick(3600)
        self.log.command_outcome(self._slot(accepted=None))
        self.assertEqual([], self._followups())
        self.assertNotIn("AA:BB:CC", json.dumps(self.log.snapshot()))

    def test_a_command_the_ring_dropped_is_forgotten(self) -> None:
        self._send()
        for _ in range(EVENT_LIMIT):
            self.log.entity(key="state", old="a", new="b")
        self.assertEqual({}, self.log._awaiting)
        self.log.command_outcome(self._slot(executed="2026-10-26T07:33:24.2Z"))
        self.assertEqual([], self._followups())



class CommandOutcomeByPushTest(_LogTest):
    """A pause, resume or stop the cloud drops from its slot (seen on an HQD washer: the
    context's `commandHistory` goes null right after them) is judged by the push that
    follows: the effect it shows within 60 s of the send makes it executed."""

    _SENT = "2026-10-26T07:33:20.148Z"  # the clock reads 07:33:20

    def _send(self, name, outcome="accepted", sent=_SENT):
        self.log.command(name=name, programme=None, sent=sent, outcome=outcome)

    def _push(self, *rows, cloud_at="2026-10-26T07:33:22.2Z", road="mqtt"):
        self.log.shadow(road, list(rows), cloud_at=cloud_at, event_id="31")

    def _followups(self):
        return [e for e in _events(self.log, "command")
                if e["outcome"] in ("executed", "not_executed")]

    def test_a_pause_is_executed_by_the_push_of_pause_1(self) -> None:
        self._send("pauseProgram")
        self.clock.tick(2)
        # As seen: our own write held pause 1, the shield refused the push's 1, the
        # cloud's old value was 0; the slot went null.
        self._push(ShadowRow("pause", "1", "1", False, cloud_old="0"))
        self.log.command_outcome(None)
        [followup] = self._followups()
        self.assertEqual(
            {"kind": "command", "name": "pauseProgram", "sent": self._SENT,
             "outcome": "executed", "executed_at": "2026-10-26T07:33:22.2Z",
             "delay_s": 2, "by": "push"},
            {k: followup[k] for k in ("kind", "name", "sent", "outcome", "executed_at",
                                      "delay_s", "by")},
        )
        self.assertIs(int, type(followup["delay_s"]))

    def test_a_stop_is_executed_by_the_end_of_the_cycle(self) -> None:
        for rows in (
            [ShadowRow("prPhase", "20", "0", True, cloud_old="20"),
             ShadowRow("machMode", "7", "1", True, cloud_old="7")],
            [ShadowRow("machMode", "7", "1", True, cloud_old="7")],
            [ShadowRow("machMode", "2", "0", True)],
            [ShadowRow("prPhase", "20", "0", True, cloud_old="20")],
        ):
            with self.subTest(rows=rows):
                self.setUp()
                self._send("stopProgram")
                self.clock.tick(3)
                self._push(*rows)
                [followup] = self._followups()
                self.assertEqual(("executed", "push", "stopProgram"),
                                 (followup["outcome"], followup["by"], followup["name"]))

    def test_a_resume_is_executed_by_the_push_of_pause_0(self) -> None:
        self._send("resumeProgram")
        self.clock.tick(2)
        self._push(ShadowRow("pause", "0", "0", False, cloud_old="1"))
        [followup] = self._followups()
        self.assertEqual(("executed", "push", "resumeProgram"),
                         (followup["outcome"], followup["by"], followup["name"]))

    def test_a_push_without_the_effect_leaves_the_command_waiting(self) -> None:
        self._send("pauseProgram")
        self.clock.tick(2)
        self._push(ShadowRow("remainingTimeMM", "10", "9", True, cloud_old="10"),
                   ShadowRow("prPhase", "20", "0", True, cloud_old="20"))
        # The value it already held is no effect either.
        self._push(ShadowRow("pause", "1", "1", True, cloud_old="1"))
        self.assertEqual([], self._followups())
        self.assertIn(self._SENT, self.log._awaiting)
        # The slot still judges it, as before.
        self.clock.tick(59)
        self.log.command_outcome({"command": {"timestamp": self._SENT},
                                  "timestampAccepted": "2026-10-26T07:33:21.6Z"})
        [followup] = self._followups()
        self.assertEqual("not_executed", followup["outcome"])
        self.assertNotIn("by", followup)

    def test_a_push_later_than_60_s_after_the_send_does_not_count(self) -> None:
        self._send("pauseProgram")
        self.clock.tick(61)
        self._push(ShadowRow("pause", "0", "1", True, cloud_old="0"),
                   cloud_at="2026-10-26T07:34:21.2Z")
        self.assertEqual([], self._followups())

    def test_only_a_push_counts_and_only_an_accepted_command(self) -> None:
        self._send("pauseProgram")
        self.clock.tick(1)
        self.log.shadow("rest", [ShadowRow("pause", "0", "1", True)])
        self.log.shadow("local", [ShadowRow("pause", "0", "1", True)])
        self.assertEqual([], self._followups())
        self.setUp()
        self._send("pauseProgram", outcome="rejected")
        self.clock.tick(2)
        self._push(ShadowRow("pause", "0", "1", True, cloud_old="0"))
        self.assertEqual([], self._followups())

    def test_a_push_stamped_before_the_send_is_not_its_evidence(self) -> None:
        # Stamped 07:33:10, ten seconds before the send: a state the pause did not cause.
        self._send("pauseProgram")
        self.clock.tick(2)
        self._push(ShadowRow("pause", "0", "1", True, cloud_old="0"),
                   cloud_at="2026-10-26T07:33:10Z")
        self.assertEqual([], self._followups())
        self.assertIn(self._SENT, self.log._awaiting)
        # Within PUSH_SKEW_S of the send the two clocks may simply disagree.
        self._push(ShadowRow("pause", "0", "1", True, cloud_old="0"),
                   cloud_at="2026-10-26T07:33:17Z")
        [followup] = self._followups()
        self.assertEqual(-3, followup["delay_s"])

    def test_one_push_follows_up_one_command_the_oldest(self) -> None:
        first, second = self._SENT, "2026-10-26T07:33:21.000Z"
        self._send("pauseProgram", sent=first)
        self.clock.tick(1)
        self._send("pauseProgram", sent=second)
        self.clock.tick(1)
        self._push(ShadowRow("pause", "0", "1", True, cloud_old="0"))
        [followup] = self._followups()
        self.assertEqual(first, followup["sent"])
        self.assertIn(second, self.log._awaiting)

    def test_a_push_that_beats_the_post_answer_is_replayed(self) -> None:
        # The effect lands while the POST is still waiting: nothing to follow up yet.
        self.clock.tick(1)
        self._push(ShadowRow("pause", "0", "1", True, cloud_old="0"),
                   cloud_at="2026-10-26T07:33:21.2Z")
        self.assertEqual([], self._followups())
        self.clock.tick(1)
        self._send("pauseProgram")
        [followup] = self._followups()
        self.assertEqual(("executed", "push", 1),
                         (followup["outcome"], followup["by"], followup["delay_s"]))
        self.assertEqual(0, len(self.log._unmatched_pushes))

    def test_a_replayed_push_must_follow_the_send(self) -> None:
        self._push(ShadowRow("pause", "0", "1", True, cloud_old="0"),
                   cloud_at="2026-10-26T07:33:20Z")
        self.clock.tick(30)
        self._send("pauseProgram", sent="2026-10-26T07:33:50.000Z")
        self.assertEqual([], self._followups())

    def test_a_start_is_still_judged_by_its_slot_only(self) -> None:
        self._send("startProgram")
        self.clock.tick(2)
        self._push(ShadowRow("machMode", "1", "2", True, cloud_old="1"),
                   ShadowRow("pause", "1", "0", True, cloud_old="1"),
                   ShadowRow("prPhase", "2", "0", True, cloud_old="2"))
        self.assertEqual([], self._followups())
        self.log.command_outcome({"command": {"timestamp": self._SENT},
                                  "timestampAccepted": "2026-10-26T07:33:21.6Z",
                                  "timestampExecuted": "2026-10-26T07:33:23.6Z"})
        [followup] = self._followups()
        self.assertEqual(("executed", 2), (followup["outcome"], followup["delay_s"]))
        self.assertNotIn("by", followup)

    def test_an_outcome_decided_by_the_push_is_not_rewritten_by_the_slot(self) -> None:
        self._send("stopProgram")
        self.clock.tick(3)
        self._push(ShadowRow("machMode", "7", "1", True, cloud_old="7"))
        self.log.command_outcome({"command": {"timestamp": self._SENT},
                                  "timestampAccepted": "2026-10-26T07:33:21.6Z",
                                  "timestampExecuted": "2026-10-26T07:33:25Z"})
        self.clock.tick(120)
        self._push(ShadowRow("machMode", "2", "1", True, cloud_old="2"))
        [followup] = self._followups()
        self.assertEqual(("push", 2), (followup["by"], followup["delay_s"]))

    def test_a_slot_that_answered_first_is_not_rewritten_by_the_push(self) -> None:
        self._send("pauseProgram")
        self.log.command_outcome({"command": {"timestamp": self._SENT},
                                  "timestampAccepted": "2026-10-26T07:33:21.6Z",
                                  "timestampExecuted": "2026-10-26T07:33:22.6Z"})
        self.clock.tick(2)
        self._push(ShadowRow("pause", "0", "1", True, cloud_old="0"))
        [followup] = self._followups()
        self.assertNotIn("by", followup)

    def test_a_push_without_its_cloud_instant_is_dated_on_arrival(self) -> None:
        self._send("pauseProgram")
        self.clock.tick(3)
        self._push(ShadowRow("pause", "0", "1.0", True), cloud_at=None)
        [followup] = self._followups()
        self.assertEqual(
            ("2026-10-26T07:33:23+00:00", 3, "push"),
            (followup["executed_at"], followup["delay_s"], followup["by"]),
        )

class StatisticsTest(_LogTest):
    """What `/statistics` added or moved between two polls: a measured load per cycle
    (`loadingPercentage`), the counters, the temperature bands (issue #138)."""

    _BEFORE = {
        "programsCounter": 41,
        "loadingPercentage": [{"current": 0.9, "max": 1, "date": "2026-10-20"}],
        "mostUsedPrograms": [{"prCode": "115", "count": 9}],
        "temperatureUsage": {"temp0to30": 10, "temp40": 20, "temp60to90": 11},
        "macAddress": "AA:BB:CC:DD:EE:FF",
    }

    def test_the_changes_between_two_reads(self) -> None:
        after = dict(self._BEFORE, programsCounter=42, totalWashCycle=7,
                     macAddress="AA:BB:CC:DD:EE:00")
        after["loadingPercentage"] = self._BEFORE["loadingPercentage"] + [
            {"current": 0.4, "max": 1, "date": "2026-10-29", "nested": {"x": 1}}
        ]
        after["temperatureUsage"] = {"temp0to30": 10, "temp40": 21, "temp60to90": 11}
        new_rows, changed = cycle_log.statistics_changes(
            cycle_log.statistics_state(self._BEFORE), cycle_log.statistics_state(after)
        )
        # Only the new row, its scalars only; the lists other than the loads, and who
        # the appliance is, never.
        self.assertEqual([{"current": "0.4", "max": "1", "date": "2026-10-29"}], new_rows)
        self.assertEqual(
            {"programsCounter": ("41", "42"), "temperatureUsage.temp40": ("20", "21"),
             "totalWashCycle": (None, "7")},
            changed,
        )

    def test_the_same_read_twice_changes_nothing(self) -> None:
        state = cycle_log.statistics_state(self._BEFORE)
        self.assertEqual(([], {}), cycle_log.statistics_changes(state, state))

    def test_an_event_only_when_something_changed(self) -> None:
        self.log.statistics(new_rows=[], changed={})
        self.assertEqual([], _events(self.log))
        self.log.statistics(
            new_rows=[{"current": "0.4", "max": "1", "date": "2026-10-29"}],
            changed={"programsCounter": ("41", "42")},
        )
        [event] = _events(self.log, "statistics")
        self.assertEqual(
            {"new_rows": [{"current": "0.4", "max": "1", "date": "2026-10-29"}],
             "changed": {"programsCounter": {"before": "41", "after": "42"}}},
            {k: event[k] for k in ("new_rows", "changed")},
        )
        json.dumps(self.log.snapshot())

    def test_the_event_is_bounded(self) -> None:
        long = "x" * (TEXT_LIMIT + 10) + "AA:BB:CC:DD:EE:FF"
        self.log.statistics(
            new_rows=[{"current": str(n), "date": long} for n in range(cycle_log.ROW_LIMIT + 2)],
            changed={"programsCounter": ("1", long), "principalUserId": ("a", "b")},
        )
        [event] = _events(self.log, "statistics")
        self.assertEqual(cycle_log.ROW_LIMIT, len(event["new_rows"]))
        self.assertEqual(2, event["truncated"])
        self.assertEqual(TEXT_LIMIT, len(event["new_rows"][0]["date"]))
        self.assertEqual(TEXT_LIMIT, len(event["changed"]["programsCounter"]["after"]))
        self.assertNotIn("principalUserId", event["changed"])


class EntityTest(_LogTest):
    """The states the option, phase, programme and machine-state entities published
    (issue #138, Q3): which one showed what, and when, against the pushes."""

    def test_each_state_is_an_event(self) -> None:
        self.log.entity(key="opt_permanent_press", old="off", new="on")
        self.log.entity(key="keep_fresh", old="unknown", new="unavailable")
        self.log.entity(key="state", old=None, new="running")
        events = _events(self.log, "entity")
        self.assertEqual(
            [("opt_permanent_press", "off", "on"), ("keep_fresh", "unknown", "unavailable"),
             ("state", None, "running")],
            [(e["key"], e["before"], e["after"]) for e in events],
        )
        json.dumps(self.log.snapshot())

    def test_a_state_is_cut_and_mac_masked(self) -> None:
        self.log.entity(key="program_name", old="AA:BB:CC:DD:EE:FF", new="y" * 200)
        [event] = _events(self.log, "entity")
        self.assertEqual("***", event["before"])
        self.assertEqual(TEXT_LIMIT, len(event["after"]))


class SessionTest(unittest.TestCase):
    """The log per appliance id at module level: a reload adds to it."""

    def setUp(self) -> None:
        cycle_log.forget_all()

    def test_attach_twice_is_one_log_with_two_sessions(self) -> None:
        first = cycle_log.attach("wm-1")
        second = cycle_log.attach("wm-1")
        self.assertIs(first, second)
        self.assertIsNot(first, cycle_log.attach("wm-2"))
        snapshot = first.snapshot()
        self.assertEqual(2, snapshot["sessions"])
        self.assertEqual([("session", 1), ("session", 2)],
                         [(e["kind"], e["session"]) for e in snapshot["events"]])

    def test_a_later_session_logs_only_what_differs(self) -> None:
        log = cycle_log.attach("wm-1")
        log.seed({"machMode": "1", "temp": "40", "prCode": "115"})
        self.assertEqual([], _events(log, "shadow"))  # the first session: silent
        log.shadow("mqtt", [ShadowRow("temp", "40", "30", True)])
        log.shadow("mqtt", [ShadowRow("prCode", "115", "136", False)])  # refused
        cycle_log.attach("wm-1")  # a reload
        log.seed({"machMode": "2", "temp": "30", "prCode": "115", "prPhase": "1"})
        resumed = _events(log, "shadow")[-1]
        self.assertTrue(resumed["resumed"])
        self.assertEqual("rest", resumed["road"])
        self.assertEqual(
            [{"key": "machMode", "before": "1", "after": "2"},
             {"key": "prPhase", "before": None, "after": "1"}],
            _rows(resumed),
        )

    def test_forget_all_starts_over(self) -> None:
        log = cycle_log.attach("wm-1")
        cycle_log.forget_all()
        self.assertIsNot(log, cycle_log.attach("wm-1"))


def _context(mach_mode="1", stamp=_T0, activity=None, **values):
    parameters = {"prCode": "115", "machMode": mach_mode, "stainType": "0", **values}
    return {
        "shadow": {"parameters": {
            key: {"parNewVal": value, "lastUpdate": stamp} for key, value in parameters.items()
        }},
        "activity": {} if activity is None else activity,
        "commandHistory": None,
        "lastConnEvent": {"category": "CONNECTED"},
    }


class EngineHooksTest(_Harness):
    """`HonAppliance`: the reads, our writes and the edge records reach the log."""

    def setUp(self) -> None:
        super().setUp()
        cycle_log.forget_all()

    def _washer(self, kind="WM"):
        self.TYPE = kind
        app = self._appliance([], _context())
        # The setup's read sets the clock of update() since B7-6: as if it ran the
        # minute before, so the poll below reads.
        app._last_update -= timedelta(seconds=60)
        return app

    def test_each_followed_type_has_a_log_and_the_others_none(self) -> None:
        for kind in ("WM", "WD", "TD", "DW"):
            with self.subTest(kind=kind):
                self.assertIsInstance(self._washer(kind).cycle_log, CycleLog)
        for kind in ("AC", "REF", "OV"):
            with self.subTest(kind=kind):
                self.assertIsNone(self._washer(kind).cycle_log)

    def test_load_attributes_logs_rest_rows_with_the_reason(self) -> None:
        app = self._washer()
        log = app.cycle_log
        # The first read of a session seeds the log silently.
        self.assertEqual(["session", "context"], [e["kind"] for e in _events(log)])
        # A poll: machMode moves with its stamp, prCode's stamp moves alone.
        self.cloud.context = _context("2", activity=_activity("HQD_COTTONS", "appliance"))
        self.cloud.context["shadow"]["parameters"]["machMode"]["lastUpdate"] = _T1
        self.cloud.context["shadow"]["parameters"]["prCode"]["lastUpdate"] = _T1
        self.loop.run_until_complete(app.update())
        [rest] = _events(log, "shadow")
        self.assertEqual("rest", rest["road"])
        self.assertEqual(
            [{"key": "prCode", "before": "115", "after": "115", "same": True, "stamp": _T1},
             {"key": "machMode", "before": "1", "after": "2", "stamp": _T1}],
            _rows(rest),
        )
        # The read a cycle edge asked for: the activity has closed.
        self.cloud.context["activity"] = {}
        self.loop.run_until_complete(app.update(force=True))
        self.assertEqual(["load", "poll", "cycle_read"],
                         [e["reason"] for e in _events(log, "context")])

    def test_a_key_a_poll_lists_for_the_first_time_is_new(self) -> None:
        app = self._washer()
        self.cloud.context = _context(antiCreaseStatus="1")
        self.cloud.context["shadow"]["parameters"]["antiCreaseStatus"]["lastUpdate"] = _T1
        self.loop.run_until_complete(app.update())
        [rest] = _events(app.cycle_log, "shadow")
        self.assertEqual(
            [{"key": "antiCreaseStatus", "before": None, "after": "1", "new": True,
              "stamp": _T1}],
            _rows(rest),
        )
        self.assertEqual("1", str(app.attributes["parameters"]["antiCreaseStatus"]))

    def test_the_seeding_read_logs_no_new_key(self) -> None:
        self.TYPE = "WM"
        app = self._appliance([], _context(antiCreaseStatus="1"))
        self.assertEqual([], _events(app.cycle_log, "shadow"))

    def test_a_dropped_answer_is_logged(self) -> None:
        app = self._washer()
        gate = asyncio.Event()
        answers = [_context("1"), _context("2")]

        async def load_attributes(appliance):
            answer = answers.pop(0)
            if answer["shadow"]["parameters"]["machMode"]["parNewVal"] == "1":
                await gate.wait()
            return answer

        self.cloud.load_attributes = load_attributes

        async def overlap():
            first = asyncio.ensure_future(app.load_attributes(reason="poll"))
            await asyncio.sleep(0)
            await app.load_attributes(reason="cycle_read")
            gate.set()
            await first

        self.loop.run_until_complete(overlap())
        stale = _events(app.cycle_log, "context")[-1]
        self.assertEqual(("poll", False), (stale["reason"], stale["applied"]))

    def test_our_write_after_a_command_is_logged_local(self) -> None:
        app = self._washer()
        app.sync_payload_to_params({"stainType": "19", "prCode": "115", "absent": "1"})
        [local] = _events(app.cycle_log, "shadow")
        self.assertEqual("local", local["road"])
        self.assertEqual([{"key": "stainType", "before": "0", "after": "19"}], _rows(local))

    def test_the_edge_record_is_logged(self) -> None:
        app = self._washer()
        app.note_cycle_read({"edge": "end", "asked_at": _T0, "reads": []})
        [read] = _events(app.cycle_log, "cycle_read")
        self.assertEqual("end", read["edge"])

    def test_a_dirty_held_value_does_not_stop_the_poll(self) -> None:
        # `parNewVal: null` or a number leaves a value whose str() raises
        # (tests/test_engine_attributes.py): the read must still apply every row, and
        # the next one must still replace it. (`machMode` is read by the washer's
        # derivation, which takes a number but not a null: the null rides `stainType`.)
        app = self._appliance([], _context(temp="40"))
        self.cloud.context = _context("1", temp="30")
        self.cloud.context["shadow"]["parameters"]["machMode"]["parNewVal"] = 2
        self.cloud.context["shadow"]["parameters"]["stainType"]["parNewVal"] = None
        self.assertTrue(self.loop.run_until_complete(app.load_attributes(reason="poll")))
        self.assertEqual("30", str(app.attributes["parameters"]["temp"]))  # a later row
        self.cloud.context = _context("2", temp="40")
        self.assertTrue(self.loop.run_until_complete(app.load_attributes(reason="poll")))
        self.assertEqual("2", str(app.attributes["parameters"]["machMode"]))
        self.assertEqual("0", str(app.attributes["parameters"]["stainType"]))
        first, second = _events(app.cycle_log, "shadow")
        self.assertEqual(
            [{"key": "machMode", "before": "1", "after": "2"},
             {"key": "stainType", "before": "0", "after": None},
             {"key": "temp", "before": "40", "after": "30"}],
            _rows(first),
        )
        self.assertEqual(
            [{"key": "stainType", "before": None, "after": "0"},
             {"key": "temp", "before": "30", "after": "40"}],
            _rows(second),
        )
        # A first read with a dirty value still seeds the log of a new object.
        cycle_log.forget_all()
        self.cloud.context["shadow"]["parameters"]["stainType"]["parNewVal"] = None
        fresh = self._appliance([], self.cloud.context)
        self.assertEqual(["session", "context"], [e["kind"] for e in _events(fresh.cycle_log)])

    def test_a_dirty_held_value_does_not_stop_our_write(self) -> None:
        app = self._washer()
        app.attributes["parameters"]["machMode"] = HonAttribute({"parNewVal": None})
        app.sync_payload_to_params({"machMode": "2", "stainType": "19"})
        self.assertEqual("2", str(app.attributes["parameters"]["machMode"]))
        self.assertEqual("19", str(app.attributes["parameters"]["stainType"]))
        [local] = _events(app.cycle_log, "shadow")
        self.assertEqual(
            [{"key": "machMode", "before": None, "after": "2"},
             {"key": "stainType", "before": "0", "after": "19"}],
            _rows(local),
        )

    def test_a_read_follows_up_a_command_from_its_slot(self) -> None:
        app = self._washer()
        sent = "2026-10-26T08:00:00.148Z"
        app.cycle_log.command(name="startProgram", programme="PROGRAMS.WM_WD.HQD_COTTONS",
                              sent=sent, outcome="accepted")
        self.cloud.context = _context("2")
        self.cloud.context["commandHistory"] = {
            "command": {"commandName": "startProgram", "timestamp": sent,
                        "transactionId": f"aa_{sent}", "macAddress": "aa"},
            "timestampAccepted": "2026-10-26T08:00:01.6Z",
            "timestampExecuted": "2026-10-26T08:00:03.1Z",
        }
        self.loop.run_until_complete(app.update())
        self.loop.run_until_complete(app.update(force=True))
        followups = [e for e in _events(app.cycle_log, "command") if e["outcome"] == "executed"]
        self.assertEqual(
            [{"name": "startProgram", "sent": sent, "executed_at": "2026-10-26T08:00:03.1Z",
              "delay_s": 2}],
            [{k: e[k] for k in ("name", "sent", "executed_at", "delay_s")} for e in followups],
        )

    def test_a_raising_follow_up_costs_neither_the_read_nor_its_context(self) -> None:
        app = self._washer()

        def boom(slot):
            raise RuntimeError("broken")

        app.cycle_log.command_outcome = boom
        self.cloud.context = _context("2", activity=_activity("HQD_COTTONS", "appliance"))
        self.assertTrue(self.loop.run_until_complete(app.load_attributes(reason="poll")))
        self.assertEqual("2", str(app.attributes["parameters"]["machMode"]))
        self.assertEqual(["load", "poll"], [e["reason"] for e in _events(app.cycle_log, "context")])

    def test_a_raising_log_costs_neither_the_read_nor_the_write(self) -> None:
        app = self._washer()

        class _Broken:
            def __getattr__(self, name):
                raise RuntimeError("broken")

        app._cycle_log = _Broken()
        self.cloud.context = _context("2")
        self.assertTrue(self.loop.run_until_complete(app.load_attributes(reason="poll")))
        self.assertEqual("2", str(app.attributes["parameters"]["machMode"]))
        app.sync_payload_to_params({"stainType": "19"})
        self.assertEqual("19", str(app.attributes["parameters"]["stainType"]))
        app.note_cycle_read({"edge": "start"})
        self.assertEqual({"edge": "start"}, app.cycle_read)


if __name__ == "__main__":
    unittest.main()
