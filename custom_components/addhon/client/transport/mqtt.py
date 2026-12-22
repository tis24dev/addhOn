# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""addhOn MQTT client (AWS IoT realtime push).

Realtime push client built on awscrt directly.

Receives the session (`NativeHon`) and reads its `api` (tokens: `load_aws_token` +
`auth.id_token`), `appliances`, `notify` (all duck-typed): the `appliance` objects are the
parser engine, touched only via its public interface.

Lifecycle and message-handling notes:
- `stop()` cancels and awaits the watchdog BEFORE stopping the client, so a `_start()`
  in flight does not recreate an orphan connection (which would leak one AWS IoT
  connection per reload);
- `_on_message` is defensive: appliance not found for the topic / missing
  parameters -> skip instead of crash. A `parName` never seen before over MQTT is
  SKIPPED (it is recovered at the next HTTP poll); only parameters already present in
  `attributes["parameters"]` (seeded by the `load_attributes` HTTP poll) are updated.
  Creating the entry on the fly is an option not yet necessary.

awscrt/awsiot are imported at the top: the module is NOT importable dry; whoever uses
it (`NativeHon`) imports it lazily. The lifecycle INFO noise is governed by
`logging_utils` on this logger.
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging
import secrets
import threading
from datetime import datetime, timezone
from typing import Any

from awscrt import mqtt5
from awsiot import mqtt5_client_builder  # type: ignore[import-untyped]

from ..budget import CYCLE_READ, budgeted
from ..engine.cycle_log import ShadowRow, value_text
from .device import MOBILE_ID
from .values import AWS_AUTHORIZER, AWS_ENDPOINT
from ...command_diagnostics import observe_mqtt_update
from ...debug_utils import redact_id, redact_identity, redact_topic
from ...error_codes import (
    AWS_TOKEN_FAILED,
    CONNECTION_REFUSED,
    DECODE_ERROR,
    DNS_FAILURE,
    MQTT_CONNECT_TIMEOUT,
    MQTT_SUBSCRIBE_TIMEOUT,
    NETWORK_TIMEOUT,
    RATE_LIMITED,
    SERVER_ERROR,
    TLS_FAILURE,
    UNKNOWN,
    HonCodedError,
    classify,
)

_LOGGER = logging.getLogger(__name__)

_WATCHDOG_INTERVAL = 5  # seconds
_SUBSCRIBE_TIMEOUT = 10  # seconds
# MQTT 5 SUBACK reason codes from 128 up refuse the subscription. awscrt does not turn
# them into an error: it resolves the subscribe future with the SUBACK whenever one
# arrives (awscrt 0.38.3, `s_on_subscribe_complete_fn` and `Client.subscribe`).
_SUBACK_REFUSED = 128
# How many times one connection asks for a refused topic before leaving it until the
# next one, as app 2.33.5 does (`subscribeInBatches`: attempts 1 to 3, apk3
# decomp.txt:785684-785693 and 786633-786896; a new `connect` starts over, 785850).
_SUBACK_ATTEMPTS = 3
# Consecutive down ticks before the watchdog forces a full client rebuild. awscrt's
# mqtt5 client auto-reconnects on its own (with backoff); rebuilding every tick would
# tear that down and re-hit the AWS authorizer-token endpoint each cycle. Waiting for
# sustained downtime lets the native reconnect recover first.
_RECONNECT_AFTER_FAILED_TICKS = 3
# Additive backoff cap (seconds) applied to the watchdog cadence after consecutive
# rebuild failures, so a persistent 5xx from the AWS authorizer is not hammered
# every tick. Reset to 0 on recovery; never masks (each failure still logs WARNING).
_RECONNECT_BACKOFF_CAP = 60
# The read of the context a push at the start or the end of a cycle asks for (issue
# #130, decisions C2/C3): 3 s after the push, then once more 10 s later if the activity
# does not show the change yet. Live read on mik's air conditioner, 2026-10-25: the
# activity opened and closed with the shadow, readable 2 s after the change.
_CYCLE_READ_DELAY = 3  # seconds
_CYCLE_READ_RETRY = 10  # seconds


def _note_push(log: Any, rows: list, unseeded: list, payload: dict) -> None:
    """Hand what a push carried to the appliance's cycle log (issue #138).

    Runs on the awscrt thread: the log takes its own lock and does no I/O. Never raises,
    so a broken log cannot cost the push it describes.
    """
    try:
        log.shadow(
            "mqtt",
            rows,
            cloud_at=payload.get("timestamp"),
            event_id=payload.get("eventId"),
            unseeded=unseeded,
        )
    except Exception:  # noqa: BLE001 - diagnostics only
        _LOGGER.debug("MQTT: cycle log failed", exc_info=True)


def _utc_now() -> str:
    """Home Assistant's UTC instant, as the cycle-read record keeps it."""
    return datetime.now(timezone.utc).isoformat()
# Consecutive in-place re-subscribe FAILURES (transport reports connected, but the
# SUBACK keeps stalling) before the watchdog stops retrying the subscribe and escalates
# to a full _start() rebuild. A half-open socket awscrt still believes is connected, or
# a stale/revoked AWS custom-authorizer session that never fires a disconnection
# callback: WITHOUT this cap the connected-but-unsubscribed branch never yields to the
# rebuild path, so the in-place re-subscribe loops forever and NEVER refreshes the AWS
# token / tears down the dead client (only _start() does that). Hitting the cap routes
# to a full rebuild PROMPTLY -- skipping the _RECONNECT_AFTER_FAILED_TICKS grace wait,
# since this connection is already known dead. Reset to 0 on ANY successful subscribe,
# and after a pass where the broker only refused: it answered, so it is not dead.
_MAX_RESUBSCRIBE_FAILURES = 3

# MQTT 5 CONNACK reason codes that refuse the credentials themselves: 0x86 Bad User
# Name or Password and 0x87 Not authorized. On the custom authorizer they mean the
# token the client was signed with is no longer accepted, and every auto-reconnect of
# awscrt presents that same token again; only a refresh and a rebuild can recover.
_AUTH_REFUSED_REASON_CODES = frozenset({0x86, 0x87})


def _refuses_credentials(data: Any) -> bool:
    """A connection failure whose CONNACK refused the token (see above)."""
    connack = getattr(data, "connack_packet", None)
    code = getattr(connack, "reason_code", None)
    try:
        return int(code) in _AUTH_REFUSED_REASON_CODES
    except (TypeError, ValueError):
        return False

