# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Fewer requests to the hOn cloud (owner's decisions of 2026-12-01).

Every appliance cost three GETs a minute: its context, its statistics and its
`/maintenance-cycle`. Decisions (apk2/analysis/repo-esterni-2026-12-01-giro2/L):

- B7-1: statistics and maintenance at most every 10 minutes per appliance, plus one read
  after the end of a followed cycle; the first read after the setup stays;
- B7-2: a poll that does not read the context again (read under 5 s ago) does not read
  the statistics either;
- B7-3: after a command only the commanded appliance's context is read (its zone
  clones too), and published as a push is; the whole refresh stays for its failures;
- B7-6: the first poll does not read again a context the setup read under 60 s ago;
- C2-3: an appliance the confirmed account list no longer holds is not polled.
"""
from __future__ import annotations

import asyncio
import json
import sys
import types
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_transport_mqtt import FakeAppliance, FakeHon, _packet  # noqa: E402  (stubs first)

from custom_components.addhon import base_entity  # noqa: E402
from custom_components.addhon.client import factory  # noqa: E402
from custom_components.addhon.client.engine import appliance as appliance_mod  # noqa: E402
from custom_components.addhon.client.transport.mqtt import NativeMqttClient  # noqa: E402
from custom_components.addhon.hon_client import HonClient  # noqa: E402


def _context(mach_mode="1"):
    return {
        "shadow": {"parameters": {
            "machMode": {"parNewVal": mach_mode, "lastUpdate": "2026-12-01T10:00:00Z"},
        }},
        "activity": {},
        "commandHistory": None,
    }


class CountingCloud:
    """The cloud as the engine sees it, counting each GET by endpoint."""

    def __init__(self, context=None) -> None:
        self.context = context or _context()
        self.calls: list[str] = []

    async def load_attributes(self, appliance):
        self.calls.append("context")
        return json.loads(json.dumps(self.context))

    async def load_statistics(self, appliance):
        self.calls.append("statistics")
        return {"programsCounter": "3"}

    async def load_statistics_v2(self, appliance):
        self.calls.append("statistics")
        return {"programsCounter": "3", "resultCode": "0"}

    async def load_maintenance(self, appliance):
        self.calls.append("maintenance")
        return {}

    def take(self) -> list[str]:
        calls, self.calls = self.calls, []
        return calls


class Clock:
    """`monotonic` for the engine, moved by the test."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _appliance(cloud, kind="AC", mac="aa", zone=0):
    app = factory._native_engine_appliance_cls()(
        cloud,
        {"applianceTypeName": kind, "applianceModelId": 1, "macAddress": mac},
        zone=zone,
    )
    asyncio.run(app.load_attributes())
    cloud.take()
    return app


def _client(appliances) -> HonClient:
    client = HonClient(email="user@example.com", password="secret")
    client._run_on_hon_loop = lambda coro, timeout=None: asyncio.run(coro)
    client._api = type("Session", (), {"appliances": appliances})()
    return client


def _age_context(app, seconds=60) -> None:
    """As if the last context read were `seconds` old (the minute between polls)."""
    if app._last_update is not None:
        app._last_update -= timedelta(seconds=seconds)


