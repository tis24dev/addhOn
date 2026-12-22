# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The extra reads of an air-to-water heat pump in a diagnostics file (issue #158).

The real reader, api, connection and client over a fake HTTP session: what goes on the
wire, what each answer becomes, and what a refusal must not start. The answers follow
the forms the app reads; the names and ids in them are made up, and each one that
identifies somebody carries SECRET so that one search finds a leak.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _aw  # noqa: E402
from tests.test_transport_connection import FakeAuth  # noqa: E402  (aiohttp stubs)

from custom_components.addhon import const, diagnostics  # noqa: E402
from custom_components.addhon.client import air_to_water_forms as forms  # noqa: E402
from custom_components.addhon.client import budget  # noqa: E402
from custom_components.addhon.client.catalog_repository import (  # noqa: E402
    CommandCatalogRepository,
)
from custom_components.addhon.client.transport import (  # noqa: E402
    air_to_water_reads as reads,
    connection as connection_mod,
    tokens,
)
from custom_components.addhon.client.transport.api import HonApi  # noqa: E402
from custom_components.addhon.client.transport.connection import (  # noqa: E402
    HonConnection,
)
from custom_components.addhon.hon_client import HonClient  # noqa: E402

BASE = "https://api-iot.he.services/"
MAC = _aw.MAC
INFO = {"connectivity": "wifi|ble", "series": "r290", "brand": "haier"}


def _jwt(country: object = " IT ") -> str:
    claims = {"custom_attributes": {"PersonAccountId": "SECRET-account"}}
    if country is not None:
        claims["custom_attributes"]["Country"] = country
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"h.{body}.s"


SERIES = {"H": [0, 1], "D": [11, 13], "M": [4, 5], "Y": [0, 3270]}
BODIES = {
    "appliance": {
        "payload": {
            "appliance": {
                "macAddress": MAC,
                "serialNumber": "SECRET-serial",
                "attributes": [
                    {"parName": "configSetup", "parValue": "05"},
                    {"parName": "zone1Type", "parValue": "1"},
                    {"parName": "zone2Type", "parValue": None},
                    {"parName": "userId", "parValue": "SECRET-user"},
                ],
            }
        }
    },
    "statistics": {
        "message": "Retrieve Statistics",
        "payload": {
            "applianceType": "AW",
            "packageId": "SECRET-1688",
            "updateId": 1688,
            "storageDate": "2026-11-03 14:00",
            "stats": {
                "heatHeatPumpEnergyConsumption": SERIES,
                "dhwHeatPumpHeatProduction": SERIES,
                "somethingNew": SERIES,
            },
            "smartgrid": {"data": [{"date": "2026-11-20", "consumption": 12}] * 4},
        },
    },
    "error_log": {
        "currentError": [
            {"errorCode": "E7", "title": "ATW.ERRORS.E7", "createdAt": "2026-12-01",
             "userId": "SECRET-user", "PK": "user#SECRET"}
        ],
        "errorLogs": {"records": [], "lastKey": "SECRET-key"},
        "macAddress": MAC,
    },
    "schedule": {
        "scheduling": [
            {
                "PK": f"SECRET#{MAC}",
                "SK": "SECRET-sk",
                "name": "SECRET winter",
                "active": True,
                "timezone": "SECRET/Zone",
                "period": {"startDate": "2026-12-01", "endDate": "2027-02-28"},
                "timeSlots": {"startTime": "06:00", "endTime": "08:30"},
                "command": {"machMode": "8", "tempSelZ1": "45", "note": "SECRET"},
                "intensity": {"zone1": "2", "zone2": ""},
            }
        ]
    },
    "zones": {
        "modules": {
            "favourite": {"success": True, "payload": {"name": "SECRET recipe"}},
            "airToWaterConfiguration": {
                "success": True,
                "payload": {
                    "data": {
                        "zone1": {
                            "id": 1,
                            "zoneName": "ATW.ZONES.NAME_PLACEHOLDER",
                            "rooms": [
                                {"id": 3, "roomName": "SECRET bedroom", "type": "4",
                                 "category": "SECRET own"},
                                {"id": 4, "roomName": "", "category": None},
                            ],
                            "owner": {"id": "SECRET-id", "title": "SECRET"},
                        }
                    }
                },
                "authInfo": {"cognitoTokenNew": "SECRET-token"},
            },
        }
    },
}


class _Response:
    def __init__(self, status, body, wait: float = 0.0) -> None:
        self.status = status
        self._body = body
        self._wait = wait

    async def json(self, content_type=None):
        if self._wait:
            await asyncio.sleep(self._wait)
        if isinstance(self._body, BaseException):
            raise self._body
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _name_of(url: str) -> str:
    return next(
        name
        for part, name in (
            ("retrieve-appliance", "appliance"), ("statistics", "statistics"),
            ("error-log", "error_log"), ("schedule", "schedule"),
            ("appliance-dashboard", "zones"),
        )
        if part in url
    )


class _Session:
    """The network: {read: status | exception | (status, body[, wait])} over BODIES."""

    def __init__(self, **answers) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, dict]] = []

    def _send(self, method, url, kwargs):
        self.calls.append((method, url, kwargs))
        name = _name_of(url)
        answer = self.answers.get(name, 200)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, int):
            answer = (answer, copy.deepcopy(BODIES[name]))
        return _Response(*answer)

    def get(self, url, **kwargs):
        return self._send("get", url, kwargs)

    def post(self, url, **kwargs):
        return self._send("post", url, kwargs)

    @property
    def sent(self) -> list[str]:
        return [_name_of(url) for _method, url, _kwargs in self.calls]


