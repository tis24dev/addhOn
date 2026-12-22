# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Cycle events from the machMode/prPhase sequences of Lajahome's dumps (HW90 HQD)."""
from __future__ import annotations

import asyncio
import importlib.util
import unittest
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "custom_components/addhon/laundry_events.py"
_spec = importlib.util.spec_from_file_location("addhon_laundry_events", _PATH)
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)


def _run(readings):
    tracker = ev.CycleTracker()
    out = []
    for t, mode, phase in readings:
        out += [(name, data.get("reason")) for name, data in tracker.observe(mode, phase, t)]
    return out


class CycleTrackerTest(unittest.TestCase):
    def test_an_end_without_care(self) -> None:
        # 10-29 / 11-06 / 11-11: 2/11 -> 7/10, then 7 -> 1 two minutes later.
        events = _run([(0, "1", "0"), (60, "2", "11"), (4000, "7", "10"), (4120, "1", "0")])
        self.assertEqual(
            [(ev.PROGRAM_FINISHED, "direct"), (ev.CYCLE_ENDED, None)], events
        )

    def test_an_end_with_care_then_a_stop(self) -> None:
        # 10 of 13: 2/11 -> 7/20, then a Stop from HA: 7 -> 1 within seconds.
        events = _run([(0, "1", "0"), (60, "2", "11"), (4000, "7", "20"), (4600, "1", "0")])
        self.assertEqual(
            [(ev.PROGRAM_FINISHED, "care"), (ev.CARE_STARTED, None),
             (ev.CARE_FINISHED, None), (ev.CYCLE_ENDED, None)],
            events,
        )

    def test_phase_29_is_a_care_phase_like_20(self) -> None:
        events = _run([(0, "2", "11"), (60, "7", "29"), (600, "1", "0")])
        self.assertEqual(
            [(ev.PROGRAM_FINISHED, "care"), (ev.CARE_STARTED, None),
             (ev.CARE_FINISHED, None), (ev.CYCLE_ENDED, None)],
            events,
        )

    def test_moving_between_the_care_phases_ends_nothing(self) -> None:
        events = _run([(0, "7", "20"), (10, "7", "29"), (20, "7", "20"), (30, "7", "29")])
        self.assertEqual([], events)
        events = _run([(0, "7", "29"), (10, "7", "10")])
        self.assertEqual([(ev.CARE_FINISHED, None)], events)

    def test_the_first_reading_is_only_the_baseline(self) -> None:
        # Home Assistant starts during the care phase: nothing until it changes.
        tracker = ev.CycleTracker()
        self.assertEqual([], tracker.observe("7", "20", 0))
        names = [name for name, _ in tracker.observe("1", "0", 60)]
        self.assertEqual([ev.CARE_FINISHED, ev.CYCLE_ENDED], names)

    def test_duration_from_the_start_ha_saw(self) -> None:
        tracker = ev.CycleTracker()
        tracker.observe("1", "0", 0)
        tracker.observe("2", "11", 60)
        (_, data), = tracker.observe("7", "10", 60 + 49 * 60)
        self.assertEqual(49, data["duration_min"])
        self.assertEqual("10", data["phase"])

    def test_duration_unknown_when_ha_missed_the_start(self) -> None:
        tracker = ev.CycleTracker()
        tracker.observe("2", "11", 0)          # baseline already running
        (_, data), = tracker.observe("7", "10", 3000)
        self.assertIsNone(data["duration_min"])

    def test_pause_and_repeats_make_no_event(self) -> None:
        events = _run([(0, "2", "11"), (10, "3", "11"), (20, "2", "11"), (30, "2", "11"),
                       (40, "2.0", "11.0")])
        self.assertEqual([], events)


class LaundryCycleEntityTest(unittest.TestCase):
    """The entity fires an event only if the state holds for the confirmation time."""

    def setUp(self) -> None:
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_program_select import FakeCoordinator  # installs the HA stubs

        from custom_components.addhon import event as event_platform

        self.platform = event_platform
        self.attrs = {"machMode": "2", "prPhase": "11", "programName": "cottons"}
        self.coordinator = FakeCoordinator(
            {"wm-1": {"type": "WM", "name": "WM", "attributes": self.attrs, "settings": {}}}
        )
        self.later = []
        self.cancelled = []
        self._orig = event_platform.async_call_later

        def call_later(hass, delay, action):
            self.later.append(action)
            return lambda: self.cancelled.append(action)

        event_platform.async_call_later = call_later
        self.entity = event_platform.HonLaundryCycleEvent(self.coordinator, "wm-1")
        self.entity.hass = object()
        self.entity.async_write_ha_state = lambda: None
        self.entity._handle_coordinator_update()  # baseline

    def tearDown(self) -> None:
        self.platform.async_call_later = self._orig

    def _push(self, **values) -> None:
        self.attrs.update(values)
        self.entity._handle_coordinator_update()

    def test_an_end_that_holds_fires_after_the_wait(self) -> None:
        self._push(machMode="7", prPhase="10")
        self.assertEqual([], getattr(self.entity, "fired", []))
        for action in self.later:
            asyncio.run(action(None))
        (name, data), = self.entity.fired
        self.assertEqual(ev.PROGRAM_FINISHED, name)
        self.assertEqual(("direct", "cottons"), (data["reason"], data["program"]))

    def test_a_state_that_does_not_hold_fires_nothing(self) -> None:
        self._push(machMode="7", prPhase="10")
        self.attrs.update(machMode="2", prPhase="11")  # back to running within the wait
        for action in self.later:
            asyncio.run(action(None))
        self.assertEqual([], getattr(self.entity, "fired", []))

    def _due(self) -> None:
        """Run the confirmations whose timer goes off now, as HA would: not the cancelled."""
        due, self.later = self.later, []
        for action in due:
            if action not in self.cancelled:
                asyncio.run(action(None))

    def test_a_reading_that_changes_then_returns_fires_once_after_a_full_wait(self) -> None:
        # t=0 7/10, t=3 running, t=8 7/10 again: the t=0 wait is cancelled at t=3, so
        # the event fires once, from the t=8 reading, and not after two seconds.
        self._push(machMode="7", prPhase="10")
        first = list(self.later)
        self._push(machMode="2", prPhase="11")
        self.assertEqual(first, self.cancelled)
        self._push(machMode="7", prPhase="10")
        self._due()
        names = [name for name, _ in getattr(self.entity, "fired", [])]
        self.assertEqual([ev.PROGRAM_FINISHED], names)

    def test_a_wait_dropped_after_its_timer_went_off_fires_nothing(self) -> None:
        self._push(machMode="7", prPhase="10")
        stale = list(self.later)
        self._push(machMode="2", prPhase="11")
        self.attrs.update(machMode="7", prPhase="10")  # the same reading, no update yet
        for action in stale:  # the timer had gone off before the update cancelled it
            asyncio.run(action(None))
        self.assertEqual([], getattr(self.entity, "fired", []))

    def test_a_repeat_of_the_same_reading_keeps_the_wait(self) -> None:
        self._push(machMode="7", prPhase="10")
        self._push(machMode="7", prPhase="10")
        self.assertEqual([], self.cancelled)
        self._due()
        self.assertEqual(1, len(self.entity.fired))