# Only operational failures are allowed to make the initial MQTT connection
# polling-only while the watchdog retries. UNKNOWN is deliberately absent: an
# ImportError, TypeError, AttributeError or invalid builder contract is a code/config
# regression and must fail setup visibly instead of being hidden forever.
_RETRYABLE_STARTUP_CODES = frozenset(
    {
        AWS_TOKEN_FAILED,
        MQTT_CONNECT_TIMEOUT,
        NETWORK_TIMEOUT,
        DNS_FAILURE,
        TLS_FAILURE,
        CONNECTION_REFUSED,
        RATE_LIMITED,
        SERVER_ERROR,
        DECODE_ERROR,
    }
)


class SubscribeRefused(RuntimeError):
    """The broker answered the SUBSCRIBE and refused the topic."""


class MqttStartupUnavailable(HonCodedError):
    """Retryable failure before the MQTT client's watchdog could be started."""


_STRUCTURAL_ERRORS = (
    AssertionError,
    AttributeError,
    ImportError,
    IndexError,
    KeyError,
    NameError,
    TypeError,
)


def _is_structural_error(error: BaseException) -> bool:
    """True for deterministic code/schema errors which retry cannot repair."""
    if isinstance(error, _STRUCTURAL_ERRORS):
        return True
    # JSONDecodeError and UnicodeDecodeError are ValueErrors but represent unreadable
    # cloud responses, not deterministic builder/schema faults.
    return isinstance(error, ValueError) and not isinstance(
        error, (json.JSONDecodeError, UnicodeDecodeError)
    )


def _retryable_startup_code(error: BaseException):
    """Return a stable retry code, or None for a fail-fast setup error."""
    if _is_structural_error(error):
        return None
    code = classify(error, phase="aws_token")
    if code in _RETRYABLE_STARTUP_CODES:
        return code
    # awscrt surfaces native connection/runtime failures through one generic class.
    # Invalid argument/state errors are deterministic builder-contract faults; other
    # CRT failures are operational and should use the existing MQTT connect code.
    if type(error).__name__ == "AwsCrtError":
        crt_name = str(getattr(error, "name", "")).upper()
        if any(
            marker in crt_name
            for marker in ("INVALID_ARGUMENT", "INVALID_STATE", "ALREADY_STARTED")
        ):
            return None
        return MQTT_CONNECT_TIMEOUT
    return None


def _subscribed_topics(appliance) -> list:
    """Subscribe topics of an appliance, tolerating null/non-dict info shapes.

    `info.get("topics", {})` returns {} only on a MISSING key, NOT on an explicit
    null value (the cloud routinely sends nested nulls): `None.get(...)` would then
    raise and, in the topic-match generator, drop the message for EVERY appliance.
    """
    info = getattr(appliance, "info", None)
    topics = info.get("topics") if isinstance(info, dict) else None
    sub = topics.get("subscribe") if isinstance(topics, dict) else None
    return sub if isinstance(sub, list) else []