def _connection(session, *, country: object = " IT ") -> HonConnection:
    connection = HonConnection("someone@example.invalid", "pw", session=session)
    auth = FakeAuth()
    auth.cognito_token, auth.id_token = "COG", _jwt(country)
    connection._auth = auth
    return connection


def _read(session, *, connection=None, info: dict | None = None, **kwargs) -> dict:
    connection = connection or _connection(session, **kwargs)
    results: dict = {}
    appliance = _aw.appliance(info={**INFO, **(info or {})})
    asyncio.run(HonApi(connection).read_air_to_water(appliance, results))
    return results


class RequestsTest(unittest.TestCase):
    def test_five_requests_in_the_agreed_order(self) -> None:
        session = _Session()
        results = _read(session)
        self.assertEqual(
            [
                ("get", f"{BASE}commands/v1/retrieve-appliance/{MAC}"),
                ("get", f"{BASE}statistics/v1/retrieve"),
                ("get", f"{BASE}commands/v1/error-log/{MAC}"),
                ("get", f"{BASE}cron/v1/air-to-water/schedule/{MAC}"),
                ("post", f"{BASE}unified-api/v1/view/appliance-dashboard"),
            ],
            [(method, url) for method, url, _kwargs in session.calls],
        )
        self.assertEqual(
            {"applianceType": "AW", "macAddress": MAC}, session.calls[1][2]["params"]
        )
        self.assertEqual(list(reads.READS), list(results))
        self.assertEqual({"ok"}, {row["outcome"] for row in results.values()})
        for _method, _url, kwargs in session.calls:
            self.assertEqual("COG", kwargs["headers"]["cognito-token"])
            self.assertIs(False, kwargs["allow_redirects"])

    def test_the_dashboard_body_has_the_keys_of_the_app(self) -> None:
        session = _Session()
        _read(session)
        self.assertEqual(
            {
                "applianceType": "AW",
                "brand": "Haier",
                "connectivity": "wifi|ble",
                "macAddress": MAC,
                "series": "r290",
                "country": "IT",
                "deviceId": "addhon",
                "isDemoMode": False,
            },
            session.calls[-1][2]["json"],
        )
        session = _Session()
        _read(session, info={"exclusive": None, "seriesVersion": "2"})
        body = session.calls[-1][2]["json"]
        self.assertIsNone(body["exclusive"])
        self.assertEqual("2", body["seriesVersion"])

    def test_the_device_id_is_the_one_of_the_appliance_list_request(self) -> None:
        session = _Session()
        connection = HonConnection("a@b.invalid", "pw", session=session, mobile_id="phone")
        connection._auth = _connection(session)._auth
        _read(session, connection=connection)
        self.assertEqual("phone", session.calls[-1][2]["json"]["deviceId"])

    def test_without_a_country_the_post_does_not_go(self) -> None:
        for country in (None, "", "  ", 39):
            with self.subTest(country=country):
                session = _Session()
                results = _read(session, country=country)
                self.assertNotIn("zones", session.sent)
                self.assertEqual(
                    {"outcome": "not_run", "reason": "no_country_in_token"},
                    results["zones"],
                )
                self.assertEqual("ok", results["schedule"]["outcome"])

    def test_the_country_claim(self) -> None:
        self.assertEqual("IT", tokens.token_country(_jwt()))
        self.assertIsNone(tokens.token_country("not a token"))
        self.assertIsNone(tokens.token_country(""))


class NoRecoveryTest(unittest.TestCase):
    """A refusal is written down. It starts nothing and leaves nothing behind."""

    def _state(self, connection) -> dict:
        auth = connection._auth
        return {
            "refresh": auth.refresh_calls,
            "login": auth.authenticate_calls,
            "auth": id(auth),
            "tokens": (auth.cognito_token, auth.id_token, connection._refresh_token),
            "generation": connection.refresh_generation,
            "reauth_error": connection._reauth_error,
            "gates": copy.deepcopy(connection_mod._LOGIN_GATES),
        }

    def test_no_status_renews_signs_in_or_leaves_a_trace(self) -> None:
        for status in (302, 400, 401, 403, 404, 429, 500, 503):
            with self.subTest(status=status):
                session = _Session(**dict.fromkeys(reads.READS, status))
                connection = _connection(session)
                before = self._state(connection)
                results = _read(session, connection=connection)
                self.assertEqual(before, self._state(connection))
                self.assertEqual(
                    {"outcome": "refused", "status": status}, results["appliance"]
                )
                self.assertEqual(1 if status == 429 else 5, len(session.calls))

    def test_tokens_about_to_expire_are_sent_as_they_are(self) -> None:
        session = _Session()
        connection = _connection(session)
        connection._refresh_token = "RT"
        connection._auth.token_expires_soon = True
        connection._auth.token_is_expired = True
        before = self._state(connection)
        _read(session, connection=connection)
        self.assertEqual(before, self._state(connection))
        self.assertEqual(5, len(session.calls))

    def test_a_replacement_token_in_an_answer_is_not_adopted(self) -> None:
        body = {**BODIES["schedule"], "authInfo": {"cognitoTokenNew": "NEW"}}
        session = _Session(schedule=(200, body))
        connection = _connection(session)
        _read(session, connection=connection)
        self.assertEqual("COG", connection._auth.cognito_token)

    def test_without_tokens_nothing_is_sent(self) -> None:
        session = _Session()
        connection = _connection(session)
        connection._auth.cognito_token = ""
        results = _read(session, connection=connection)
        self.assertEqual([], session.calls)
        self.assertEqual(
            {"outcome": "not_run", "reason": "no_tokens"}, results["appliance"]
        )

    def test_tokens_lost_midway_are_not_sent_empty(self) -> None:
        # A sign-in started by a poll replaces the auth object with one without tokens.
        session = _Session()
        connection = _connection(session)
        send = session._send

        def _sign_in_starts(method, url, kwargs):
            response = send(method, url, kwargs)
            if _name_of(url) == "error_log":
                connection._auth.id_token = ""
            return response

        session._send = _sign_in_starts
        results = _read(session, connection=connection)
        self.assertEqual(["appliance", "statistics", "error_log"], session.sent)
        self.assertEqual("ok", results["error_log"]["outcome"])
        self.assertEqual({"outcome": "not_run", "reason": "no_tokens"}, results["zones"])

    def test_the_first_429_stops_the_series(self) -> None:
        session = _Session(error_log=429)
        results = _read(session)
        self.assertEqual(["appliance", "statistics", "error_log"], session.sent)
        self.assertEqual({"outcome": "refused", "status": 429}, results["error_log"])
        for name in ("schedule", "zones"):
            self.assertEqual(
                {"outcome": "not_run", "reason": "rate_limited"}, results[name]
            )
        self.assertEqual("ok", results["statistics"]["outcome"])


