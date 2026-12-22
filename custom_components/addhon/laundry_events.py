# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The end of a washer or washer-dryer cycle, as events (the `event` platform).

Read from the shadow the coordinator publishes, `machMode` and `prPhase`. The rules
come from the cycles in Lajahome's dumps (HW90 HQD, 13 ends between 2026-10-28 and
2026-11-23, apk2/analysis/repo-esterni-2026-11-27/G-robustezza.md D): a running mode
(2, 3, 5) turns 7 in the push that ends the programme, with phase 10 when the machine
stops there and phase 20 when a care phase follows (anti-crease or Keep Fresh); the
care ends when phase 20 is left, and the cycle when the mode is back to 1. The app
shows the same: mode 7 with phase 10 is READY, with phase 20 TUMBLING (apk2
decomp.txt @1003860-1003892). Phase 29, TUMBLING_START in both washer tables of app
2.33.5 (apk3 decomp.txt:986852, 987159), is a care phase too; no dump has shown it.
Owner's decisions of 2026-11-27 and 2026-12-01: four
events, each confirmed by the state holding 10 s (event.py), no event from the first
state seen after Home Assistant starts, no cancellation event.
"""
from __future__ import annotations

from typing import Any

PROGRAM_FINISHED = "program_finished"
CARE_STARTED = "care_started"
CARE_FINISHED = "care_finished"
CYCLE_ENDED = "cycle_ended"
EVENT_TYPES = [PROGRAM_FINISHED, CARE_STARTED, CARE_FINISHED, CYCLE_ENDED]

_RUNNING_MODES = frozenset({"2", "3", "5"})
_END_MODE = "7"
_REST_MODE = "1"
_CARE_PHASES = frozenset({"20", "29"})


def state_code(value: Any) -> str:
    """A shadow value as the integer string the rules compare ('7.0' -> '7')."""
    try:
        return str(int(float(str(value))))
    except (TypeError, ValueError):
        return ""


class CycleTracker:
    """Turns successive (machMode, prPhase) readings into cycle events."""

    def __init__(self) -> None:
        self._previous: tuple[str, str] | None = None
        self._started_at: float | None = None

    def observe(self, mode: Any, phase: Any, now: float) -> list[tuple[str, dict]]:
        """The events this reading makes, with their data, in order."""
        state = (state_code(mode), state_code(phase))
        previous, self._previous = self._previous, state
        if previous is None or previous == state:
            return []  # the first reading is the baseline, a repeat is nothing new
        (was_mode, was_phase), (mode_now, phase_now) = previous, state
        if mode_now in _RUNNING_MODES and was_mode not in _RUNNING_MODES:
            self._started_at = now
        data = {"phase": phase_now, "duration_min": self._minutes(now)}
        events: list[tuple[str, dict]] = []
        if was_mode in _RUNNING_MODES and mode_now == _END_MODE:
            in_care = phase_now in _CARE_PHASES
            events.append((PROGRAM_FINISHED, {**data, "reason": "care" if in_care else "direct"}))
            if in_care:
                events.append((CARE_STARTED, dict(data)))
        elif (
            was_mode == _END_MODE
            and was_phase in _CARE_PHASES
            and not (mode_now == _END_MODE and phase_now in _CARE_PHASES)
        ):
            events.append((CARE_FINISHED, dict(data)))
        if was_mode == _END_MODE and mode_now == _REST_MODE:
            events.append((CYCLE_ENDED, dict(data)))
            self._started_at = None
        return events

    def _minutes(self, now: float) -> int | None:
        if self._started_at is None:
            return None  # Home Assistant did not see this cycle start
        return round((now - self._started_at) / 60)
