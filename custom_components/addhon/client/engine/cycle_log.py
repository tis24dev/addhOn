# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What a washer, washer-dryer, dryer or dishwasher did over its last cycles (issue #138).

A diagnostics dump is a photograph: the last value of each key, the last read a push
asked for. Whether the machine echoes a start's options, when the activity opens and
closes against `machMode`, what the phase after the end does: each needs the sequence.
This log keeps it, in memory, bounded, per appliance. Events, by `kind`:

- `shadow`: the values a push (`mqtt`), a read of the context (`rest`) or our own
  shielded write after a command (`local`) handed over. A push keeps every row (R1),
  marked `refused` by the 10 s shield of our own write (the start's echo of
  `stainType`/`antiCreaseStatus` lands inside it), `same` as the value held, or
  `cloud_from` when the cloud's old value is not the one held (a push missed); the keys
  the shadow did not hold are created from the push and marked `new`; a name the
  appliance cannot adopt is listed as `unseeded`. A read keeps the rows refused,
  changed, or whose `lastUpdate` moved (`stamp`); a write of ours the rows it changed.
  Pushes that only step the countdown and consumption counters, with nothing between,
  are one event (`until`, `steps`);
- `context`: a read of the context whose activity, `commandHistory` slot or connection
  differs from the last one logged, or whose answer was dropped as stale; a read that
  repeats it is only counted on that event (`unchanged`, `last_at`);
- `command`: each command sent and how the cloud answered, a start with the minutes the
  engine expects its cycle to last (`estimated_min`); then, once, what became of
  it as the app reads it, from a read of the context whose `commandHistory` slot names it
  by the `timestamp` it was sent with and whose acceptance lies within `SLOT_WINDOW_S`
  of it: `executed` (`executed_at`, `delay_s` from the acceptance) or `not_executed`,
  accepted and not executed `NOT_RECEIVED_S` after the send. A pause, resume or stop
  the cloud drops from its slot is `executed` by the push that shows its effect within
  `NOT_RECEIVED_S` of the send instead (`by: "push"`, `executed_at` the push's instant,
  `delay_s` from the send; see `_PUSH_EFFECTS`); a follow-up without `by` is the slot's;
- `cycle_read`: a read a push at a cycle's start or end asked for, as the MQTT transport
  fills it in;
- `statistics`: what a poll's `/statistics` added or moved since the last one: the rows of
  `loadingPercentage` it did not hold (the load measured and suggested, the start date of
  one cycle each) and the scalars that changed, a map's own one level down
  (`temperatureUsage.temp40`); the first read of an appliance object only seeds; or a
  v2 answer discarded as an error body (`rejected`, its `errorType`) or for a cycle
  counter that went down (`rejected`, `stale`), the statistics held unchanged, or a
  `/maintenance-cycle` answer discarded as an error body (`rejected`,
  `maintenance_<errorCode>` or `maintenance`), the cleaning counters held unchanged;