class NativeMqttClient:
    """Realtime push via AWS IoT MQTT5 on top of the native session."""

    def __init__(self, hon: Any, mobile_id: str) -> None:
        self._hon = hon
        self._mobile_id = mobile_id or MOBILE_ID
        self._api = hon.api
        self._appliances = hon.appliances
        self._client: mqtt5.Client | None = None
        self._connection = False
        # Distinct from _connection: the SET of topic strings currently subscribed
        # (acked). _connection ("transport connected", set by the awscrt connection-
        # success callback) and "appliance topics actually subscribed" are TWO states;
        # conflating them made the watchdog treat a connected-but-unsubscribed client as
        # healthy and stop rebuilding, so realtime pushes were silently dead until the
        # next full AWS IoT disconnect (the 60s HTTP poll masks it). Two failure modes
        # leave us connected-but-unsubscribed:
        #   1. a rebuild whose subscribe hits _SUBSCRIBE_TIMEOUT (success callback
        #      already flipped _connection=True before the SUBACK stalled);
        #   2. awscrt's own auto-reconnect after a transient blip -- AWS IoT custom-
        #      authorizer websocket sessions are clean (no session_behavior is set in
        #      _start(), so subscriptions are NOT restored across a reconnect).
        # Both are recovered by the watchdog: see _watchdog().
        #
        # A SET (per topic) rather than a single binary flag gives PER-TOPIC isolation:
        # one appliance whose SUBACK stalls no longer blocks the rest (H1 starvation),
        # and the watchdog can distinguish "one bad appliance" (some topics subscribed,
        # transport alive -> keep retrying the missing, do NOT rebuild) from "dead
        # connection" (no topic subscribes at all -> escalate to a full rebuild).
        self._subscribed_topics_set: set[str] = set()
        # {topic: SUBACK refusals} of the current connection. A topic at
        # `_SUBACK_ATTEMPTS` is no longer missing. Rebound, like the set above,
        # wherever the connection and its subscriptions are lost.
        self._refusals: dict[str, int] = {}
        # Bumped on every _start(): the state-mutating lifecycle callbacks are bound
        # to the generation of the client that registered them, so a late event from a
        # client we already stopped cannot flip self._connection on the new one (awscrt
        # stop() is asynchronous). See _is_stale_generation.
        self._generation = 0
        # The connection's token generation the current client was signed with, and,
        # once the broker refused that token, the generation it refused: the next
        # rebuild refreshes it first (`_start`). The refresh is the connection's own
        # single-flighted recovery, so a REST request that already rotated the tokens
        # is not repeated.
        self._token_generation: int | None = None
        self._refused_generation: int | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        # The loop `create()` ran on, the session's own, where the reads a push asks for
        # are run (a push arrives on an awscrt thread); and the read pending or running
        # for each appliance, by `id()` (see `_ask_cycle_read`).
        self._loop: asyncio.AbstractEventLoop | None = None
        self._cycle_reads: dict[int, Any] = {}
        # Set by `stop()` before it cancels those reads, cleared when the client runs
        # again (`create()`, the watchdog); the lock makes the check and the scheduling
        # in `_ask_cycle_read` one step against the swap in `stop()`, so a push already
        # in flight cannot schedule a read stop() never sees (review of PR #139, S3).
        # Reentrant: a done-callback may run on the thread that holds it.
        self._stopping = False
        self._reads_lock = threading.RLock()

    @property
    def client(self) -> mqtt5.Client:
        if self._client is None:
            raise AttributeError("MQTT client not started")
        return self._client

    def _set_setup_phase(self, phase: str) -> None:
        """Record the setup phase on the parent session so a setup watchdog expiring
        during the FIRST connect is attributed to the right MQTT step. Only set from
        create() (not the watchdog reconnect, which runs after setup)."""
        hon = self._hon
        if hon is not None:
            try:
                hon._setup_phase = phase
            except Exception:  # pragma: no cover - defensive
                pass
            try:
                # The HIERARCHICAL mirror too (client/phase.py). `NativeHon.setup()`
                # wraps this call in a `phase("mqtt_start")` scope for the MQTT_START
                # budget, and that scope is what the cross-thread watchdog reads --
                # without the refinement the outer name would SHIELD the flat mirror
                # above and cost the connect/subscribe distinction. `step()` only
                # rewrites the mirror (no ContextVar push), and the enclosing scope
                # restores it on exit, so a refinement cannot outlive the start.
                hon._phase_tracker.step(phase)
            except Exception:  # pragma: no cover - defensive
                pass

    async def create(self) -> "NativeMqttClient":
        self._loop = asyncio.get_running_loop()
        with self._reads_lock:
            self._stopping = False
        try:
            self._set_setup_phase("mqtt_connect")
            try:
                await self._start()
            except Exception as err:
                code = _retryable_startup_code(err)
                if code is None:
                    raise
                # MQTT is an acceleration channel; HTTP polling remains the source of
                # truth. Retain THIS NativeMqttClient and start its existing watchdog so
                # a temporary AWS-token outage heals without a config-entry reload. Stop
                # a partially-created native client first: it owns sockets/worker threads
                # and cannot be left beside the later watchdog-created generation.
                await self.stop()
                await self._start_watchdog()
                _LOGGER.warning(
                    "[%s] MQTT startup deferred; continuing with HTTP polling and "
                    "retrying in the background",
                    code.label,
                    exc_info=True,
                )
                return self
            gen = self._generation
            self._set_setup_phase("mqtt_subscribe")
            await self._subscribe_missing()
            # Subscriptions are now in place: commit the set so the watchdog does not
            # treat the initial connect as connected-but-unsubscribed (see _watchdog).
            # Re-check connection AND generation AFTER the await, not unconditionally:
            # a disconnection callback (on the awscrt thread) can fire mid-subscribe and
            # clear the set (via the lifecycle callback); committing it unconditionally
            # here would resurrect a "healthy on a dropped session" state (the exact bug
            # class this set exists to kill). gen == _generation also guards against a
            # rebuild landing during the await.
            if not (self._connection and gen == self._generation):
                self._subscribed_topics_set = set()
            await self._start_watchdog()
        except BaseException:
            # _start() has already started the awscrt client; if a later step fails
            # create() raises BEFORE NativeHon stores us (session._make_mqtt), so
            # NativeHon.close() can never reach the client -> the socket + native
            # worker threads leak. Tear it down here (stop() is idempotent and
            # exception-guarded). BaseException so a cancelled setup also cleans up;
            # we re-raise to preserve the original error/cancellation.
            await self.stop()
            raise
        return self

    def _stop_client(self) -> None:
        """Stop and clear only the native client, leaving watchdog ownership alone."""
        client, self._client = self._client, None
        self._connection = False
        self._subscribed_topics_set = set()
        self._refusals = {}
        if client is None:
            return
        # Invalidate callbacks BEFORE stop(): awscrt shutdown is asynchronous and can
        # emit a queued success/failure after stop. Without the bump that late event is
        # still "current" and can resurrect a false connected state on a client we no
        # longer own, causing the watchdog to skip recovery (especially with zero topics).
        self._generation += 1
        try:
            client.stop()
        except Exception as err:  # pragma: no cover - defensive
            _LOGGER.debug("addhOn: MQTT client stop failed: %s", err)

    async def stop(self) -> None:
        """Stop watchdog (cancel+await) and then the awscrt client. Idempotent."""
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            try:
                await self._watchdog_task
            except asyncio.CancelledError:
                pass
            except Exception as err:  # pragma: no cover - defensive
                _LOGGER.debug("addhOn: awaiting MQTT watchdog cancel failed: %s", err)
            self._watchdog_task = None
        with self._reads_lock:
            self._stopping = True
            reads, self._cycle_reads = self._cycle_reads, {}
        for read in reads.values():
            read.cancel()
        self._stop_client()

    # -- reads a push asks for -------------------------------------------------
    def _ask_cycle_read(self, appliance: Any, before: Any) -> None:
        """Read the context soon when a push started or ended a cycle (issue #130).

        Runs on the awscrt thread. The activity that names the running programme comes
        only with the context, read by the 60 s poll: without this, a cycle started on
        the panel or from the app stayed unnamed for up to a minute. One appliance's
        context alone (decision C2), on the session's loop, scheduled from here; a
        newer edge replaces a read still pending for the same appliance.
        """
        edge_of = getattr(appliance, "cycle_edge", None)
        edge = edge_of(before) if callable(edge_of) else None
        if edge is None:
            return
        if edge == "end" and callable(ask := getattr(appliance, "ask_statistics", None)):
            # The counters move at the end of a cycle: the next poll reads them
            # instead of waiting for their 10-minute turn (B7-1).
            ask()
        with self._reads_lock:
            self._schedule_cycle_read(appliance, edge)

    def _schedule_cycle_read(self, appliance: Any, edge: str) -> None:
        """`_ask_cycle_read`'s scheduling, under `_reads_lock`; nothing once stopping."""
        loop = self._loop
        if self._stopping or loop is None or loop.is_closed():
            return
        key = id(appliance)
        if (pending := self._cycle_reads.get(key)) is not None:
            pending.cancel()
        record: dict[str, Any] = {"edge": edge, "asked_at": _utc_now(), "reads": []}
        if callable(note := getattr(appliance, "note_cycle_read", None)):
            note(record)
        # The activity open when the push came: at the start, one the cloud has not
        # replaced yet is the previous cycle's (see `cycle_edge_settled`).
        before = getattr(appliance, "activity_started", None)
        coro = self._cycle_read(appliance, edge, record, before)
        try:
            future = asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            # The loop closed between the check and the call: an unload. The poll is
            # gone too, so there is nothing left to name.
            coro.close()
            return
        self._cycle_reads[key] = future

        def _forget(done: Any) -> None:
            with self._reads_lock:
                if self._cycle_reads.get(key) is done:
                    self._cycle_reads.pop(key, None)

        future.add_done_callback(_forget)

    async def _cycle_read(
        self, appliance: Any, edge: str, record: dict[str, Any], before: Any = None
    ) -> None:
        """Read `appliance`'s context `_CYCLE_READ_DELAY` s after the push, and once more
        `_CYCLE_READ_RETRY` s later if the activity does not show `edge` yet (decision
        C3). Each read publishes like a push. Never raises: the poll is still there.
        `record` (see `HonAppliance.note_cycle_read`) gets each read and the outcome."""
        try:
            for delay in (_CYCLE_READ_DELAY, _CYCLE_READ_RETRY):
                await asyncio.sleep(delay)
                read: dict[str, Any] = {"at": _utc_now()}
                record["reads"].append(read)
                try:
                    async with budgeted(CYCLE_READ):
                        # False: an answer older than one already applied (a poll that
                        # overlapped), dropped by `load_attributes` -- nothing to
                        # publish, and not a sight of the edge (review of PR #139, S1).
                        applied = await appliance.update(force=True)
                except asyncio.CancelledError:
                    raise
                except Exception as err:  # noqa: BLE001 - the poll reads it anyway
                    _LOGGER.debug("MQTT: cycle read failed: %s", type(err).__name__)
                    read["error"] = type(err).__name__
                    record["outcome"] = "failed"
                    return
                if applied is False:
                    read["dropped"] = True
                    continue
                self._hon.notify()
                settled = getattr(appliance, "cycle_edge_settled", None)
                read["settled"] = not callable(settled) or bool(settled(edge, before))
                if read["settled"]:
                    record["outcome"] = "settled"
                    return
            record["outcome"] = "unsettled"
        except asyncio.CancelledError:
            # Replaced by a newer edge, or the client stopped.
            record["outcome"] = "cancelled"
            raise

    # -- lifecycle callbacks ---------------------------------------------------
    # The callbacks that write self._connection are registered (in _start) bound to the
    # generation of their client. awscrt stop() is asynchronous, so the client we tear
    # down during a rebuild can still emit a late disconnection/failure AFTER the new
    # client reported success; without this guard that stale event would flip
    # self._connection back to False on a healthy connection and make the watchdog count
    # a false outage (and possibly force a superfluous rebuild). An event from a
    # non-current generation is ignored.
    def _is_stale_generation(self, generation: int) -> bool:
        if generation != self._generation:
            _LOGGER.debug(
                "MQTT: ignoring stale lifecycle event (gen %s != current %s)",
                generation,
                self._generation,
            )
            return True
        return False

    def _on_link_stopped(self, data: "mqtt5.LifecycleStoppedData") -> None:
        _LOGGER.info("Lifecycle Stopped: %s", data)

    def _on_link_up(
        self, data: "mqtt5.LifecycleConnectSuccessData", generation: int
    ) -> None:
        if self._is_stale_generation(generation):
            return
        self._connection = True
        _LOGGER.info("Lifecycle Connection Success: %s", data)

    def _on_link_connecting(
        self, data: "mqtt5.LifecycleAttemptingConnectData"
    ) -> None:
        _LOGGER.info("Lifecycle Attempting Connect: %s", data)

    def _on_link_failed(
        self, data: "mqtt5.LifecycleConnectFailureData", generation: int
    ) -> None:
        if self._is_stale_generation(generation):
            return
        self._connection = False
        # A failed/dropped connection loses all subscriptions (clean session): clear
        # the set so the watchdog re-subscribes once awscrt reconnects. Rebind (atomic)
        # rather than .clear() so a concurrent reader on the hon_loop never observes a
        # half-emptied set. The generation guard above already prevents a late event
        # from an old client clearing it.
        self._subscribed_topics_set = set()
        self._refusals = {}
        _LOGGER.info("Lifecycle Connection Failure: %s", data)
        if _refuses_credentials(data):
            # The watchdog rebuilds on its next tick, without the grace left to the
            # auto-reconnect: that one would only present the refused token again.
            self._refused_generation = self._token_generation
            _LOGGER.info("MQTT: connection refused as unauthorized, refreshing the token")

    def _on_link_dropped(
        self, data: "mqtt5.LifecycleDisconnectData", generation: int
    ) -> None:
        if self._is_stale_generation(generation):
            return
        self._connection = False
        # See _on_link_failed: a disconnect drops subscriptions, so
        # the watchdog must re-establish them after the auto-reconnect. Rebind (atomic).
        self._subscribed_topics_set = set()
        self._refusals = {}
        _LOGGER.info("Lifecycle Disconnection: %s", data)

    def _on_message(self, data: "mqtt5.PublishReceivedData") -> None:
        if not (data and data.publish_packet and data.publish_packet.payload):
            return
        topic = data.publish_packet.topic
        # Defensive (this runs on an awscrt callback thread): a malformed payload
        # must be skipped, not raised, or it would crash the callback and silence
        # every later push instead of just dropping this one. Two cases:
        #   1. not decodable / not JSON -> json.loads raises;
        #   2. valid JSON but not an object (e.g. a bare list/scalar) -> the later
        #      payload.get(...) calls would raise AttributeError.
        try:
            payload = json.loads(data.publish_packet.payload.decode())
        except (ValueError, UnicodeDecodeError) as err:
            _LOGGER.debug("MQTT: undecodable payload on %s: %s", redact_topic(topic), err)
            return
        if not isinstance(payload, dict):
            # Log only the TYPE, not the value: redact_identity masks dict keys but a
            # bare scalar (e.g. a JSON string that happens to be a MAC) would pass
            # through, so never echo a non-object payload's content.
            _LOGGER.debug(
                "MQTT: non-object payload on %s: type=%s",
                redact_topic(topic),
                type(payload).__name__,
            )
            return
        # The rest also runs on the awscrt callback thread: a VALID dict payload can
        # still make the engine raise (params[name].update, sync_params_to_command, or
        # self._hon.notify -> an arbitrary HA callback). An unhandled exception here
        # would crash the callback and silence every later push, so the whole body is
        # wrapped: log at WARNING (the MQTT logger defaults to WARNING, so debug/info
        # would be muted and would mask real engine bugs) and drop just this message.
        # State is reconciled at the next HTTP poll, so skipping is safe and idempotent.
        try:
            # Every appliance subscribed to the topic takes the push. The zone clones of a
            # multi-zone appliance are built from the same list entry, so they share its
            # topics with the base device (client/session.py), each with its own shadow:
            # the first match alone left the others, the base among them, to the poll.
            appliances = [a for a in self._appliances if topic in _subscribed_topics(a)]
            if not appliances:
                _LOGGER.debug(
                    "MQTT: topic with no matching appliance: %s", redact_topic(topic)
                )
                return
            if topic and topic.startswith("$aws/events/presence/"):
                # AWS-IoT SESSION presence of OUR MQTT client (clientId-scoped; payload
                # carries clientId/sessionIdentifier/principalIdentifier). It is matched to the
                # appliances that subscribe the topic but says NOTHING about any
                # appliance's connectivity. It must NOT arm (connected) NOR clear
                # (disconnected) the appliance's stale-disconnect protection: our client
                # reconnects/drops on its own schedule, so arming would pin a genuinely
                # offline appliance online on every reconnect, and clearing would knock a
                # live, streaming appliance offline on a transient session blip (both
                # non-self-correcting while the cloud's lastConnEvent stays stale).
                # Appliance connectivity comes only from device-scoped events
                # (haier/things/<mac>/event/...) and the REST lastConnEvent.
                _LOGGER.debug(
                    "MQTT: client session presence on %s, ignored for connectivity",
                    redact_topic(topic),
                )
                # Nothing about appliance state changed: return WITHOUT notifying the
                # coordinator or logging the payload at INFO. Falling through would push a
                # spurious HA state update and echo the session payload for every client
                # (re)connect/disconnect.
                return
            applied = False
            for appliance in appliances:
                try:
                    self._apply_push(appliance, topic, payload)
                except Exception:
                    # One appliance's failure must not cost the others their push.
                    _LOGGER.warning(
                        "MQTT: handler failed for one appliance on %s",
                        redact_topic(topic),
                        exc_info=True,
                    )
                else:
                    applied = True
            if not applied:
                # Nothing changed anywhere: no state update, as before the loop.
                return
            self._hon.notify()
            _LOGGER.info("%s - %s", redact_topic(topic), redact_identity(payload))
        except Exception:
            # Broad on purpose: the body spans transport -> engine -> HA coordinator and
            # may raise arbitrary types; we must never let one reach the awscrt thread.
            _LOGGER.warning("MQTT: handler failed on %s", redact_topic(topic), exc_info=True)
            return

    def _apply_push(self, appliance: Any, topic: str, payload: dict) -> None:
        """Apply one MQTT message to one appliance subscribed to its topic."""
        if topic and "appliancestatus" in topic:
            # Realtime traffic is authoritative connectivity evidence (the hOn app
            # trusts it): mark the appliance connected and remember WHEN, using the
            # cloud-stamped payload `timestamp` (skew-free vs lastConnEvent), BEFORE
            # parsing parameters so the liveness is recorded even if a later param is
            # dirty. mark_realtime_seen is positive-only and never raises.
            appliance.mark_realtime_seen(payload.get("timestamp"))
            # The cycle's state before this push: a move into or out of a cycle
            # asks for a read of the context (see `_ask_cycle_read`).
            mode_before = getattr(appliance, "mach_mode", None)
            params = appliance.attributes.get("parameters", {})
            raw_params = payload.get("parameters")
            if not isinstance(raw_params, list):
                # The cloud may send parameters as null or a non-list; treat as
                # empty (dirty data, DEBUG not WARNING) instead of letting it drop
                # the whole message at the broad except below.
                if raw_params is not None:
                    _LOGGER.debug(
                        "MQTT: appliancestatus parameters not a list (%s), skipping",
                        type(raw_params).__name__,
                    )
                raw_params = []
            observed_values: dict[str, object] = {}
            # Every row of this push, for the cycle log of the followed types (issue
            # #138): held before and after, whether the shield of our own write
            # refused it, and the keys the shadow does not hold yet.
            log = getattr(appliance, "cycle_log", None)
            rows: list[ShadowRow] = []
            unseeded: list[str] = []
            for parameter in raw_params:
                # Skip a single malformed element (e.g. a null in the list) so the
                # valid parameters in the same batch are still applied (and notify
                # still fires), instead of dropping the entire message.
                if not isinstance(parameter, dict):
                    # Log only the TYPE, never the value (CR#4): a malformed element
                    # is a raw cloud-controlled scalar; a bare MAC/serial would
                    # bypass redaction (redact_identity is key-based, a pass-through
                    # for a scalar). Mirrors the non-object-payload / not-a-list
                    # branches above. The value is not diagnostically useful anyway.
                    _LOGGER.debug(
                        "MQTT: skipping non-dict parameter element: type=%s",
                        type(parameter).__name__,
                    )
                    continue
                name = parameter.get("parName")
                if isinstance(name, str) and "parValue" in parameter:
                    observed_values[name] = parameter["parValue"]
                # A numbered option slot the catalog maps to a real name: recorded
                # for the dump only, never translated (as the app).
                note_slot = getattr(appliance, "note_pushed_option_slot", None)
                if isinstance(name, str) and callable(note_slot):
                    note_slot(name)
                # A parName the shadow does not hold yet is created from the push,
                # as the app's shadow does (issue #138): the engine builds it
                # (`adopt_pushed_parameter`), so this module stays clear of
                # HonAttribute. A double without that method keeps the old way: the
                # name waits for the next HTTP poll and the cycle log lists it.
                if name not in params and isinstance(name, str):
                    adopt = getattr(appliance, "adopt_pushed_parameter", None)
                    if callable(adopt):
                        held = adopt(name, parameter)
                        params[name] = held
                        if log is not None:
                            rows.append(ShadowRow(name, None, value_text(held), True, new=True))
                        continue
                if name in params:
                    held = params[name]
                    # `value_text`, never `str()`: a value the cloud sent as null or
                    # a number makes `HonAttribute.__str__` raise, and the push must
                    # still apply.
                    before = value_text(held) if log is not None else None
                    # False only when the shield refused it; a double answers None.
                    applied = held.update(parameter) is not False
                    if log is not None:
                        rows.append(ShadowRow(
                            name,
                            before,
                            value_text(held) if applied else parameter.get("parNewVal"),
                            applied,
                            parameter.get("parOldVal"),
                        ))
                elif log is not None and isinstance(name, str):
                    unseeded.append(name)
            if log is not None:
                _note_push(log, rows, unseeded, payload)
            appliance.sync_params_to_command("settings")
            # The fields derived from the parameters (programName above all) follow
            # the pushed values now, not at the next poll.
            appliance.derive_attributes()
            self._ask_cycle_read(appliance, mode_before)
            try:
                observe_mqtt_update(appliance, observed_values)
            except Exception:
                # observe_mqtt_update is internally failure-safe, so anything
                # escaping is a bug in the diagnostics module rather than bad
                # input. Still swallowed, because a broken diagnostic must not
                # drop an appliance state update, but no longer silently: with a
                # bare pass the correlation could be dead for every command and
                # look exactly like a correlation that never matched.
                _LOGGER.debug(
                    "MQTT: command correlation failed", exc_info=True
                )
        elif topic and "disconnected" in topic:
            _LOGGER.info(
                "Disconnected %s: %s",
                redact_id(appliance.nick_name),
                payload.get("disconnectReason"),
            )
            # Device-scoped disconnect (haier/things/<mac>/event/disconnected): the
            # APPLIANCE itself reports offline -- authoritative. Session-presence
            # disconnects ($aws/events/presence/...) were already intercepted above, so
            # this never fires on OUR client's session drop. Route through
            # mark_realtime_disconnected so it CLEARS the realtime liveness marks too --
            # otherwise a stale REST lastConnEvent=DISCONNECTED (older than the last
            # traffic) would resurrect the appliance at the next poll. Falls back to the
            # plain setter for any appliance object that predates the method.
            mark = getattr(appliance, "mark_realtime_disconnected", None)
            if callable(mark):
                mark()
            else:  # pragma: no cover - production appliances have the method
                appliance.connection = False
        elif topic and "connected" in topic:
            # Device-scoped connect (haier/things/<mac>/event/connected): the appliance
            # reports online. Session-presence connects ($aws/events/presence/...) were
            # intercepted above, so this is not OUR client's session event. Keep the
            # transient behavior (connection True, self-corrected at the next REST poll);
            # we deliberately do NOT arm the realtime liveness here -- only true
            # mac-scoped `appliancestatus` traffic records liveness, so a bare connect
            # event cannot over-extend the stale-disconnect protection window.
            appliance.connection = True
            _LOGGER.info("Connected %s", redact_id(appliance.nick_name))
        elif topic and "discovery" in topic:
            _LOGGER.info("Discovered %s", redact_id(appliance.nick_name))

    # -- connection / subscribe / watchdog -------------------------------------
    async def _start(self) -> None:
        # The watchdog calls _start() to reconnect: overwriting self._client
        # without stopping the previous one leaks its native AWS IoT connection
        # (socket + worker threads are NOT released by GC, only by .stop()), so a
        # sustained disconnection would spawn a new orphan client every cycle.
        # _stop_client invalidates the old generation BEFORE stop(), so even a success
        # callback synchronously/late emitted by native shutdown cannot resurrect a
        # false connected state during the rebuild.
        self._stop_client()
        # A fresh client carries over no subscriptions: clear the set here (the caller
        # -- create() or the watchdog rebuild path -- re-populates it only after the
        # subscribe succeeds). Rebind (atomic) rather than .clear().
        self._subscribed_topics_set = set()
        # Reset _connection too so it tracks the CURRENT client: the new one is not up
        # until ITS generation-tagged success callback fires below. A rebuild reached via
        # the escalation branch (connected-but-unsubscribed) would otherwise carry over
        # _connection=True from the just-stopped client. That is NOT a false-healthy
        # (the set above is already empty, so the watchdog never treats it as
        # healthy), but a rebuild whose subscribe then fails would leave a
        # stale connected-but-unsubscribed state on a client that is not actually up yet,
        # sending the next tick down the in-place re-subscribe path against a dead client
        # instead of rebuilding. _stop_client already invalidated every old callback;
        # this reset establishes the initial state for the new generation.
        self._connection = False
        # Tag this client's state-mutating callbacks with a fresh generation so a late
        # event from the client just stopped cannot flip self._connection (see
        # _is_stale_generation).
        self._generation += 1
        generation = self._generation
        refused = self._refused_generation
        if refused is not None:
            await self._api.refresh_after_rejection(refused)
            if self._api.refresh_generation == refused:
                # The refresh did not rotate the tokens (token endpoint down, refresh
                # token consumed): signing again with them would only be refused. The
                # watchdog backs off and retries; the refusal stays recorded.
                raise MqttStartupUnavailable(
                    AWS_TOKEN_FAILED, "token refresh after an MQTT refusal failed"
                )
            self._refused_generation = None
        signature = await self._load_aws_signature()
        # Read after the signature request, which may itself have refreshed the tokens:
        # this is the generation the id_token below belongs to.
        self._token_generation = self._api.refresh_generation
        self._client = mqtt5_client_builder.websockets_with_custom_authorizer(
            endpoint=AWS_ENDPOINT,
            auth_authorizer_name=AWS_AUTHORIZER,
            auth_authorizer_signature=signature,
            auth_token_key_name="token",
            auth_token_value=self._api.auth.id_token,
            # AWS-IoT requires a UNIQUE MQTT clientId (awsiot docs). Keep the EXACT
            # historical on-wire shape `<mobile_id>_<16 hex>`: the custom-authorizer
            # IoT policy may pin the clientId separator/length, so we do not change it
            # without a live capture. This is interop, not a free stylistic choice.
            client_id=f"{self._mobile_id}_{secrets.token_hex(8)}",
            on_lifecycle_stopped=self._on_link_stopped,
            on_lifecycle_connection_success=functools.partial(
                self._on_link_up, generation=generation
            ),
            on_lifecycle_attempting_connect=self._on_link_connecting,
            on_lifecycle_connection_failure=functools.partial(
                self._on_link_failed, generation=generation
            ),
            on_lifecycle_disconnection=functools.partial(
                self._on_link_dropped, generation=generation
            ),
            on_publish_received=self._on_message,
        )
        self.client.start()

    async def _load_aws_signature(self) -> str:
        """Load the custom-authorizer signature and type retryable startup errors.

        This is the only synchronous network step before the awscrt client exists.
        Once ``client.start()`` succeeds, awscrt owns broker reconnects and our
        watchdog owns token refresh/rebuilds. Keeping the boundary here prevents a
        broad ``except Exception`` from hiding builder/programming regressions.
        """
        try:
            signature = await self._api.load_aws_token()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            code = _retryable_startup_code(err)
            if code is not None:
                raise MqttStartupUnavailable(
                    code, "MQTT startup is temporarily unavailable"
                ) from err
            raise
        if not signature:
            raise MqttStartupUnavailable(
                AWS_TOKEN_FAILED, "AWS IoT token response was empty"
            )
        return signature

    def _all_topics(self) -> set[str]:
        """Union of the subscribe topics of every appliance (the target set)."""
        topics: set[str] = set()
        for appliance in self._appliances:
            topics.update(_subscribed_topics(appliance))
        return topics

    async def _subscribe_topic(self, topic: str) -> None:
        # awscrt subscribe() returns a concurrent.futures.Future; await it via
        # wrap_future instead of a blocking .result(), so the hon_loop is not
        # frozen up to _SUBSCRIBE_TIMEOUT. The timeout bound is unchanged.
        future = self.client.subscribe(
            mqtt5.SubscribePacket([mqtt5.Subscription(topic)])
        )
        try:
            # Fast-path already-resolved futures. This avoids a tiny wait_for timeout
            # racing the event-loop callback that copies the concurrent Future result.
            if future.done():
                suback = future.result()
            else:
                suback = await asyncio.wait_for(
                    asyncio.wrap_future(future), _SUBSCRIBE_TIMEOUT
                )
        except asyncio.TimeoutError as err:
            # Attribute the stall to a stable code. No identity in the message
            # (the topic embeds the MAC) -> the bare timeout str only.
            raise HonCodedError(MQTT_SUBSCRIBE_TIMEOUT, str(err)) from err
        # A code awscrt does not know reads as None, and is left as before.
        for code in getattr(suback, "reason_codes", None) or ():
            if code is not None and int(code) >= _SUBACK_REFUSED:
                # No identity in the message: the topic embeds the MAC.
                raise SubscribeRefused(f"SUBACK refused the topic, reason code {int(code)}")
        _LOGGER.info("Subscribed to topic %s", redact_topic(topic))

    def _missing_topics(self) -> set[str]:
        """The topics still to subscribe: not acked, not given up on."""
        given_up = {
            topic
            for topic, count in self._refusals.items()
            if count >= _SUBACK_ATTEMPTS
        }
        return self._all_topics() - self._subscribed_topics_set - given_up

    async def _subscribe_missing(self) -> bool:
        # Per-topic isolation (H1): subscribe ONLY the topics not already in the set,
        # and a single topic's failure does NOT abort the others. The earlier
        # sequential "raise on the first timeout" loop starved every appliance AFTER a
        # slow one (it never got subscribed), so a single bad appliance early in the
        # list permanently killed realtime push for the rest. Here a failed topic is
        # logged and skipped; it is simply retried on the next watchdog tick, while the
        # healthy topics stay subscribed.
        #
        # True when the broker refused something and nothing failed otherwise: it
        # answered, so an empty set is not the dead connection the watchdog rebuilds.
        # Only about the connection the pass started on: an answer of a lost one says
        # nothing of the next (`_refusals` is rebound when a connection goes).
        refused = failed = False
        connection_refusals = self._refusals
        for topic in self._missing_topics():
            # Read before the await: a connection lost meanwhile rebinds it, and the
            # refusal then counts against the old one.
            refusals = self._refusals
            # Snapshot the set identity BEFORE the await. If a disconnect + awscrt
            # auto-reconnect (SAME generation, so no _start()) fires while this SUBACK
            # is in flight, the lifecycle handlers rebind _subscribed_topics_set to a
            # fresh empty set (the reconnected session carries no subscriptions). The
            # reconnect flips _connection back to True, so the watchdog's post-await
            # guard sees "healthy" and cannot catch it -- only this identity check can.
            ref = self._subscribed_topics_set
            try:
                await self._subscribe_topic(topic)
            except asyncio.CancelledError:
                # stop() cancels+awaits the watchdog: a cancellation must propagate,
                # never be swallowed as a per-topic failure (it is not one).
                raise
            except SubscribeRefused as err:
                refused = True
                count = refusals[topic] = refusals.get(topic, 0) + 1
                if count < _SUBACK_ATTEMPTS:
                    _LOGGER.debug(
                        "MQTT: %s (attempt %d of %d), topic %s",
                        err, count, _SUBACK_ATTEMPTS, redact_topic(topic),
                    )
                else:
                    _LOGGER.warning(
                        "MQTT: %s (attempt %d of %d), no live updates for topic %s "
                        "until the next connection",
                        err, count, _SUBACK_ATTEMPTS, redact_topic(topic),
                    )
                continue
            except Exception as err:
                # Isolate EVERY non-cancellation failure, not just the HonCodedError
                # timeout: client.subscribe()/the awscrt future can also raise transport
                # or awscrt errors, and letting those escape would abort the loop and
                # re-open the exact H1 starvation (every later topic skipped this pass).
                # A failed topic stays missing and is retried next tick; if NOTHING
                # subscribes the watchdog's blackout escalation still fires.
                failed = True
                _LOGGER.warning(
                    "MQTT: subscribe failed for one topic, continuing: %s", err
                )
                continue
            # Commit only if the session that ACKed is still the current one: an identity
            # mismatch means a reconnect rebound the set mid-await and this SUBACK belongs
            # to a session that has since dropped its subscriptions. Skip; the next
            # watchdog tick re-subscribes the topic on the fresh (empty) set.
            if self._subscribed_topics_set is ref:
                ref.add(topic)
        return refused and not failed and self._refusals is connection_refusals

    # Thin compatibility wrappers over the per-topic primitives above. _subscribe_missing
    # is the path used by create()/the watchdog; these keep the per-appliance call shape
    # for callers/tests that still drive a single appliance (note: unlike
    # _subscribe_missing they propagate a HonCodedError so the per-topic timeout
    # contract stays testable).
    async def _subscribe(self, appliance: Any) -> None:
        for topic in _subscribed_topics(appliance):
            await self._subscribe_topic(topic)

    async def _subscribe_appliances(self) -> None:
        for appliance in self._appliances:
            await self._subscribe(appliance)

    async def _start_watchdog(self) -> None:
        # The deferred start (create() stopped, the watchdog retries) runs again.
        with self._reads_lock:
            self._stopping = False
        if not self._watchdog_task or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(self._watchdog())

    async def _watchdog(self) -> None:
        failed_ticks = 0
        backoff = 0
        # Consecutive TOTAL-BLACKOUT re-subscribe ticks (Issue 1): a transport that awscrt
        # keeps reporting connected but on which NOT A SINGLE topic subscribes (half-open
        # socket / stale custom-authorizer session that never fires a disconnection
        # callback) would otherwise loop the in-place re-subscribe forever and never
        # refresh the AWS token via _start(). After _MAX_RESUBSCRIBE_FAILURES we escalate
        # to a full rebuild. Reset to 0 on ANY subscribe progress (a non-empty set after
        # the pass), on a pass of refusals alone, or on a rebuild. NOTE the change vs the binary-flag design: this counts
        # ONLY a blackout, NOT a partial miss -- one chronically broken appliance topic
        # (transport alive, other topics subscribed) is appliance-specific and must NOT
        # escalate to a rebuild that would drop the healthy subscriptions too (H1).
        resubscribe_failures = 0
        while True:
            # The rebuild (load_aws_token / subscribe) can raise transiently; without
            # this guard one exception would end the task and kill realtime until a
            # reload. Re-raise CancelledError FIRST (stop() cancels+awaits us, so
            # swallowing it would deadlock shutdown); on any other error log and keep
            # looping with an additive backoff (capped, reset on recovery).
            try:
                await asyncio.sleep(_WATCHDOG_INTERVAL + backoff)
                # Healthy ONLY when the transport is connected AND no topic is missing:
                # each target is subscribed, or was given up on after its refusals
                # (`_missing_topics`). Checking _connection alone
                # treated a connected-but-unsubscribed client as healthy and stopped
                # rebuilding (the original bug), so realtime pushes died silently until
                # the next full disconnect.
                if self._connection and not self._missing_topics():
                    failed_ticks = 0
                    backoff = 0
                    resubscribe_failures = 0
                    continue
                # Connected but at least one topic is missing (a rebuild whose subscribe
                # timed out, awscrt's own auto-reconnect on a clean session, OR one
                # chronically broken appliance topic): the transport is up, so a full
                # rebuild would needlessly tear down a working connection and re-hit the
                # AWS authorizer endpoint -- AND drop the topics that ARE subscribed.
                # Re-subscribe the MISSING topics in place instead -- UNLESS we have hit
                # _MAX_RESUBSCRIBE_FAILURES total-blackout ticks (Issue 1): a connection
                # awscrt still reports up but on which nothing SUBACKs at all is dead at
                # the application layer, and only _start() can refresh the token + rebuild
                # the client, so we fall through to the rebuild path below.
                if self._connection and resubscribe_failures < _MAX_RESUBSCRIBE_FAILURES:
                    _LOGGER.info("Re-subscribe mqtt topics")
                    gen = self._generation
                    only_refused = await self._subscribe_missing()
                    # Re-check connection AND generation AFTER the await, not an
                    # unconditional commit (Issue 3): a disconnection callback can land on
                    # the awscrt thread during the subscribe and clear the set (and
                    # _connection); trusting the set here would leave a stuck "healthy on
                    # a dropped session". gen == _generation also rejects a rebuild that
                    # landed mid-await.
                    if not (self._connection and gen == self._generation):
                        self._subscribed_topics_set = set()
                        # The connection dropped (or a new client generation landed)
                        # during the subscribe: do NOT treat this tick as recovery. Leave
                        # the counters untouched and let the next tick's not-connected
                        # path count the outage normally.
                        continue
                    if self._subscribed_topics_set or only_refused:  # this connection's
                        # At least one topic subscribed, or the broker answered every
                        # one with a refusal -> the connection is ALIVE. Any
                        # topics still missing are appliance-specific (one bad SUBACK),
                        # NOT a dead connection: do NOT escalate to a rebuild (it would
                        # drop the healthy subscriptions). Reset the outage counters as a
                        # genuine recovery (Issue 2 symmetry with the healthy branch) and
                        # keep retrying the missing topics on the next tick.
                        resubscribe_failures = 0
                        failed_ticks = 0
                        backoff = 0
                        continue
                    # Total blackout: NOTHING subscribed though awscrt reports connected.
                    # Count toward the escalation cap and back off (capped). Always
                    # `continue`: the escalation fires on the NEXT tick, where the
                    # re-subscribe branch is skipped (resubscribe_failures >= the cap) and
                    # `escalated` routes straight to the rebuild that refreshes the token
                    # and tears down the dead client. (Mirrors the old except-driven
                    # increment timing: the rebuild lands one tick past the cap.)
                    resubscribe_failures += 1
                    backoff = min(backoff + _WATCHDOG_INTERVAL, _RECONNECT_BACKOFF_CAP)
                    continue
                # Not connected (or re-subscribe escalated to a rebuild): sustained
                # downtime only forces a rebuild. Give awscrt's own auto-reconnect a
                # chance first (see _RECONNECT_AFTER_FAILED_TICKS) -- but an escalation
                # (blackout cap reached, or the broker refused the token) skips the wait,
                # the connection is already known dead.
                escalated = (
                    self._connection
                    and resubscribe_failures >= _MAX_RESUBSCRIBE_FAILURES
                ) or self._refused_generation is not None
                if not escalated:
                    failed_ticks += 1
                    if failed_ticks < _RECONNECT_AFTER_FAILED_TICKS:
                        continue
                failed_ticks = 0
                _LOGGER.info("Restart mqtt connection")
                await self._start()
                gen = self._generation
                await self._subscribe_missing()
                # Rebuild + subscribe done: commit the set. _start() reset it to empty, so
                # leaving it empty on a subscribe failure keeps the recovery loop honest.
                # Re-check connection AND generation AFTER the await (Issue 3), not an
                # unconditional commit, so a disconnect or newer generation landing during
                # the subscribe is not trusted.
                if not (self._connection and gen == self._generation):
                    self._subscribed_topics_set = set()
                resubscribe_failures = 0  # the rebuild re-subscribed
                backoff = 0  # rebuild succeeded
            except asyncio.CancelledError:
                raise
            except Exception as err:
                # Only the REBUILD path (load_aws_token / _start / the rebuild's
                # _subscribe_missing) can land here now: the in-place re-subscribe uses
                # _subscribe_missing(), which swallows a per-topic HonCodedError (the
                # blackout escalation is driven inline by resubscribe_failures, not by a
                # raise). Back off (capped, reset on recovery) so a persistent 5xx from
                # the AWS authorizer is not hammered every tick.
                code = _retryable_startup_code(err)
                if code is None and _is_structural_error(err):
                    # A deterministic code/schema error cannot heal. Stop the partial
                    # transport and surface it loudly; do not spin forever. Non-
                    # structural UNKNOWN runtime failures retain the old watchdog
                    # resilience below, because terminating the supervisor would make
                    # realtime permanently dead for this session.
                    self._stop_client()
                    _LOGGER.error(
                        "MQTT watchdog stopped after a structural recovery error",
                        exc_info=True,
                    )
                    return
                code = code or UNKNOWN
                backoff = min(backoff + _WATCHDOG_INTERVAL, _RECONNECT_BACKOFF_CAP)
                _LOGGER.warning(
                    "[%s] MQTT watchdog: reconnect failed, retrying in %ss",
                    code.label,
                    _WATCHDOG_INTERVAL + backoff,
                    exc_info=True,
                )