class OutcomesTest(unittest.TestCase):
    def test_one_failure_costs_that_read_alone(self) -> None:
        session = _Session(appliance=ConnectionResetError(f"to {MAC}"), schedule=500)
        results = _read(session)
        self.assertEqual(
            {
                "outcome": "transport_error",
                "status": None,
                "error": "ConnectionResetError",
            },
            results["appliance"],
        )
        self.assertEqual({"outcome": "refused", "status": 500}, results["schedule"])
        for name in ("statistics", "error_log", "zones"):
            self.assertEqual("ok", results[name]["outcome"])
        self.assertNotIn(MAC, json.dumps(results))

    def test_a_body_that_is_not_json(self) -> None:
        session = _Session(statistics=(200, json.JSONDecodeError("x", "<html>", 0)))
        self.assertEqual(
            {
                "outcome": "unexpected_shape",
                "status": 200,
                "at": "root",
                "found": {"type": "not_json"},
            },
            _read(session)["statistics"],
        )

    def test_another_form_names_the_keys_found(self) -> None:
        cases = (
            ("appliance", {"payload": {"other": 1}}, "payload", ["other"]),
            ("appliance", {"payload": {"appliance": {"id": 1}}}, "payload.appliance",
             ["id"]),
            ("statistics", {"payload": {}}, "payload", []),
            ("statistics", {"payload": {"payload": {"x": 1}}}, "payload.payload", ["x"]),
            ("statistics", {"message": "m"}, "root", ["message"]),
            ("error_log", {"payload": {"currentError": []}}, "root", ["payload"]),
            ("schedule", {"payload": {"scheduling": []}}, "root", ["payload"]),
            ("zones", {"modules": {"schedule": {}}}, "modules", ["schedule"]),
            ("zones", {"modules": {"airToWaterConfiguration": {"success": False}}},
             "modules.airToWaterConfiguration", ["success"]),
            ("schedule", {MAC: 1, "SECRET name": 2}, "root", ["***", "***"]),
        )
        for name, body, at, keys in cases:
            with self.subTest(name=name, body=body):
                row = _read(_Session(**{name: (200, body)}))[name]
                self.assertEqual("unexpected_shape", row["outcome"])
                self.assertEqual(200, row["status"])
                self.assertEqual(at, row["at"])
                self.assertEqual({"type": "object", "keys": keys}, row["found"])
                self.assertNotIn("data", row)

    def test_an_empty_or_odd_body_is_not_an_empty_answer(self) -> None:
        for body, found in (
            (None, {"type": "null"}),
            ([], {"type": "list", "len": 0}),
            ("text", {"type": "str", "len": 4}),
        ):
            for name in reads.READS:
                with self.subTest(name=name, body=body):
                    row = _read(_Session(**{name: (200, body)}))[name]
                    self.assertEqual("unexpected_shape", row["outcome"])
                    self.assertEqual(("root", found), (row["at"], row["found"]))

    def test_a_true_empty_answer_reads_as_empty(self) -> None:
        results = _read(
            _Session(
                error_log=(200, {"currentError": [], "errorLogs": None}),
                schedule=(200, {"scheduling": []}),
                appliance=(200, {"payload": {"appliance": {"attributes": []}}}),
                zones=(200, {"modules": {"airToWaterConfiguration":
                                         {"success": False, "payload": None}}}),
            )
        )
        self.assertEqual({"currentError": [], "errorLogs": None},
                         results["error_log"]["data"])
        self.assertEqual({"scheduling": []}, results["schedule"]["data"])
        self.assertEqual("empty", results["appliance"]["data"]["attributes"]["state"])
        self.assertEqual({"success": False, "payload": None}, results["zones"]["data"])
        self.assertEqual({"ok"}, {row["outcome"] for row in results.values()})

    def test_half_an_error_log_says_which_half_is_missing(self) -> None:
        row = _read(_Session(error_log=(200, {"errorLogs": {"records": []}})))["error_log"]
        self.assertEqual("ok", row["outcome"])
        self.assertEqual(["currentError"], row["missing"])

    def test_statistics_one_level_deeper(self) -> None:
        body = {"payload": {"payload": BODIES["statistics"]["payload"]}}
        row = _read(_Session(statistics=(200, body)))["statistics"]
        self.assertEqual(("ok", "payload.payload"), (row["outcome"], row["at"]))
        self.assertIn("stats", row["data"])