class StatisticsCadenceTest(unittest.TestCase):
    """B7-1 on the engine: the turn of the statistics."""

    def setUp(self) -> None:
        self.clock = Clock()
        patcher = patch.object(appliance_mod, "monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_never_read_is_due(self) -> None:
        self.assertTrue(_appliance(CountingCloud()).statistics_due())

    def test_due_again_ten_minutes_after_the_last_read(self) -> None:
        app = _appliance(CountingCloud())
        asyncio.run(app.load_statistics())
        self.assertFalse(app.statistics_due())
        self.clock.now += appliance_mod.STATISTICS_INTERVAL - 1
        self.assertFalse(app.statistics_due())
        self.clock.now += 1
        self.assertTrue(app.statistics_due())

    def test_a_failed_read_waits_for_its_turn_too(self) -> None:
        cloud = CountingCloud()

        async def fail(appliance):
            raise RuntimeError("hOn server error (status 503)")

        cloud.load_statistics = fail
        app = _appliance(cloud)
        with self.assertRaises(RuntimeError):
            asyncio.run(app.load_statistics())
        self.assertFalse(app.statistics_due())

    def test_the_end_of_a_cycle_asks_for_a_read(self) -> None:
        app = _appliance(CountingCloud())
        asyncio.run(app.load_statistics())
        app.ask_statistics()
        self.assertTrue(app.statistics_due())
        asyncio.run(app.load_statistics())
        self.assertFalse(app.statistics_due())

    def test_a_poll_that_sees_the_end_asks_for_the_statistics(self) -> None:
        # No push told it (MQTT down): the context read itself sees machMode leave the
        # cycle.
        cloud = CountingCloud(_context("2"))
        app = _appliance(cloud, kind="WM")
        asyncio.run(app.load_statistics())
        cloud.context = _context("7")
        _age_context(app)
        asyncio.run(app.update())
        self.assertTrue(app.statistics_due())

    def test_a_start_asks_for_nothing(self) -> None:
        cloud = CountingCloud(_context("1"))
        app = _appliance(cloud, kind="WM")
        asyncio.run(app.load_statistics())
        cloud.context = _context("2")
        _age_context(app)
        asyncio.run(app.update())
        self.assertFalse(app.statistics_due())

    def test_an_appliance_not_followed_asks_for_nothing(self) -> None:
        cloud = CountingCloud(_context("2"))
        app = _appliance(cloud, kind="OV")
        asyncio.run(app.load_statistics())
        cloud.context = _context("7")
        _age_context(app)
        asyncio.run(app.update())
        self.assertFalse(app.statistics_due())


class PushedEndTest(unittest.TestCase):
    """B7-1 on the transport: a push that ends a cycle asks for the statistics."""

    class _Pushed(FakeAppliance):
        def __init__(self, edge) -> None:
            super().__init__("haier/things/MAC/event/appliancestatus/update")
            self.mach_mode = 2
            self.edge = edge
            self.asked = 0

        def cycle_edge(self, before):
            return self.edge

        def ask_statistics(self):
            self.asked += 1

    def _push(self, appliance) -> None:
        client = NativeMqttClient(FakeHon([appliance]), "MID")
        client._stopping = True  # no read scheduled: only the ask is looked at
        client._on_message(_packet(
            "haier/things/MAC/event/appliancestatus/update",
            {"parameters": [{"parName": "machMode", "parValue": "7"}]},
        ))

    def test_the_end_asks(self) -> None:
        app = self._Pushed("end")
        self._push(app)
        self.assertEqual(1, app.asked)

    def test_the_start_does_not(self) -> None:
        app = self._Pushed("start")
        self._push(app)
        self.assertEqual(0, app.asked)


class PollRequestsTest(unittest.TestCase):
    """B7-1 and B7-2 on the poll: the requests one appliance costs."""

    def setUp(self) -> None:
        self.clock = Clock()
        patcher = patch.object(appliance_mod, "monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cloud = CountingCloud()
        self.app = _appliance(self.cloud)
        _age_context(self.app, 120)  # the setup's read, too old to stand for a poll's
        self.client = _client([self.app])

    def _poll(self) -> list[str]:
        self.client._update_appliance_sync(self.app)
        self.client._first_poll_done = True  # what the round does after the first
        return self.cloud.take()

    def test_the_first_poll_reads_the_statistics(self) -> None:
        self.assertEqual(["context", "statistics", "maintenance"], self._poll())

    def test_then_only_the_context_until_ten_minutes(self) -> None:
        self._poll()
        for _ in range(9):
            self.clock.now += 60
            _age_context(self.app)
            self.assertEqual(["context"], self._poll())
        self.clock.now += 60
        _age_context(self.app)
        self.assertEqual(["context", "statistics", "maintenance"], self._poll())

    def test_the_end_of_a_cycle_reads_them_at_the_next_poll(self) -> None:
        self._poll()
        self.clock.now += 60
        _age_context(self.app)
        self.app.ask_statistics()
        self.assertEqual(["context", "statistics", "maintenance"], self._poll())

    def test_a_context_read_seconds_ago_skips_the_statistics_too(self) -> None:
        # B7-2: update() skips the context read under 5 s ago; the statistics went
        # with it until now, due or not.
        self._poll()
        self.clock.now += appliance_mod.STATISTICS_INTERVAL
        self.app.ask_statistics()
        self.assertEqual([], self._poll())
        _age_context(self.app)
        self.assertEqual(["context", "statistics", "maintenance"], self._poll())

    def test_an_object_without_the_turn_reads_them_every_poll(self) -> None:
        # A double without `statistics_due` keeps the behavior it was written for.
        calls: list[str] = []

        class Plain:
            unique_id = "p1"
            attributes: dict = {}
            statistics: dict = {}
            settings: dict = {}

            async def update(self):
                calls.append("context")
                self.attributes = {"parameters": {"machMode": "1"}}

            async def load_statistics(self):
                calls.append("statistics")

        plain = Plain()
        client = _client([plain])
        client._update_appliance_sync(plain)
        client._update_appliance_sync(plain)
        self.assertEqual(["context", "statistics"] * 2, calls)


class FirstPollReuseTest(unittest.TestCase):
    """B7-6: the context the setup read moments ago stands for the first poll's."""

    def setUp(self) -> None:
        self.cloud = CountingCloud()

    def _first_poll(self, app) -> list[str]:
        _client([app])._update_appliance_sync(app)
        return self.cloud.take()

    def test_the_setup_read_sets_the_clock(self) -> None:
        app = _appliance(self.cloud)
        self.assertTrue(app.context_read_within())
        self.assertTrue(app.context_read_within(60))

    def test_a_fresh_setup_read_is_not_read_again(self) -> None:
        app = _appliance(self.cloud)
        self.assertEqual(["statistics", "maintenance"], self._first_poll(app))

    def test_an_old_setup_read_is_read_again(self) -> None:
        app = _appliance(self.cloud)
        _age_context(app, 61)
        self.assertEqual(["context", "statistics", "maintenance"], self._first_poll(app))

    def test_a_setup_read_that_failed_is_read_at_the_first_poll(self) -> None:
        cloud = self.cloud

        async def fail(appliance):
            raise RuntimeError("hOn server error (status 503)")

        app = factory._native_engine_appliance_cls()(
            cloud, {"applianceTypeName": "AC", "applianceModelId": 1, "macAddress": "aa"},
            zone=0,
        )
        cloud.load_attributes, original = fail, cloud.load_attributes
        with self.assertRaises(RuntimeError):
            asyncio.run(app.load_attributes())
        cloud.load_attributes = original
        self.assertFalse(app.context_read_within(60))
        self.assertEqual(["context", "statistics", "maintenance"], self._first_poll(app))

    def test_a_failed_poll_read_leaves_the_context_old(self) -> None:
        # A read that fails must not pass for a fresh one: the next update reads.
        app = _appliance(self.cloud)
        _age_context(app, 61)

        async def fail(appliance):
            raise RuntimeError("hOn server error (status 503)")

        self.cloud.load_attributes, original = fail, self.cloud.load_attributes
        with self.assertRaises(RuntimeError):
            asyncio.run(app.update())
        self.cloud.load_attributes = original
        self.assertFalse(app.context_read_within())
        self.assertIsNotNone(asyncio.run(app.update()))
        self.assertEqual(["context"], self.cloud.take())

    def test_only_the_first_poll_reuses(self) -> None:
        app = _appliance(self.cloud)
        client = _client([app])
        client._first_poll_done = True
        _age_context(app, 30)
        client._update_appliance_sync(app)
        self.assertEqual(["context", "statistics", "maintenance"], self.cloud.take())

    def test_the_reused_read_still_syncs_and_sets_the_follow_baseline(self) -> None:
        # What update() does around a read runs on the context held: the setup's read
        # is followed by no settings sync, and the first poll sets the activity
        # baseline a new cycle is compared with.
        cloud = CountingCloud(_context("2"))
        cloud.context["activity"] = {"activityStarted": "2026-12-01T09:00:00Z",
                                     "attributes": {"programName": "HQD_COTTONS"}}
        app = _appliance(cloud, kind="WM")
        synced: list[str] = []
        app.sync_params_to_command = synced.append

        async def reuse():
            return app.reuse_context(60)

        self.assertTrue(asyncio.run(reuse()))
        self.assertEqual(["settings"], synced)
        self.assertEqual("2026-12-01T09:00:00Z", app._seen_activity)
        self.assertEqual([], cloud.take())

    def test_nothing_is_done_when_the_read_is_too_old(self) -> None:
        app = _appliance(self.cloud)
        _age_context(app, 61)
        synced: list[str] = []
        app.sync_params_to_command = synced.append
        self.assertFalse(app.reuse_context(60))
        self.assertEqual([], synced)


class _Clouds:
    """One counting cloud per appliance, so each one's requests can be told apart."""

    def __init__(self) -> None:
        self.by_id: dict[str, CountingCloud] = {}

    def appliance(self, mac, zone=0):
        cloud = CountingCloud()
        app = _appliance(cloud, mac=mac, zone=zone)
        _age_context(app)
        self.by_id[app.unique_id] = cloud
        return app

    def requests(self) -> dict[str, list[str]]:
        return {key: cloud.take() for key, cloud in self.by_id.items() if cloud.calls}


class RefreshAfterCommandClientTest(unittest.TestCase):
    """B7-3 on the client: what one command's refresh reads."""

    def setUp(self) -> None:
        self.clouds = _Clouds()

    def _client(self, appliances) -> HonClient:
        client = _client(appliances)
        client._hon_instance = client._api
        return client

    def test_only_the_commanded_appliance_is_read(self) -> None:
        one, two = self.clouds.appliance("m1"), self.clouds.appliance("m2")
        client = self._client([one, two])
        snapshot = client.refresh_after_command_sync(one.unique_id)
        self.assertEqual({one.unique_id: ["context"]}, self.clouds.requests())
        # The snapshot carries every appliance, as a push's does.
        self.assertEqual({one.unique_id, two.unique_id}, set(snapshot))

    def test_the_zone_clones_are_read_with_it(self) -> None:
        clones = [self.clouds.appliance("wc", zone=zone) for zone in (1, 2, 0)]
        other = self.clouds.appliance("m2")
        client = self._client([*clones, other])
        client.refresh_after_command_sync(clones[0].unique_id)
        self.assertEqual(
            {clone.unique_id: ["context"] for clone in clones}, self.clouds.requests()
        )

    def test_a_context_read_just_before_the_command_is_read_again(self) -> None:
        # That read is from BEFORE the command: the refresh after it reads anyway.
        app = self.clouds.appliance("m1")
        _age_context(app, -60)  # read moments ago
        self.assertTrue(app.context_read_within())
        self._client([app]).refresh_after_command_sync(app.unique_id)
        self.assertEqual({app.unique_id: ["context"]}, self.clouds.requests())

    def test_an_appliance_the_session_does_not_hold_reads_nothing(self) -> None:
        client = self._client([self.clouds.appliance("m1")])
        self.assertIsNone(client.refresh_after_command_sync("gone"))
        self.assertEqual({}, self.clouds.requests())

    def test_a_failed_read_raises(self) -> None:
        app = self.clouds.appliance("m1")

        async def fail(appliance):
            raise RuntimeError("hOn server error (status 503)")

        self.clouds.by_id[app.unique_id].load_attributes = fail
        with self.assertRaises(RuntimeError):
            self._client([app]).refresh_after_command_sync(app.unique_id)


class RefreshAfterCommandEntityTest(unittest.TestCase):
    """B7-3 on the entity: published like a push, the whole refresh as the fallback."""

    class _Hass:
        async def async_add_executor_job(self, job, *args):
            return job(*args)

    class _Coordinator:
        def __init__(self, client, success=True) -> None:
            self.hon_client = client
            self.published: list = []
            self.refreshes = 0
            self.last_update_success = success
            self.last_exception = None
            self.publish_snapshot = self.published.append

        async def async_refresh(self):
            self.refreshes += 1

    def _entity(self, coordinator):
        entity = object.__new__(base_entity.HonBaseEntity)
        entity.coordinator = coordinator
        entity._appliance_id = "app-1"
        entity.hass = self._Hass()
        return entity

    @staticmethod
    def _client(answer):
        def refresh(appliance_id):
            if isinstance(answer, Exception):
                raise answer
            return answer

        return types.SimpleNamespace(refresh_after_command_sync=refresh)

    def test_the_read_is_published_without_a_whole_refresh(self) -> None:
        coordinator = self._Coordinator(self._client({"app-1": {"attributes": {}}}))
        asyncio.run(self._entity(coordinator)._async_request_command_refresh())
        self.assertEqual([{"app-1": {"attributes": {}}}], coordinator.published)
        self.assertEqual(0, coordinator.refreshes)

    def test_a_failed_read_falls_back_to_the_whole_refresh(self) -> None:
        coordinator = self._Coordinator(self._client(RuntimeError("503")))
        asyncio.run(self._entity(coordinator)._async_request_command_refresh())
        self.assertEqual([], coordinator.published)
        self.assertEqual(1, coordinator.refreshes)

    def test_the_whole_refresh_still_fails_the_command_as_before(self) -> None:
        coordinator = self._Coordinator(self._client(RuntimeError("503")), success=False)
        coordinator.last_exception = RuntimeError("[ADDHON-401] hOn update error")
        with self.assertRaises(base_entity.HomeAssistantError):
            asyncio.run(self._entity(coordinator)._async_request_command_refresh())

    def test_an_unknown_appliance_falls_back(self) -> None:
        coordinator = self._Coordinator(self._client(None))
        asyncio.run(self._entity(coordinator)._async_request_command_refresh())
        self.assertEqual(1, coordinator.refreshes)

    def test_a_coordinator_without_the_publisher_falls_back(self) -> None:
        coordinator = self._Coordinator(self._client({"app-1": {}}))
        del coordinator.publish_snapshot
        asyncio.run(self._entity(coordinator)._async_request_command_refresh())
        self.assertEqual(1, coordinator.refreshes)


class RetiredApplianceTest(unittest.TestCase):
    """C2-3: an appliance gone from the account costs no request and no WARNING."""

    def setUp(self) -> None:
        self.clouds = _Clouds()
        self.one = self.clouds.appliance("m1")
        self.gone = self.clouds.appliance("m2")
        self.client = _client([self.one, self.gone])
        self.client._hon_instance = self.client._api
        self.client._first_poll_done = True
        self.polled: list[str] = []
        self.client._update_appliance_sync = lambda app: self.polled.append(app.unique_id)

    def _poll(self) -> dict:
        return asyncio.run(self.client.async_get_appliances_data())

    def test_a_retired_appliance_is_not_polled_nor_published(self) -> None:
        self.client.retire_appliances({"m2"})
        with self.assertNoLogs("custom_components.addhon.hon_client", level="WARNING"):
            data = self._poll()
        self.assertEqual(["m1"], self.polled)
        self.assertEqual({"m1"}, set(data))
        self.assertEqual({"m1"}, set(self.client.build_realtime_snapshot()))
        self.assertIsNone(self.client.refresh_after_command_sync("m2"))

    def test_the_retirement_is_logged_once(self) -> None:
        with self.assertLogs("custom_components.addhon.hon_client", level="WARNING") as logs:
            self.client.retire_appliances({"m2"})
        self.assertEqual(1, len(logs.records))
        with self.assertNoLogs("custom_components.addhon.hon_client", level="WARNING"):
            self.client.retire_appliances({"m2"})
            self._poll()
            self._poll()

    def test_back_in_the_list_it_is_polled_again(self) -> None:
        self.client.retire_appliances({"m2"})
        self.client.retire_appliances(frozenset())
        self._poll()
        self.assertEqual(["m1", "m2"], self.polled)

    def test_zone_clones_retire_with_their_mac(self) -> None:
        clones = [self.clouds.appliance("wc", zone=zone) for zone in (1, 0)]
        client = _client([self.one, *clones])
        client._first_poll_done = True
        polled: list[str] = []
        client._update_appliance_sync = lambda app: polled.append(app.unique_id)
        client.retire_appliances({"wc"})
        asyncio.run(client.async_get_appliances_data())
        self.assertEqual(["m1"], polled)


class InventoryRetireWiringTest(unittest.TestCase):
    """The inventory check hands the confirmed removals to the client."""

    def test_the_confirmed_list_retires_and_the_baseline_restores(self) -> None:
        from unittest import mock

        from custom_components import addhon
        from custom_components.addhon.client.inventory import inventory_signature

        def module(name):
            found = sys.modules.get(name)
            if found is None:
                found = sys.modules[name] = types.ModuleType(name)
            return found

        ir = module("homeassistant.helpers.issue_registry")
        ir.IssueSeverity = getattr(
            ir, "IssueSeverity", type("IssueSeverity", (), {"WARNING": "warning"})
        )
        module("homeassistant.helpers").issue_registry = ir
        event = module("homeassistant.helpers.event")
        checks: list = []
        baseline = inventory_signature([{"macAddress": "A"}, {"macAddress": "B"}])
        without_b = inventory_signature([{"macAddress": "A"}])
        reads = [without_b, without_b, baseline]
        retired: list = []

        class Hass:
            async def async_add_executor_job(self, job):
                return job()

        client = types.SimpleNamespace(
            inventory_signature=baseline,
            read_inventory_signature=lambda: reads.pop(0),
            retire_appliances=lambda macs: retired.append(set(macs)),
        )
        entry = types.SimpleNamespace(entry_id="E1", async_on_unload=lambda unsub: None)
        with (
            mock.patch.object(ir, "async_delete_issue", lambda *a, **k: None, create=True),
            mock.patch.object(ir, "async_create_issue", lambda *a, **k: None, create=True),
            mock.patch.object(
                event, "async_track_time_interval",
                lambda hass, action, interval: checks.append(action) or (lambda: None),
                create=True,
            ),
        ):
            addhon._start_inventory_watch(Hass(), entry, client)
            asyncio.run(checks[0](None))
            self.assertEqual([], retired)  # one read is not a confirmation
            asyncio.run(checks[0](None))
            self.assertEqual([{"B"}], retired)
            asyncio.run(checks[0](None))
            self.assertEqual([{"B"}, set()], retired)


if __name__ == "__main__":
    unittest.main()