- `entity`: a state one of the entities that show a cycle's options, phase, programme or
  machine state published (`key`, the unique_id's suffix), `unknown` and `unavailable`
  kept as the text they are; Home Assistant's listener feeds it (`__init__.py`);
- `session`: a new appliance object took the log (setup, reload).

One ring of `EVENT_LIMIT` events for every kind (R2), what it drops counted by kind.
Kept per appliance id at module level: a reload of the entry adds to the same log, a
restart of Home Assistant empties it. Values are text, MAC-shaped substrings masked, then
cut to `TEXT_LIMIT`; who started a cycle and its title never enter it (`IDENTITY_KEYS`).

Thread-safe: a push lands on an awscrt thread, a read on the client loop, the dump on
Home Assistant's. One lock per log; nothing is logged, awaited or rendered under it.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timezone
from collections.abc import Iterable, Mapping
from typing import Any, Callable, NamedTuple, Optional

from ...debug_utils import _MAC_RE
from ..helpers import parse_cloud_timestamp

EVENT_LIMIT = 2000
ROW_LIMIT = 128
TEXT_LIMIT = 64
# Accepted and still not executed this many seconds later: the command never reached the
# machine, as the app judges it (`_command_not_received_timeout`, apk2 decomp.txt
# @1021485-1021495; `updateApplianceStatus` @1021870-1022070).
NOT_RECEIVED_S = 60
# How far from a command's own timestamp the `commandHistory` slot's acceptance may lie,
# either side, for the slot's times to be that command's (`CycleLog.command_outcome`).
SLOT_WINDOW_S = 60
# How far a push's cloud instant may lie before a command's own timestamp and still be
# its evidence: the two come from different clocks (the cloud's and Home Assistant's).
# On the HQD dumps of #138 the push lands 1-3 s after the send.
PUSH_SKEW_S = 5

# The commands a push can show the outcome of, and the effect each one shows: a pushed
# row of `key` moving to one of `values`. Seen on an HQD washer: the cloud empties the
# context's `commandHistory` slot right after a `pauseProgram` or a `stopProgram`, so the
# slot never answers for them, while the push shows them done in 1-3 s (`pause` 0 -> 1;
# `prPhase` 20 -> 0 and `machMode` 7 -> 1). A stop is shown by `machMode` leaving for
# READY (1) or OFF (0), or by the phase leaving for READY (0): from the end-of-cycle
# tumbling `machMode` is 7, already outside `appliance.cycle_modes`. A start keeps its
# slot only.
_PUSH_EFFECTS: dict[str, tuple[tuple[str, frozenset[str]], ...]] = {
    "pauseProgram": (("pause", frozenset({"1"})),),
    "resumeProgram": (("pause", frozenset({"0"})),),
    "stopProgram": (("machMode", frozenset({"0", "1"})), ("prPhase", frozenset({"0"}))),
}



def _push_shows(kept: list, effects: tuple) -> bool:
    """Whether a push's rows show one of a command's effects."""
    return any(_shows(entry, key, values) for entry in kept for key, values in effects)


def _stamped_before(pushed: Optional[datetime], sent_at: Optional[datetime]) -> bool:
    """A push stamped more than `PUSH_SKEW_S` before the send; False when unreadable."""
    if pushed is None or sent_at is None:
        return False
    return (sent_at - pushed).total_seconds() > PUSH_SKEW_S


# Who started a cycle and from where, never what it does: the hOn accounts, the phone,
# the start's title (a favourite's name is the user's own text), the MAC and the
# command's transaction id (`<MAC>_<timestamp>`). Left out of the log and of the options
# a cycle is kept with (`HonAppliance._start_options`).
IDENTITY_KEYS = frozenset({
    "principalUserId", "secondaryUserId", "macAddress", "prStrDisp", "prStr",
    "mobileId", "mobileOs", "osVersion", "appVersion", "deviceModel", "transactionId",
})
_IDENTITY = frozenset(key.lower() for key in IDENTITY_KEYS)

# The counters a running cycle moves a step at a time, and the step of one push (None:
# any increase). A push of these steps alone joins the run before it.
_COUNTERS: dict[str, Optional[float]] = {
    "remainingTimeMM": -1,
    "remainingMainWashTime": -1,
    "currentCycleTime": 1,
    "currentWaterUsed": None,
    "currentElectricityUsed": None,
    "totalWaterUsed": None,
    "totalElectricityUsed": None,
}
_PLAIN = frozenset({"key", "before", "after"})
# `CycleLog.command` without an estimate: not a start that has one.
_NO_ESTIMATE: Any = object()
_CONTAINERS = (Mapping, list, tuple, set, frozenset)


class ShadowRow(NamedTuple):
    """One value handed to the shadow: held `before`, held `after` (the value offered
    when `applied` is False), the cloud's own old value and the row's `lastUpdate` when
    it moved."""

    key: str
    before: str | None
    after: str | None
    applied: bool
    cloud_old: str | None = None
    stamp: str | None = None
    # The key was created by this push (the shadow had not seeded it).
    new: bool = False


def is_identity_key(key: Any) -> bool:
    """Whether `key` names who started a cycle rather than what it does."""
    return isinstance(key, str) and key.lower() in _IDENTITY


def _text(value: Any) -> Optional[str]:
    """A value as the log keeps it: text, MAC-shaped substrings masked, then cut."""
    if value is None or isinstance(value, _CONTAINERS):
        return None
    try:
        text = str(value)
    except Exception:  # noqa: BLE001 - a foreign object must not cost the event
        return None
    return _MAC_RE.sub("***", text)[:TEXT_LIMIT]


def value_text(value: Any) -> Optional[str]:
    """`value` as the log keeps it, None when it has no text. Never raises: a row the
    cloud sent with `parNewVal` a number leaves a held value whose `str()` raises, and
    a null one reads as "" through it; the hooks read the value held before and after
    each update with this: a held value is read raw (`_value`), not through `str()`."""
    return _text(getattr(value, "_value", value))


def _scalars(values: Any) -> dict[str, Optional[str]]:
    """The scalar entries of `values` as text, the identity keys left out."""
    kept: dict[str, Optional[str]] = {}
    for key, value in values.items() if isinstance(values, Mapping) else ():
        if len(kept) == ROW_LIMIT:
            break
        name = _text(key)
        if name is not None and not is_identity_key(key) and not isinstance(value, _CONTAINERS):
            kept[name] = _text(value)
    return kept


def context_summary(attributes: Mapping, activity: Any) -> dict:
    """What one read of the context says about the cycle, as the log compares it.

    `activity` is the read's activity, None when the payload carried none. Its start, the
    instant the machine started executing it (`activityExecutionStarted`, which the app
    titles and times the cycle from, apk2 decomp.txt @4175867, @4187993-4188011), its
    end and the scalars of its `attributes` are kept; of the `commandHistory` slot its
    scalars and its command's; of `lastConnEvent` the category. Identity keys are left
    out everywhere.
    """
    attributes = attributes if isinstance(attributes, Mapping) else {}
    if not isinstance(activity, Mapping):
        summary_activity: Optional[dict] = None
    elif not activity:
        summary_activity = {}
    else:
        summary_activity = {
            key: _text(activity.get(key))
            for key in (
                "activityStarted", "activityExecutionStarted", "activityEnded", "completed"
            )
        }
        summary_activity["attributes"] = _scalars(activity.get("attributes"))
    slot = attributes.get("commandHistory")
    connection = attributes.get("lastConnEvent")
    return {
        "activity": summary_activity,
        "commandHistory": (
            _scalars(slot) | {"command": _scalars(slot.get("command"))}
            if isinstance(slot, Mapping)
            else None
        ),
        "connection": (
            _text(connection.get("category")) if isinstance(connection, Mapping) else None
        ),
    }


def statistics_state(payload: Any) -> dict:
    """What one statistics payload says, as two reads are compared: `rows`, the scalars
    of each `loadingPercentage` row; `values`, every other scalar by key, a map's own
    scalars one level down as `<map>.<key>`. Lists other than the loads are left out
    (`mostUsedPrograms`), and so are the identity keys."""
    payload = payload if isinstance(payload, Mapping) else {}
    loads = payload.get("loadingPercentage")
    loads = loads if isinstance(loads, list) else ()
    rows = [_scalars(row) for row in loads if isinstance(row, Mapping)]
    values: dict[str, Optional[str]] = {}
    for key, value in payload.items():
        name = _text(key)
        if name is None or is_identity_key(key):
            continue
        if isinstance(value, Mapping):
            values.update(
                (f"{name}.{inner}", text) for inner, text in _scalars(value).items()
            )
        elif not isinstance(value, _CONTAINERS):
            values[name] = _text(value)
    return {"rows": rows, "values": values}


def statistics_changes(
    before: Mapping, after: Mapping
) -> tuple[list[dict], dict[str, tuple[Optional[str], Optional[str]]]]:
    """The rows of `after` that `before` did not hold, each as often as it is new, and
    {key: (before, after)} for each value that changed, a key gone included; both
    `statistics_state`s."""
    held = list(before.get("rows", ()))
    new_rows = []
    for row in after.get("rows", ()):
        if row in held:
            held.remove(row)
        else:
            new_rows.append(row)
    old, new = before.get("values", {}), after.get("values", {})
    changed = {
        key: (old.get(key), new.get(key))
        for key in [*new, *(key for key in old if key not in new)]
        if old.get(key) != new.get(key)
    }
    return new_rows, changed


def _row(road: str, row: ShadowRow) -> Optional[dict]:
    """`row` as the log keeps it, marked, or None when `road` does not keep it."""
    key = _text(row.key)
    if key is None:
        return None
    before, after, applied = _text(row.before), _text(row.after), bool(row.applied)
    entry: dict[str, Any] = {"key": key, "before": before, "after": after}
    if row.new:
        entry["new"] = True
    elif not applied:
        entry["refused"] = True
    elif before == after:
        entry["same"] = True
    cloud_old = _text(row.cloud_old)
    if cloud_old is not None and cloud_old != before:
        entry["cloud_from"] = cloud_old
    if (stamp := _text(row.stamp)) is not None:
        entry["stamp"] = stamp
    if road == "mqtt" or not applied or before != after:
        return entry
    return entry if road == "rest" and stamp is not None else None


def _code(value: Optional[str]) -> Optional[str]:
    """A logged value as a code: an integral number folded to its integer spelling."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return str(int(number)) if number.is_integer() else value


def _shows(entry: dict, key: str, values: frozenset[str]) -> bool:
    """Whether the kept push row `entry` moves `key` to one of `values`: from the cloud's
    own old value when it differs from the one held (our shielded write may hold the
    new value already), else from the one held."""
    if entry["key"] != key:
        return False
    after = _code(entry["after"])
    return after in values and _code(entry.get("cloud_from", entry["before"])) != after


def _step(entry: dict) -> bool:
    """Whether `entry` is an unmarked step of a counter a running cycle moves."""
    if entry.keys() != _PLAIN or entry["key"] not in _COUNTERS:
        return False
    try:
        change = float(entry["after"]) - float(entry["before"])
    except (TypeError, ValueError):
        return False
    step = _COUNTERS[entry["key"]]
    return change > 0 if step is None else change == step


def _record(record: Any) -> dict:
    """A cycle read's record as the transport has filled it in so far.

    The transport writes it on the client loop without this log's lock: each level is
    copied whole (`dict()`, `list()`) before it is read.
    """
    record = dict(record) if isinstance(record, Mapping) else {}
    reads = list(record.get("reads")) if isinstance(record.get("reads"), list) else []
    return {
        "edge": _text(record.get("edge")),
        "asked_at": _text(record.get("asked_at")),
        "reads": [
            {
                key: value if isinstance(value, bool) else _text(value)
                for key, value in dict(read).items()
                if key in ("at", "settled", "dropped", "error")
            }
            for read in reads
            if isinstance(read, Mapping)
        ],
        "outcome": _text(record.get("outcome")),
    }


def _copy(value: Any) -> Any:
    """`value` with its dicts and lists copied, for a snapshot."""
    if isinstance(value, dict):
        return {key: _copy(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy(item) for item in value]
    return value


class CycleLog:
    """One appliance's log; see the module docstring."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._since = clock()
        self._events: deque[dict] = deque(maxlen=EVENT_LIMIT)
        self._seq = 0
        self._sessions = 0
        self._dropped: dict[str, int] = {}
        # The value of each key as last logged, None before the first seed: what a later
        # session's first read is compared with.
        self._known: Optional[dict[str, Optional[str]]] = None
        # The newest event while it is a run of counter steps, and the context event
        # whose summary the next reads are compared with.
        self._run: Optional[dict] = None
        self._context: Optional[dict] = None
        # The `command` events still waiting for what became of them, by the timestamp
        # they were sent with; one leaves when followed up or dropped by the ring.
        self._awaiting: dict[str, dict] = {}
        # MQTT pushes that followed up no command, kept for `_replay_pushes`: the
        # effect of a pause or a stop can arrive before the POST that sent it answers.
        self._unmatched_pushes: deque = deque(maxlen=16)

    # -- writers (each takes the lock once; the event is built before) ----------
    def _append(self, kind: str, now: float, **fields: Any) -> dict:
        """Add an event; under the lock. Any event ends a run of counter steps."""
        if len(self._events) == EVENT_LIMIT:
            evicted = self._events[0]
            self._dropped[evicted["kind"]] = self._dropped.get(evicted["kind"], 0) + 1
            if evicted is self._context:
                # The next read is logged again, so the dump always shows the last one.
                self._context = None
            if self._awaiting.get(evicted.get("sent")) is evicted:
                del self._awaiting[evicted["sent"]]
        self._seq += 1
        event = {"seq": self._seq, "at": now, "kind": kind, **fields}
        self._events.append(event)
        self._run = None
        return event

    def session(self) -> None:
        """A new appliance object took this log (setup, reload)."""
        now = self._clock()
        with self._lock:
            self._sessions += 1
            self._append("session", now, session=self._sessions)

    def seed(self, values: Mapping[str, Any]) -> None:
        """The first read of a session: stored silently on the log's first session,
        logged as what differs from the values last logged (`resumed`) on later ones."""
        now = self._clock()
        current = {
            name: _text(value)
            for key, value in values.items()
            if (name := _text(key)) is not None
        }
        with self._lock:
            known, self._known = self._known, current
            if known is None:
                return
            rows = [
                {"key": key, "before": known.get(key), "after": value}
                for key, value in current.items()
                if known.get(key) != value
            ]
            if rows:
                self._append("shadow", now, road="rest", resumed=True, **_bounded(rows))

    def shadow(
        self,
        road: str,
        rows: Iterable[ShadowRow],
        *,
        cloud_at: Any = None,
        event_id: Any = None,
        unseeded: Iterable[str] = (),
    ) -> None:
        """The rows one push, read or write of ours handed over; see the module."""
        now = self._clock()
        kept = [entry for row in rows if (entry := _row(road, row)) is not None]
        names = [name for name in map(_text, unseeded) if name is not None]
        if not kept and not names:
            return
        fields = _bounded(kept)
        if names:
            fields["unseeded"] = names[:ROW_LIMIT]
            if len(names) > ROW_LIMIT:
                fields["truncated"] = fields.get("truncated", 0) + len(names) - ROW_LIMIT
        if (cloud_at := _text(cloud_at)) is not None:
            fields["cloud_at"] = cloud_at
        if (event_id := _text(event_id)) is not None:
            fields["event_id"] = event_id
        steps = bool(kept) and fields.keys() <= {"rows", "cloud_at", "event_id"} and all(
            map(_step, kept)
        )
        with self._lock:
            if self._known is not None:
                self._known.update(
                    (entry["key"], entry["after"]) for entry in kept if "refused" not in entry
                )
            if not (steps and self._extend_run(road, kept, now, event_id)):
                event = self._append("shadow", now, road=_text(road), **fields)
                if steps:
                    self._run = event
            if road == "mqtt" and kept:
                if not self._judge_by_push(kept, fields.get("cloud_at"), now):
                    self._unmatched_pushes.append((now, kept, fields.get("cloud_at")))

    def _judge_by_push(
        self,
        kept: list,
        cloud_at: Optional[str],
        now: float,
        arrived: Optional[float] = None,
    ) -> bool:
        """Follow up the oldest accepted pause, resume or stop still waiting whose effect
        this push shows, within `NOT_RECEIVED_S` of its send on Home Assistant's clock;
        under the lock. `arrived` is when the push reached us (default `now`; earlier for
        a push replayed by `command`). `executed_at` is the push's cloud instant, else its
        arrival; `delay_s` the whole seconds from the send, None when either cannot be
        read. True when a command was followed up.

        A push stamped more than `PUSH_SKEW_S` before the send shows a state the command
        did not cause, and is not its evidence. One push follows up one command: a
        single transition cannot confirm two commands that asked for the same effect."""
        arrived = now if arrived is None else arrived
        pushed = parse_cloud_timestamp(cloud_at) if cloud_at else None
        for sent, event in list(self._awaiting.items()):
            effects = _PUSH_EFFECTS.get(event.get("name"))
            sent_at = parse_cloud_timestamp(sent)
            if (
                effects is None
                or event.get("outcome") != "accepted"
                or arrived - event["at"] > NOT_RECEIVED_S
                or _stamped_before(pushed, sent_at)
                or not _push_shows(kept, effects)
            ):
                continue
            executed_at = cloud_at or datetime.fromtimestamp(arrived, timezone.utc).isoformat()
            executed = pushed if cloud_at else parse_cloud_timestamp(executed_at)
            delay = (
                round((executed - sent_at).total_seconds())
                if executed is not None and sent_at is not None
                else None
            )
            del self._awaiting[sent]
            self._append(
                "command", now, name=event.get("name"), sent=sent, outcome="executed",
                executed_at=executed_at, delay_s=delay, by="push",
            )
            return True
        return False

    def _replay_pushes(self, sent: str, now: float) -> None:
        """Judge a just-recorded pause, resume or stop by the pushes that arrived while
        its POST was still waiting for an answer; under the lock. A push that beats the
        response finds nothing waiting, so `shadow` keeps it here for `NOT_RECEIVED_S`."""
        sent_at = parse_cloud_timestamp(sent)
        if sent_at is None:
            return
        start = sent_at.timestamp() - PUSH_SKEW_S
        for item in list(self._unmatched_pushes):
            arrived, kept, cloud_at = item
            if now - arrived > NOT_RECEIVED_S or arrived < start:
                continue
            if self._judge_by_push(kept, cloud_at, now, arrived=arrived):
                self._unmatched_pushes.remove(item)
                return

    def _extend_run(self, road: str, kept: list, now: float, event_id: Any) -> bool:
        """Join `kept` to the run before it when it continues it; under the lock."""
        run = self._run
        if run is None or run["road"] != road:
            return False
        held = {entry["key"]: entry for entry in run["rows"]}
        if (
            len(kept) != len(held)
            or {entry["key"] for entry in kept} != held.keys()
            or any(held[entry["key"]]["after"] != entry["before"] for entry in kept)
        ):
            return False
        for entry in kept:
            held[entry["key"]]["after"] = entry["after"]
        run["until"] = now
        run["steps"] = run.get("steps", 1) + 1
        if event_id is not None:
            run["last_event_id"] = event_id
        return True

    def context(
        self,
        *,
        reason: str,
        order: int,
        asked: float,
        applied: bool,
        summary: Mapping | None = None,
    ) -> None:
        """One read of the context: an event when its answer was dropped or its summary
        differs from the last one logged, otherwise counted on that one."""
        now = self._clock()
        fields = {
            "reason": _text(reason),
            "order": order if type(order) is int else None,
            "asked": asked if type(asked) in (int, float) else None,
            "applied": bool(applied),
        }
        with self._lock:
            last = self._context
            if applied and last is not None and last["summary"] == summary:
                last["unchanged"] += 1
                last["last_at"] = now
                return
            if not applied:
                self._append("context", now, **fields)
                return
            self._context = self._append(
                "context", now, **fields, summary=summary, unchanged=0
            )

    def command(
        self,
        *,
        name: str,
        programme: str | None,
        sent: str | None,
        outcome: str,
        code: Any = None,
        error: str | None = None,
        estimated_min: Any = _NO_ESTIMATE,
    ) -> None:
        """One command sent (`sent` is its timestamp, which `/history` keeps too) and
        how the cloud answered: `accepted`, `rejected` (`code`, `error`), `raised`. A
        washer, washer-dryer or dryer start also keeps `estimated_min`, the minutes the
        engine expects its cycle to last, None when it has no estimate."""
        now = self._clock()
        fields = {
            "name": _text(name),
            "programme": _text(programme),
            "sent": _text(sent),
            "outcome": _text(outcome),
        }
        if code is not None:
            fields["result_code"] = _text(code)
        if error is not None:
            fields["error"] = _text(error)
        if estimated_min is not _NO_ESTIMATE:
            fields["estimated_min"] = estimated_min if type(estimated_min) is int else None
        with self._lock:
            event = self._append("command", now, **fields)
            if fields["sent"] is not None:
                self._awaiting[fields["sent"]] = event
                if fields["outcome"] == "accepted" and fields["name"] in _PUSH_EFFECTS:
                    self._replay_pushes(fields["sent"], now)

    def command_outcome(self, slot: Any) -> None:
        """What became of a command this log holds, from a read of the context's
        `commandHistory` slot, as the app reads it (issue #138, apk2 decomp.txt
        @3271661): the slot names the command by the `timestamp` it was sent with,
        `executed` once `timestampExecuted` is set (`executed_at` as the cloud wrote it,
        `delay_s` the whole seconds from `timestampAccepted`), `not_executed` when only
        `timestampAccepted` is, more than `NOT_RECEIVED_S` after the send's own event
        (both on Home Assistant's clock).

        The slot's times move with every command, its body only with a start or a stop
        (`diagnostics._command_history_block`): a slot speaks for the command its body
        names only when its acceptance lies within `SLOT_WINDOW_S` of that command's
        timestamp, either side, and, executed, not before it was accepted. Any other
        slot, or one whose instants cannot be read, leaves the command waiting with no
        follow-up (`/history` in the dump answers for it). One follow-up per command: a
        pause, resume or stop a push has already followed up (`_judge_by_push`) is not
        judged again here.
        The slot's `transactionId` carries the MAC: it is never read."""
        if not isinstance(slot, Mapping):
            return
        command = slot.get("command")
        sent = _text(command.get("timestamp")) if isinstance(command, Mapping) else None
        if sent is None:
            return
        sent_at = parse_cloud_timestamp(command.get("timestamp"))
        accepted = parse_cloud_timestamp(slot.get("timestampAccepted"))
        if (
            sent_at is None
            or accepted is None
            or abs((accepted - sent_at).total_seconds()) > SLOT_WINDOW_S
        ):
            return
        executed_at = _text(slot.get("timestampExecuted")) or None
        if executed_at is not None:
            executed = parse_cloud_timestamp(slot.get("timestampExecuted"))
            if executed is None or executed < accepted:
                return
            fields: dict[str, Any] = {
                "outcome": "executed",
                "executed_at": executed_at,
                "delay_s": round((executed - accepted).total_seconds()),
            }
        else:
            fields = {"outcome": "not_executed"}
        now = self._clock()
        with self._lock:
            event = self._awaiting.get(sent)
            if event is None or (
                executed_at is None and not now - event["at"] > NOT_RECEIVED_S
            ):
                return
            del self._awaiting[sent]
            self._append("command", now, name=event.get("name"), sent=sent, **fields)

    def cycle_read(self, record: Mapping) -> None:
        """A read a push at a cycle's edge asked for; the transport fills `record` in
        afterwards, and the snapshot shows it as it stands then."""
        now = self._clock()
        with self._lock:
            self._append("cycle_read", now, record=record)

    def statistics(
        self,
        *,
        new_rows: list[dict],
        changed: Mapping[str, tuple[Optional[str], Optional[str]]],
    ) -> None:
        """What a poll's statistics added (`new_rows`, scalars) or moved (`changed`,
        {key: (before, after)}) since the last; nothing when both are empty."""
        now = self._clock()
        rows = [_scalars(row) for row in new_rows if isinstance(row, Mapping)]
        pairs: dict[str, dict] = {}
        for key, pair in changed.items() if isinstance(changed, Mapping) else ():
            name = _text(key)
            if name is None or is_identity_key(key) or not (
                isinstance(pair, tuple) and len(pair) == 2
            ):
                continue
            before, after = pair
            pairs[name] = {"before": _text(before), "after": _text(after)}
        if not rows and not pairs:
            return
        fields: dict[str, Any] = {}
        if rows:
            fields["new_rows"] = rows[:ROW_LIMIT]
        if pairs:
            fields["changed"] = dict(list(pairs.items())[:ROW_LIMIT])
        cut = max(len(rows) - ROW_LIMIT, 0) + max(len(pairs) - ROW_LIMIT, 0)
        if cut:
            fields["truncated"] = cut
        with self._lock:
            self._append("statistics", now, **fields)

    def statistics_rejected(self, *, reason: str) -> None:
        """A poll whose `/statistics` answer was an error body and was discarded, the
        statistics held unchanged: `reason` is its `errorType` or `error`, or `stale`
        for an answer whose cycle counter went down. Or one whose
        `/maintenance-cycle` answer was, the cleaning counters held unchanged: `reason`
        is `maintenance_<errorCode>` or `maintenance`."""
        now = self._clock()
        fields = {"rejected": _text(reason)}
        with self._lock:
            self._append("statistics", now, **fields)

    def entity(self, *, key: str, old: str | None, new: str | None) -> None:
        """A state an entity published: `key` names it by its unique_id's suffix."""
        now = self._clock()
        fields = {"key": _text(key), "before": _text(old), "after": _text(new)}
        with self._lock:
            self._append("entity", now, **fields)

    # -- reader ----------------------------------------------------------------
    def snapshot(self) -> dict:
        """A copy of the log for the dump; instants are Home Assistant's epoch seconds,
        except the cloud's own, kept as the text it sent."""
        with self._lock:
            events = [
                {key: value if key == "record" else _copy(value) for key, value in event.items()}
                for event in self._events
            ]
            state = {
                "since": self._since,
                "sessions": self._sessions,
                "dropped": dict(self._dropped),
            }
        for event in events:
            if "record" in event:
                event.update(_record(event.pop("record")))
        limits = {"events": EVENT_LIMIT, "rows": ROW_LIMIT, "text": TEXT_LIMIT}
        return {**state, "limits": limits, "events": events}


def _bounded(rows: list) -> dict:
    """{"rows": at most `ROW_LIMIT` rows, "truncated": how many were cut, if any}."""
    fields: dict[str, Any] = {"rows": rows[:ROW_LIMIT]}
    if len(rows) > ROW_LIMIT:
        fields["truncated"] = len(rows) - ROW_LIMIT
    return fields


_LOGS: dict[str, CycleLog] = {}
_LOGS_LOCK = threading.Lock()


def attach(appliance_id: str) -> CycleLog:
    """The log of `appliance_id`, created on first use; logs a new session."""
    with _LOGS_LOCK:
        log = _LOGS.get(appliance_id)
        if log is None:
            log = _LOGS[appliance_id] = CycleLog()
    log.session()
    return log


def forget_all() -> None:
    """Drop every log (tests)."""
    with _LOGS_LOCK:
        _LOGS.clear()