class TimesTest(unittest.TestCase):
    def test_a_slow_read_times_out_alone_and_keeps_its_status(self) -> None:
        session = _Session(statistics=(200, {}, 5))
        with mock.patch.object(budget, "AW_READ", 0.02):
            results = _read(session)
        self.assertEqual(
            {"outcome": "transport_error", "status": 200, "error": "timeout"},
            results["statistics"],
        )
        self.assertEqual("ok", results["zones"]["outcome"])

    def test_the_total_keeps_what_was_read_and_names_what_was_not(self) -> None:
        session = _Session(statistics=(200, {}, 5))
        with mock.patch.object(budget, "AW_READS", 0.05):
            results = _read(session)
        self.assertEqual("ok", results["appliance"]["outcome"])
        self.assertEqual("timeout", results["statistics"]["error"])
        for name in ("error_log", "schedule", "zones"):
            self.assertEqual(
                {"outcome": "not_run", "reason": "time_budget_spent"}, results[name]
            )

    def test_the_series_fits_its_cap_and_a_read_its_request(self) -> None:
        self.assertLess(budget.AW_READ, budget.TOTAL_TIMEOUT)
        self.assertLess(budget.AW_READ, budget.AW_READS)
        self.assertLess(budget.AW_READS, budget.AW_READS_CAP)

    def test_a_cancellation_propagates_and_leaves_the_partial_results(self) -> None:
        session = _Session(error_log=(200, {}, 5))
        connection = _connection(session)
        results: dict = {}

        async def _cut() -> None:
            task = asyncio.create_task(
                HonApi(connection).read_air_to_water(_aw.appliance(info=INFO), results)
            )
            while "error_log" not in session.sent:
                await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        app = _aw.appliance(info=INFO)
        with mock.patch.object(_aw, "appliance", return_value=app):
            asyncio.run(_cut())
        self.assertEqual("ok", results["statistics"]["outcome"])
        self.assertEqual("interrupted", results["error_log"]["error"])
        self.assertEqual({"outcome": "not_run", "reason": "not_reached"}, results["zones"])


