# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The `errors` register decoded as the hOn app's `errorBitmask` decodes it.

Every dump we hold reads 0 there, so these are synthetic values. The expected results
were produced by running a line-by-line JS transcription of `errorBitmask`
(apk2 decomp.txt @1551402-1551498) over the same inputs.
"""
from __future__ import annotations

import unittest

# Installs the Home Assistant stubs the integration package needs at import.
from tests.test_sensor_per_type import FakeCoordinator, FakeEntry, FakeHass

from custom_components.addhon.appliance_errors import (
    decode_errors,
    error_codes,
    error_state,
    is_no_error,
    troubleshooting_params,
    troubleshooting_text,
)

# raw -> (state the app keeps, every code)
_APP_CASES = {
    "04": ("04", ["04"]),
    "4": ("04", ["04"]),
    "10": ("10", ["10"]),
    "80": ("80", ["80"]),
    "8": ("08", ["08"]),
    "03": ("01", ["01", "02"]),
    "0C": ("04", ["04", "08"]),
    "A": ("02", ["02", "08"]),
    "ff": ("01", ["01", "02", "04", "08", "10", "20", "40", "80"]),
    "100": ("100", ["100"]),
    "101": ("01", ["01", "100"]),
    "-3": ("01", ["01", "02"]),
    "1g": ("1g", ["1g"]),
    "xyz": ("xyz", []),
    "0x3": ("x3", []),
}


class DecodeErrorsTest(unittest.TestCase):
    def test_matches_the_app(self) -> None:
        for raw, expected in _APP_CASES.items():
            with self.subTest(raw=raw):
                self.assertEqual(decode_errors(raw), expected)

    def test_zero_is_padded_like_the_app(self) -> None:
        for raw in ("0", "00", "0000"):
            with self.subTest(raw=raw):
                self.assertEqual(decode_errors(raw), ("00", []))

    def test_values_the_app_does_not_decode_come_back_untouched(self) -> None:
        for raw in (None, "", 4, 0):
            with self.subTest(raw=raw):
                self.assertEqual(decode_errors(raw), (raw, []))


class ErrorStateTest(unittest.TestCase):
    def test_no_fault_keeps_its_spelling(self) -> None:
        for raw in ("0", "00", "0000"):
            with self.subTest(raw=raw):
                self.assertTrue(is_no_error(raw))
                self.assertEqual(error_state(raw), raw)
                self.assertEqual(error_codes(raw), [])

    def test_a_fault_shows_the_app_code(self) -> None:
        self.assertEqual(error_state("03"), "01")
        self.assertEqual(error_codes("03"), ["01", "02"])
        self.assertEqual(error_state("4"), "04")
        self.assertEqual(error_codes("4"), ["04"])

    def test_missing_and_non_string_values(self) -> None:
        self.assertIsNone(error_state(None))
        self.assertTrue(is_no_error(None))
        self.assertEqual(error_state(0), "0")
        self.assertTrue(is_no_error(0))
        self.assertEqual(error_state(4), "4")
        self.assertFalse(is_no_error(4))
        self.assertEqual(error_codes(4), [])


class ErrorsSensorTest(unittest.IsolatedAsyncioTestCase):
    """The table wiring: WM/WD/TD decode, the Laundry Centre rows stay raw."""

    async def _entities(self, app_type: str, attributes: dict) -> dict:
        from custom_components.addhon import sensor
        from custom_components.addhon.const import DOMAIN

        uid = f"{app_type.lower()}-1"
        data = {
            uid: {
                "type": app_type,
                "name": app_type,
                "attributes": attributes,
                "settings": {},
            }
        }
        coordinator = FakeCoordinator(data)
        hass = FakeHass({DOMAIN: {"entry-1": {"coordinator": coordinator}}})
        added: list = []
        await sensor.async_setup_entry(hass, FakeEntry(), added.extend)
        return {e._attr_unique_id: e for e in added}

    async def test_washer_dryer_and_dryer_decode(self) -> None:
        from custom_components.addhon.sensor import HonErrorsSensor

        for app_type in ("WM", "WD", "TD"):
            with self.subTest(app_type=app_type):
                entities = await self._entities(app_type, {"errors": "0C"})
                entity = entities[f"{app_type.lower()}-1_errors"]
                self.assertIsInstance(entity, HonErrorsSensor)
                self.assertEqual(entity.native_value, "04")
                self.assertEqual(entity.extra_state_attributes["codes"], ["04", "08"])

    async def test_no_fault_is_unchanged(self) -> None:
        entities = await self._entities("WM", {"errors": "0"})
        entity = entities["wm-1_errors"]
        self.assertEqual(entity.native_value, "0")
        self.assertEqual(entity.extra_state_attributes["codes"], [])

    async def test_laundry_centre_rows_stay_raw(self) -> None:
        from custom_components.addhon.sensor import HonErrorsSensor

        entities = await self._entities("LC", {"WMerrors": "0C", "TDerrors": "03"})
        rows = [e for uid, e in entities.items() if uid and uid.endswith("_errors")]
        self.assertEqual(len(rows), 2)
        for entity in rows:
            self.assertNotIsInstance(entity, HonErrorsSensor)
        self.assertEqual(sorted(e.native_value for e in rows), ["03", "0C"])



class _Appliance:
    """The three things the parameter builder reads off a HonAppliance."""

    def __init__(self, appliance_type: str, info: dict, model: dict | None = None) -> None:
        self.appliance_type = appliance_type
        self.info = {"applianceTypeName": appliance_type, **info}
        self.model_attributes = model or {}


class TroubleshootingParamsTest(unittest.TestCase):
    def test_washer_on_hqd(self) -> None:
        appliance = _Appliance(
            "WM",
            {"brand": "haier", "series": "939", "modelName": "HW80-B14939"},
            {"platform": "HQD"},
        )
        self.assertEqual(
            troubleshooting_params(appliance, "04", "it"),
            {
                "applianceType": "WM",
                "brand": "haier",
                "applianceModel": "HW80-B14939",
                "lang": "it",
                "errorCode": "04",
                "dryingTechnology": "[null]",
                "platform": "hqd",
            },
        )

    def test_brand_rule(self) -> None:
        cases = [
            # The dryer off the HQD platform and the air conditioner ask for 'all'.
            (_Appliance("TD", {"brand": "candy"}, {"platform": "CHG"}), "all"),
            (_Appliance("TD", {"brand": "candy"}), "all"),
            (_Appliance("AC", {"brand": "haier"}), "all"),
            # The h-wash700Pro series is asked for as 'haier' whatever its brand.
            (_Appliance("WM", {"brand": "hoover", "series": "h-wash700Pro"}), "haier"),
            (
                _Appliance("TD", {"brand": "hoover", "series": "h-wash700Pro"}, {"platform": "HQD"}),
                "haier",
            ),
            # Otherwise the appliance's own brand, as the appliance list spells it.
            (_Appliance("TD", {"brand": "candy"}, {"platform": "HQD"}), "candy"),
            (_Appliance("WD", {"brand": "hoover"}), "hoover"),
        ]
        for appliance, brand in cases:
            with self.subTest(info=appliance.info, model=appliance.model_attributes):
                self.assertEqual(troubleshooting_params(appliance, "04", "en")["brand"], brand)

    def test_dryer_tank_and_drying_technology(self) -> None:
        appliance = _Appliance(
            "TD",
            {"brand": "haier", "modelName": "HD90-A3959"},
            {"platform": "CHG", "tankPosition": "tray", "structure": "heatpump"},
        )
        params = troubleshooting_params(appliance, "04", "de")
        self.assertEqual(params["tankType"], "tray")
        self.assertEqual(params["dryingTechnology"], '["heatpump"]')
        self.assertEqual(params["applianceModel"], "HD90-A3959")

    def test_dryer_e07_on_the_filter_led_models(self) -> None:
        def dryer(fw: str, label: str) -> _Appliance:
            return _Appliance(
                "TD",
                {"modelName": "ROE", "fwVersion": fw},
                {"option": "filterLED|x", "fwLabel": label},
            )

        model = lambda appliance, code, shadow=None: troubleshooting_params(  # noqa: E731
            appliance, code, "en", shadow
        )["applianceModel"]
        self.assertEqual(model(dryer("3.1.0", "sdui"), "07"), "eolo-new-fw-blinking-led")
        self.assertEqual(model(dryer("3.0.0", "sdui"), "07"), "eolo-new-fw-fixed-led")
        self.assertEqual(
            model(dryer("2.0.0", "x"), "07", {"dryFilterStatus": "2"}),
            "eolo-new-fw-blinking-led",
        )
        self.assertEqual(model(dryer("bad", "sdui"), "07"), "eolo-new-fw-fixed-led")
        # Another code, or no filter LED: the model name.
        self.assertEqual(model(dryer("3.1.0", "sdui"), "04"), "ROE")
        plain = _Appliance("TD", {"modelName": "ROE", "fwVersion": "3.1.0"})
        self.assertEqual(model(plain, "07"), "ROE")


class TroubleshootingTextTest(unittest.TestCase):
    def test_title_and_steps(self) -> None:
        payload = {"title": "Drain blocked", "steps": [{"title": "Clean the filter"}], "x": 1}
        self.assertEqual(
            troubleshooting_text(payload),
            {"title": "Drain blocked", "steps": [{"title": "Clean the filter"}]},
        )

    def test_nothing_to_show(self) -> None:
        for payload in ({}, None, [], {"title": "", "steps": []}, {"title": 3}):
            with self.subTest(payload=payload):
                self.assertIsNone(troubleshooting_text(payload))


class _Response:
    def __init__(self, body) -> None:
        self._body = body

    async def json(self, content_type=None):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> bool:
        return False


class _Connection:
    def __init__(self, body) -> None:
        self.body = body
        self.calls: list = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _Response(self.body)


class LoadTroubleshootingTest(unittest.IsolatedAsyncioTestCase):
    async def test_endpoint_and_payload(self) -> None:
        from custom_components.addhon.client.transport.api import HonApi

        connection = _Connection({"payload": {"title": "T", "steps": []}})
        api = HonApi(connection)
        params = {"applianceType": "WM", "errorCode": "04"}
        self.assertEqual(await api.load_troubleshooting(params), {"title": "T", "steps": []})
        self.assertEqual(
            connection.calls,
            [("https://api-iot.he.services/config/v1/troubleshooting", {"params": params})],
        )

    async def test_no_payload(self) -> None:
        from custom_components.addhon.client.transport.api import HonApi

        for body in ({}, {"payload": None}, [], None):
            with self.subTest(body=body):
                self.assertEqual(await HonApi(_Connection(body)).load_troubleshooting({}), {})


class _Config:
    language = "it-IT"


class _Hass:
    def __init__(self) -> None:
        self.config = _Config()
        self.tasks: list = []

    def async_create_background_task(self, coro, name=None):
        self.tasks.append(coro)

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)

    async def run_tasks(self) -> None:
        while self.tasks:
            await self.tasks.pop(0)


class _Client:
    def __init__(self, answer) -> None:
        self.answer = answer
        self.calls: list = []

    def troubleshooting_sync(self, params):
        self.calls.append(params)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class ErrorsSensorTroubleshootingTest(unittest.IsolatedAsyncioTestCase):
    def _sensor(self, answer):
        from custom_components.addhon.sensor import _ERRORS, HonErrorsSensor

        hass = _Hass()
        client = _Client(answer)
        coordinator = FakeCoordinator(
            {
                "wm-1": {
                    "type": "WM",
                    "name": "WM",
                    "attributes": {"errors": "0"},
                    "appliance": _Appliance("WM", {"brand": "haier", "modelName": "HW80"}),
                }
            }
        )
        coordinator.hass = hass
        coordinator.hon_client = client
        sensor = HonErrorsSensor(coordinator, "wm-1", _ERRORS)
        sensor.hass = hass
        return sensor, coordinator, hass, client

    def _set(self, coordinator, sensor, raw) -> None:
        coordinator.data["wm-1"]["attributes"]["errors"] = raw
        sensor._handle_coordinator_update()

    async def test_asked_once_per_new_fault_and_cached(self) -> None:
        answer = {"title": "Drain blocked", "steps": [{"title": "Clean the filter"}]}
        sensor, coordinator, hass, client = self._sensor(answer)
        # No fault: nothing asked, however many polls.
        self._set(coordinator, sensor, "0")
        self._set(coordinator, sensor, "00")
        self.assertEqual(hass.tasks, [])
        # A fault: asked once, in the background, with the decoded code and HA's language.
        self._set(coordinator, sensor, "0C")
        self.assertEqual(sensor.extra_state_attributes, {"codes": ["04", "08"]})
        await hass.run_tasks()
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0]["errorCode"], "04")
        self.assertEqual(client.calls[0]["lang"], "it")
        self.assertEqual(
            sensor.extra_state_attributes,
            {"codes": ["04", "08"], **answer},
        )
        # The same fault on the next polls: not asked again.
        self._set(coordinator, sensor, "0C")
        self._set(coordinator, sensor, "04")
        self.assertEqual(hass.tasks, [])
        # Cleared, then back: served from the cache.
        self._set(coordinator, sensor, "0")
        self.assertEqual(sensor.extra_state_attributes, {"codes": []})
        self._set(coordinator, sensor, "04")
        await hass.run_tasks()
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(sensor.extra_state_attributes["title"], "Drain blocked")

    async def test_failure_means_no_text(self) -> None:
        sensor, coordinator, hass, client = self._sensor(RuntimeError("boom"))
        self._set(coordinator, sensor, "10")
        with self.assertLogs("custom_components.addhon.sensor", level="DEBUG") as logs:
            await hass.run_tasks()
        self.assertTrue(all(record.levelname == "DEBUG" for record in logs.records))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(sensor.native_value, "10")
        self.assertEqual(sensor.extra_state_attributes, {"codes": ["10"]})

    async def test_a_failure_is_asked_once_more_on_the_next_poll(self) -> None:
        sensor, coordinator, hass, client = self._sensor(RuntimeError("boom"))
        self._set(coordinator, sensor, "10")
        self._set(coordinator, sensor, "10")  # while the request runs: not asked twice
        self.assertEqual(1, len(hass.tasks))
        await hass.run_tasks()
        client.answer = {"title": "Door open", "steps": []}
        self._set(coordinator, sensor, "10")  # the next poll: one more request
        self._set(coordinator, sensor, "10")
        self.assertEqual(1, len(hass.tasks))
        await hass.run_tasks()
        self.assertEqual(2, len(client.calls))
        self.assertEqual("Door open", sensor.extra_state_attributes["title"])
        self._set(coordinator, sensor, "10")
        self.assertEqual([], hass.tasks)

    async def test_an_empty_answer_is_not_asked_again(self) -> None:
        sensor, coordinator, hass, client = self._sensor({})
        self._set(coordinator, sensor, "10")
        await hass.run_tasks()
        self._set(coordinator, sensor, "10")
        self.assertEqual([], hass.tasks)
        self.assertEqual(1, len(client.calls))

    async def test_a_new_language_asks_for_the_active_fault_again(self) -> None:
        answer = {"title": "Drain blocked", "steps": []}
        sensor, coordinator, hass, client = self._sensor(answer)
        self._set(coordinator, sensor, "04")
        await hass.run_tasks()
        hass.config.language = "fr"
        self.assertEqual({"codes": ["04"]}, sensor.extra_state_attributes)
        self._set(coordinator, sensor, "04")
        await hass.run_tasks()
        self.assertEqual(["it", "fr"], [call["lang"] for call in client.calls])
        self.assertEqual("Drain blocked", sensor.extra_state_attributes["title"])

    async def test_empty_answer_means_no_text(self) -> None:
        sensor, coordinator, hass, client = self._sensor({})
        self._set(coordinator, sensor, "10")
        await hass.run_tasks()
        self.assertEqual(sensor.extra_state_attributes, {"codes": ["10"]})


if __name__ == "__main__":
    unittest.main()