class MaskTest(unittest.TestCase):
    def setUp(self) -> None:
        self.results = _read(_Session())

    def test_no_identity_leaves(self) -> None:
        text = json.dumps(self.results)
        self.assertNotIn("SECRET", text)
        self.assertNotIn(MAC, text)

    def test_the_appliance_attributes_follow_the_rule_of_the_list(self) -> None:
        self.assertEqual(
            {
                "configSetup": "05",
                "zone1Type": "1",
                "zone2Type": None,
                "userId": {"type": "str", "len": 11},
            },
            self.results["appliance"]["data"]["attributes"]["values"],
        )

    def test_the_statistics_series_are_whole(self) -> None:
        data = self.results["statistics"]["data"]
        self.assertEqual(SERIES, data["stats"]["heatHeatPumpEnergyConsumption"])
        self.assertEqual(SERIES, data["stats"]["dhwHeatPumpHeatProduction"])
        # A series the app does not name keeps its name and form.
        numbers = {"type": "list", "len": 2, "first": {"type": "int", "len": 1}}
        self.assertEqual(numbers, data["stats"]["somethingNew"]["H"])
        self.assertEqual(
            {"type": "str", "len": 11}, data["packageId"]
        )
        self.assertEqual({"type": "int", "len": 4}, data["updateId"])
        self.assertEqual(4, data["smartgrid"]["data"]["len"])

    def test_the_storage_date_shows_only_as_a_date(self) -> None:
        for value, shown in (
            ("2026-11-03 14:00", True), ("2026-11-03", True), ("2026-11-03T14:00:05", True),
            ("2026-11-03T14:00:05.123Z", True), ("2026-11-03T14:00:05+01:00", True),
            ("", True), (None, True), ("Anna 2026-11-03", False), ("SECRET", False),
            ("2026-11-03 Anna", False), (1796473915989, False), ("aabbccddeeff", False),
        ):
            with self.subTest(value=value):
                body = {"payload": {"stats": {}, "storageDate": value}}
                row = _read(_Session(statistics=(200, body)))["statistics"]
                self.assertEqual(shown, row["data"]["storageDate"] == value)

    def test_the_error_log(self) -> None:
        data = self.results["error_log"]["data"]
        self.assertEqual(
            {
                "errorCode": "E7",
                "title": "ATW.ERRORS.E7",
                "createdAt": "2026-12-01",
                "userId": {"type": "str", "len": 11},
                "PK": {"type": "str", "len": 11},
            },
            data["currentError"][0],
        )
        self.assertEqual([], data["errorLogs"]["records"])

    def test_the_schedule(self) -> None:
        row = self.results["schedule"]["data"]["scheduling"][0]
        self.assertEqual(
            {
                "active": True,
                "period": {"startDate": "2026-12-01", "endDate": "2027-02-28"},
                "timeSlots": {"startTime": "06:00", "endTime": "08:30"},
                "intensity": {"zone1": "2", "zone2": ""},
                "name": {"type": "str", "len": 13},
                "timezone": {"type": "str", "len": 11},
                "command": {
                    "machMode": "8",
                    "tempSelZ1": "45",
                    "***": {"type": "str", "len": 6},
                },
            },
            {name: value for name, value in row.items() if name not in ("PK", "SK")},
        )

    def test_a_schedule_says_which_rooms_it_drives(self) -> None:
        # The form the app saves (`getPayload`): `zones` is a list of one object, its
        # keys the zones, each with the rooms chosen.
        row = {
            "name": "Inverno",
            "days": [{"day": "Monday", "timeSlots": [
                {"startTime": "06:00", "endTime": "14:00", "temperature": 18}]}],
            "active": True,
            "zones": [
                {
                    "zone1": {
                        "id": 1,
                        "zoneName": "Piano terra",
                        "rooms": [
                            {"id": 3, "roomName": "SalottoAnna",
                             "category": "ATW.ROOMS.CATEGORY.X"},
                            {"roomId": "4", "zoneId": 1, "roomName": "",
                             "category": "Taverna"},
                        ],
                    },
                    "zone2": {"id": 2, "rooms": [{"id": "0011q00000xXxXxXAA"}]},
                    "Mansarda": {"id": 3},
                }
            ],
            "timezone": "Europe/Rome",
            "isWaterTank": False,
        }
        body = {"scheduling": [row]}
        out = _read(_Session(schedule=(200, body)))["schedule"]["data"]["scheduling"][0]
        self.assertEqual(
            {
                "name": {"type": "str", "len": 7},
                "days": row["days"],
                "active": True,
                "zones": [
                    {
                        "zone1": {
                            "id": 1,
                            "zoneName": {"type": "str", "len": 11},
                            "rooms": [
                                {"id": 3, "roomName": {"type": "str", "len": 11},
                                 "category": "ATW.ROOMS.CATEGORY.X"},
                                {"roomId": "4", "zoneId": 1, "roomName": "",
                                 "category": {"type": "str", "len": 7}},
                            ],
                        },
                        "zone2": {"id": 2, "rooms": [{"id": {"type": "str", "len": 18}}]},
                        "***": {"id": {"type": "int", "len": 1}},
                    }
                ],
                "timezone": {"type": "str", "len": 11},
                "isWaterTank": False,
            },
            out,
        )

    def test_the_zones(self) -> None:
        zones = self.results["zones"]
        self.assertEqual(["airToWaterConfiguration", "favourite"], zones["modules"])
        self.assertEqual({"success", "payload"}, set(zones["data"]))
        zone = zones["data"]["payload"]["data"]["zone1"]
        self.assertEqual((1, "ATW.ZONES.NAME_PLACEHOLDER"), (zone["id"], zone["zoneName"]))
        self.assertEqual(
            [
                {"id": 3, "roomName": {"type": "str", "len": 14}, "type": "4",
                 "category": {"type": "str", "len": 10}},
                {"id": 4, "roomName": "", "category": None},
            ],
            zone["rooms"],
        )
        # Under a key nobody listed, even a listed name shows no value.
        self.assertEqual({"type": "str", "len": 9}, zone["***"]["id"])

    def test_a_container_keyed_by_a_typed_name_hides_it(self) -> None:
        room = {"id": 3, "type": "4"}
        zones = {
            "payload": {
                "data": {
                    "zone1": {"id": 1, "rooms": {"SalottoAnna": room, "Bagno": room}},
                    "Cucina": {"id": 2},
                    "zones": {"Mansarda": 1},
                }
            }
        }
        masked = {"id": {"type": "int", "len": 1}, "type": {"type": "str", "len": 1}}
        self.assertEqual(
            {
                "zone1": {"id": 1, "rooms": {"***": masked, "*** 2": masked}},
                "***": {"id": {"type": "int", "len": 1}},
                "zones": {"***": {"type": "int", "len": 1}},
            },
            forms.reduced(zones, forms.ZONE_KEYS)["payload"]["data"],
        )
        schedule = forms.reduced(
            {"scheduling": {"Inverno": {"active": True, "Anna": 1}}}, forms.SCHEDULE_KEYS
        )
        self.assertEqual(
            {"***": {"active": {"type": "bool"}, "***": {"type": "int", "len": 1}}},
            schedule["scheduling"],
        )

    def test_a_name_that_is_no_field_name_is_hidden_in_every_answer(self) -> None:
        numbers = {"H": [1]}
        body = {"payload": {"stats": {"Mia Casa": numbers, "room12345": numbers,
                                      "newSeries": numbers}}}
        row = _read(_Session(statistics=(200, body)))["statistics"]
        self.assertEqual({"***", "*** 2", "newSeries"}, set(row["data"]["stats"]))
        body = {"currentError": [{"errorCode": "E7", "Anna Rossi": 1}]}
        row = _read(_Session(error_log=(200, body)))["error_log"]
        self.assertEqual({"errorCode", "***"}, set(row["data"]["currentError"][0]))

    def test_an_id_shows_only_as_a_short_number_or_a_zone(self) -> None:
        for name in ("id", "zoneId", "roomId", "idZone"):
            for value, shown in (
                (1, True), ("16", True), ("zone1", True), (None, True), ("", True),
                ("0011q00000xXxXxXAA", False), ("Cucina", False), (1234567, False),
                (True, False), ("zoneAnna", False), ("12345", False),
            ):
                with self.subTest(name=name, value=value):
                    out = forms.reduced({"data": {name: value}}, forms.ZONE_KEYS)
                    self.assertEqual(shown, out["data"][name] == value)
        rows = {"scheduling": [{"thermostatList": [1, "2", "SalottoAnna"]}]}
        self.assertEqual(
            [1, "2", {"type": "str", "len": 11}],
            forms.reduced(rows, forms.SCHEDULE_KEYS)["scheduling"][0]["thermostatList"],
        )

    def test_a_zone_type_shows_only_as_a_number_or_a_key_of_the_app(self) -> None:
        for value, shown in (("4", True), (2, True), ("ATW.ROOMS.CATEGORY.X", True),
                             ("Cucina", False), ("0011q00000xXxXxXAA", False)):
            with self.subTest(value=value):
                out = forms.reduced({"data": {"type": value}}, forms.ZONE_KEYS)
                self.assertEqual(shown, out["data"]["type"] == value)

    def test_an_error_shows_a_short_code_and_a_translation_key(self) -> None:
        cases = (
            ("errorCode", "E7", True), ("errorCode", "00", True), ("errorCode", 12, True),
            ("errorCode", "0011q00000xXxXxXAA", False), ("errorCode", "E 7", False),
            ("title", "ATW.ERRORS.E7", True), ("title", "Anna Rossi", False),
            ("title", "Anna", False), ("titleKey", "ROBOT_CMD&CTRL.ERRORS.E1", True),
            ("titleKey", "0011q00000xXxXxXAA", False), ("title", "", True),
        )
        for name, value, shown in cases:
            with self.subTest(name=name, value=value):
                body = {"currentError": [{name: value}]}
                row = _read(_Session(error_log=(200, body)))["error_log"]
                self.assertEqual(shown, row["data"]["currentError"][0][name] == value)

    def test_eight_levels_are_walked_and_the_ninth_is_not(self) -> None:
        nested: object = {"id": 1}
        for _level in range(8):
            nested = {"data": nested}
        out = forms.reduced(nested, forms.ZONE_KEYS)
        for _level in range(8):
            self.assertEqual({"data"}, set(out))
            out = out["data"]
        self.assertEqual({"type": "object", "len": 1}, out)

    def test_only_the_apps_own_keys_pass_as_a_name(self) -> None:
        keys = forms.ZONE_KEYS
        for name, shown in (
            ("ATW.ZONES.NAME_PLACEHOLDER", True), ("ATW.ROOMS.CATEGORY.X", True),
            ("ATW.ROOMS.CATEGORY_PLACEHOLDER", True),
            ("ATW. my room", False), ("atw.zones.x", False), ("ATW", False),
            ("ATW.JOHN.SMITH", False), ("ATW.ZONES.JOHN", False),
            ("Kitchen", False),
        ):
            with self.subTest(name=name):
                out = forms.reduced({"zoneName": name}, keys)["zoneName"]
                self.assertEqual(shown, out == name)

    def test_long_lists_are_cut_and_say_so(self) -> None:
        out = forms.reduced({"scheduling": [{"active": True}] * 70}, forms.SCHEDULE_KEYS)
        self.assertEqual(61, len(out["scheduling"]))
        self.assertEqual({"omitted_items": 10}, out["scheduling"][-1])


class _Loop:
    """`HonClient._run_on_hon_loop`, without its thread."""

    def __init__(self, fail: BaseException | None = None) -> None:
        self.caps: list = []
        self.fail = fail

    def __call__(self, coro, timeout=None):
        self.caps.append(timeout)
        result = asyncio.run(coro)
        if self.fail is not None:
            raise self.fail
        return result


class ClientTest(unittest.TestCase):
    def _client(self, api, loop) -> HonClient:
        client = HonClient.__new__(HonClient)
        client._hon_instance = types.SimpleNamespace(_api=api)
        client._run_on_hon_loop = loop
        return client

    def test_the_series_runs_under_its_own_cap(self) -> None:
        loop = _Loop()
        client = self._client(HonApi(_connection(_Session())), loop)
        results = client.read_air_to_water_sync(_aw.appliance(info=INFO))
        self.assertEqual([budget.AW_READS_CAP], loop.caps)
        self.assertEqual("ok", results["zones"]["outcome"])

    def test_an_expired_watchdog_keeps_what_was_read(self) -> None:
        class _Api:
            async def read_air_to_water(self, appliance, results):
                results["appliance"] = {"outcome": "ok", "status": 200}

        client = self._client(_Api(), _Loop(TimeoutError()))
        results = client.read_air_to_water_sync(object())
        self.assertEqual("ok", results["appliance"]["outcome"])
        self.assertEqual("not_reached", results["zones"]["reason"])

    def test_without_a_session_every_read_says_so(self) -> None:
        client = self._client(None, _Loop())
        self.assertEqual(
            reads.all_not_run("no_session"), client.read_air_to_water_sync(object())
        )


class _Hass:
    def __init__(self, client, data: dict) -> None:
        coordinator = types.SimpleNamespace(data=data)
        self.data = {
            const.DOMAIN: {"entry-1": {"client": client, "coordinator": coordinator}}
        }

    async def async_add_executor_job(self, target, *args):
        return target(*args)


class _DumpClient:
    def __init__(self, answer=None, error: Exception | None = None, catalog=None) -> None:
        self.asked: list = []
        self.catalogs = 0
        self._answer = answer
        self._error = error
        self._catalog = catalog

    def read_air_to_water_sync(self, appliance):
        self.asked.append(appliance)
        if self._error is not None:
            raise self._error
        return self._answer

    def command_catalog_payload(self, appliance):
        self.catalogs += 1
        if self._error is not None:
            raise self._error
        return copy.deepcopy(self._catalog)


def _entry():
    return types.SimpleNamespace(entry_id="entry-1", title="t", data={}, options={})


def _dump(client, data: dict) -> list[dict]:
    result = asyncio.run(
        diagnostics.async_get_config_entry_diagnostics(_Hass(client, data), _entry())
    )
    json.dumps(result)
    return result["appliances"]


def _device_dump(client, data: dict, appliance_id: str) -> dict:
    device = types.SimpleNamespace(identifiers={(const.DOMAIN, appliance_id)})
    result = asyncio.run(
        diagnostics.async_get_device_diagnostics(_Hass(client, data), _entry(), device)
    )
    return result["appliance"]


class DumpTest(unittest.TestCase):
    def test_both_downloads_carry_the_reads(self) -> None:
        app = _aw.appliance(info=INFO)
        data = _aw.snapshot(app)
        results = _read(_Session())
        for take in (
            lambda client: _dump(client, data)[0],
            lambda client: _device_dump(client, data, app.unique_id),
        ):
            client = _DumpClient(results)
            block = take(client)
            self.assertEqual([app], client.asked)
            section = block["air_to_water"]
            self.assertEqual(set(reads.READS), set(section["reads"]))
            self.assertEqual("ok", section["reads"]["statistics"]["outcome"])
            row = section["reads"]["schedule"]["data"]["scheduling"][0]
            self.assertEqual(("***", "***"), (row["PK"], row["SK"]))
            self.assertNotIn("SECRET", json.dumps(block))
            self.assertNotIn(MAC, json.dumps(block))

    def test_no_other_type_asks_anything(self) -> None:
        kinds = {v for k, v in vars(const).items()
                 if k.startswith("APPLIANCE_") and isinstance(v, str)} - {"AW"}
        self.assertGreater(len(kinds), 15)
        for kind in sorted(kinds) + ["", None, "aw", "ZZ"]:
            with self.subTest(type=kind):
                data = {"id": {**next(iter(_aw.snapshot(_aw.appliance()).values())),
                               "type": kind}}
                client = _DumpClient({})
                self.assertNotIn("air_to_water", _dump(client, data)[0])
                self.assertNotIn("air_to_water", _device_dump(client, data, "id"))
                self.assertEqual(([], 0), (client.asked, client.catalogs))

    def test_the_zones_of_one_unit_are_read_once(self) -> None:
        data: dict = {}
        for zone in (1, 2, 0):
            data.update(_aw.snapshot(_aw.appliance(info=INFO, zone=zone)))
        self.assertEqual(3, len(data))
        client = _DumpClient(_read(_Session()))
        blocks = _dump(client, data)
        self.assertEqual(1, len(client.asked))
        self.assertEqual(
            ["ok", "not_run", "not_run"],
            [b["air_to_water"]["reads"]["zones"]["outcome"] for b in blocks],
        )
        self.assertEqual(
            "read_for_another_zone", blocks[1]["air_to_water"]["reads"]["zones"]["reason"]
        )

    def test_the_file_comes_out_whatever_the_client_does(self) -> None:
        data = _aw.snapshot(_aw.appliance())
        for client, reason in (
            (None, "no_session"),
            (types.SimpleNamespace(), "client_error"),
            (_DumpClient(error=RuntimeError("x")), "client_error"),
        ):
            with self.subTest(client=client):
                section = _dump(client, data)[0]["air_to_water"]
                self.assertEqual(reads.all_not_run(reason), section["reads"])

    def test_the_setup_attributes_say_where_they_were_found(self) -> None:
        listed = [{"parName": "configSetup", "parValue": "05"},
                  {"parName": "dhwType", "parValue": ""}]
        data = _aw.snapshot(_aw.appliance(info={"attributes": listed}))
        found = _dump(_DumpClient(_read(_Session())), data)[0]["air_to_water"]
        self.assertEqual(
            {
                "configSetup": {"appliance_list": "present", "retrieve_appliance": "present"},
                "zone1Type": {"appliance_list": "absent", "retrieve_appliance": "present"},
                "zone2Type": {"appliance_list": "absent", "retrieve_appliance": "null"},
                "dhwType": {"appliance_list": "empty", "retrieve_appliance": "absent"},
            },
            found["setup_attributes"],
        )

    def test_a_read_without_an_answer_never_says_absent(self) -> None:
        data = _aw.snapshot(_aw.appliance())
        for answer, word in (
            (403, "not_read"),
            (TimeoutError(), "not_read"),
            ((200, {"payload": {}}), "unexpected_shape"),
        ):
            with self.subTest(answer=answer):
                results = _read(_Session(appliance=answer))
                found = _dump(_DumpClient(results), data)[0]["air_to_water"]
                self.assertEqual(
                    {word},
                    {row["retrieve_appliance"] for row in found["setup_attributes"].values()},
                )


class RawFormTest(unittest.TestCase):
    """The catalog as the cloud sent it, and the shadow values the engine respells."""

    def _held(self, **kwargs):
        """An appliance whose catalog was loaded into a client's repository."""
        repository = CommandCatalogRepository(None, "en")
        app = _aw.appliance(info=INFO, repository=repository, **kwargs)
        client = HonClient.__new__(HonClient)
        client._command_catalog_repository = repository
        client._run_on_hon_loop = _Loop()
        return app, client

    def test_the_client_hands_over_the_catalog_it_holds(self) -> None:
        app, client = self._held()
        payload = client.command_catalog_payload(app)
        self.assertEqual(_aw.FIXTURE["commands"], payload)
        self.assertEqual([budget.CLOSE], client._run_on_hon_loop.caps)
        payload.clear()
        self.assertEqual(_aw.FIXTURE["commands"], client.command_catalog_payload(app))

    def test_an_appliance_with_no_catalog_gives_none(self) -> None:
        _app, client = self._held()
        other = _aw.appliance(info={**INFO, "macAddress": "00-11-22-33-44-55"})
        self.assertIsNone(client.command_catalog_payload(other))

    def test_the_file_shows_the_rules_of_every_programme(self) -> None:
        app = _aw.appliance(info=INFO)
        catalog = copy.deepcopy(_aw.FIXTURE["commands"])
        catalog["applianceModel"] = {"code": "SECRET-code", "id": 16600}
        catalog["userId"] = "SECRET-user"
        client = _DumpClient(_read(_Session()), catalog=catalog)
        block = _dump(client, _aw.snapshot(app))[0]
        section = block["air_to_water"]["raw_command_catalog"]
        self.assertEqual("available", section["state"])
        self.assertEqual({"code": "***", "id": 16600}, section["catalog"].pop("applianceModel"))
        self.assertEqual({"type": "str", "len": 11}, section["catalog"].pop("userId"))
        self.assertEqual(_aw.FIXTURE["commands"], section["catalog"])
        self.assertNotIn(MAC, json.dumps(block))

    def test_no_catalog_is_said(self) -> None:
        data = _aw.snapshot(_aw.appliance())
        for client in (None, _DumpClient(_read(_Session())),
                       _DumpClient(error=RuntimeError("x"))):
            with self.subTest(client=client):
                section = _dump(client, data)[0]["air_to_water"]
                self.assertEqual({"state": "not_available"}, section["raw_command_catalog"])

    def test_a_failed_catalog_does_not_cost_the_reads(self) -> None:
        client = _DumpClient(_read(_Session()))
        client.command_catalog_payload = mock.Mock(side_effect=RuntimeError("x"))
        section = _dump(client, _aw.snapshot(_aw.appliance()))[0]["air_to_water"]
        self.assertEqual("ok", section["reads"]["zones"]["outcome"])
        self.assertEqual({"state": "not_available"}, section["raw_command_catalog"])

    def test_the_catalog_of_one_unit_is_printed_once(self) -> None:
        data: dict = {}
        for zone in (1, 2):
            data.update(_aw.snapshot(_aw.appliance(info=INFO, zone=zone)))
        client = _DumpClient(_read(_Session()), catalog={"settings": {}})
        blocks = _dump(client, data)
        self.assertEqual(
            ["available", "shown_for_another_zone"],
            [b["air_to_water"]["raw_command_catalog"]["state"] for b in blocks],
        )
        self.assertEqual(1, client.catalogs)

    def _raw(self, shadow: dict) -> dict:
        block = _dump(None, _aw.snapshot(_aw.appliance(shadow)))[0]
        return block["air_to_water"]["raw_shadow_values"]

    def test_only_the_values_the_dump_respells_are_repeated(self) -> None:
        self.assertEqual({}, self._raw({}))
        self.assertEqual({"errors": "00"}, self._raw({"errors": "00"}))
        self.assertEqual(
            {"tempZ1": "26,5", "machMode": "02", "tempDhw": "38.50"},
            self._raw({"tempZ1": "26,5", "machMode": "02", "tempDhw": "38.50",
                       "tempOutdoor": "-6.0", "workingMode": "2", "endTimeEcoMode": "07:00"}),
        )

    def test_a_mac_in_a_raw_value_is_hidden(self) -> None:
        self.assertEqual(
            {"sgType": "***", "errors": "00"},
            self._raw({"sgType": "001122334455", "errors": "00"}),
        )

    def test_a_null_shows_as_a_null(self) -> None:
        app = _aw.appliance()
        app.attributes["parameters"]["tempDhw"].update({"parNewVal": None})
        block = _dump(None, _aw.snapshot(app))[0]
        self.assertEqual({"tempDhw": None}, block["air_to_water"]["raw_shadow_values"])

    def test_no_other_type_carries_the_raw_form(self) -> None:
        entry = next(iter(_aw.snapshot(_aw.appliance({"errors": "00"})).values()))
        text = json.dumps(_dump(_DumpClient({}), {"id": {**entry, "type": "HW"}}))
        self.assertNotIn("raw_shadow_values", text)
        self.assertNotIn("raw_command_catalog", text)


if __name__ == "__main__":
    unittest.main()
