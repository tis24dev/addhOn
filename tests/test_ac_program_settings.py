# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Issue #160 through the real engine: what an AC start carries from `settings`.

`ac_command.program_settings` tries every value on the programme's own setter, in the
order the sender assigns them, with the rules firing as they do on the wire. These
cases POST through the real `HonAppliance`, `HonCommand` and `HonApi` (the harness of
`test_ac_eco`), so a value the setter would refuse, or a rule an earlier value fires,
shows up as the body sent or as the start aborted.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import types
import unittest
from unittest import mock

from tests.test_ac_eco import _appliance, _catalog
from tests.test_wm_wd_energy_label import _Client, _Connection, _Coordinator, _Hass

from custom_components.addhon import (  # noqa: E402
    ac_command,
    ac_eco,
    hon_commands,
    program_options,
    switch,
)
from homeassistant.exceptions import HomeAssistantError  # noqa: E402

_LOUVRE_V = [1, 2, 3, 4, 5, 6, 7, 8]


def _enum(default: str, values: list) -> dict:
    return {"typology": "enum", "category": "command", "mandatory": 1,
            "defaultValue": default, "enumValues": values}


def _start(*, mach_mode_free: bool, rules: dict | None = None) -> dict:
    mach_mode = (
        _enum("0", [0, 1, 2, 4, 6]) if mach_mode_free
        else {"typology": "fixed", "category": "command", "mandatory": 1, "fixedValue": "4"}
    )
    ancillaries: dict = {}
    if rules:
        ancillaries["programRules"] = {"category": "rule", "mandatory": 0,
                                       "typology": "fixed", "fixedValue": rules}
    return {
        "description": "", "protocolType": "",
        "parameters": {
            "onOffStatus": {"typology": "fixed", "category": "command", "mandatory": 1,
                            "fixedValue": "1"},
            "machMode": mach_mode,
            "tempSel": {"typology": "range", "category": "command", "mandatory": 1,
                        "defaultValue": "22", "minimumValue": "16", "maximumValue": "30",
                        "incrementValue": "1"},
            "windSpeed": _enum("5", [1, 2, 3, 5]),
            "windDirectionVertical": _enum("5", [1, 2, 3, 4, 5, 6, 8]),
            "selfCleaningStatus": _enum("0", [0, 1]),
        },
        "ancillaryParameters": ancillaries,
    }


def _settings() -> dict:
    return {"setParameters": {"description": "", "protocolType": "", "parameters": {
        "onOffStatus": _enum("0", [0, 1]),
        "machMode": _enum("0", [0, 1, 2, 4, 6]),
        "tempSel": {"typology": "range", "category": "command", "mandatory": 1,
                    "defaultValue": "22", "minimumValue": "16", "maximumValue": "30",
                    "incrementValue": "0.5"},
        "windSpeed": _enum("5", [1, 2, 3, 5]),
        "windDirectionVertical": _enum("5", [0, *_LOUVRE_V]),
        "selfCleaningStatus": _enum("0", [0, 1]),
    }}}


async def _unit(start: dict, program: str, settings_values: dict, **commands):
    connection = _Connection({
        "applianceModel": {"attributes": []},
        "startProgram": {f"PROGRAMS.AC.{program.upper()}": start},
        "settings": _settings(),
        **commands,
    })
    appliance = await _appliance(connection)
    for key, value in settings_values.items():
        appliance.commands["settings"].parameters[key].value = value
    return appliance, connection


async def _send(start: dict, program: str, settings_values: dict, extra=None):
    appliance, connection = await _unit(start, program, settings_values)
    await program_options.async_send_program(
        _Hass(), _Client(), appliance, program,
        ac_command.program_settings(appliance, program, extra=extra),
    )
    return connection.posts[-1]["parameters"], appliance


class AcProgramSettingsEngineTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_start_carries_the_unit_settings(self) -> None:
        sent, _ = await _send(
            _start(mach_mode_free=False), "iot_heat",
            {"tempSel": "18", "windSpeed": "2", "windDirectionVertical": "7"},
        )
        # 7 is not among this programme's louvre values: the safe fixed position.
        self.assertEqual(
            ("4", "18", "2", "2", "1"),
            (str(sent["machMode"]), str(sent["tempSel"]), sent["windSpeed"],
             sent["windDirectionVertical"], sent["onOffStatus"]),
        )

    async def test_the_last_mode_is_resumed_and_self_clean_stays_off(self) -> None:
        sent, _ = await _send(
            _start(mach_mode_free=True), "iot_simple_start",
            {"machMode": "4", "onOffStatus": "0", "selfCleaningStatus": "1"},
        )
        self.assertEqual(
            ("4", "1", "0"),
            (sent["machMode"], sent["onOffStatus"], sent["selfCleaningStatus"]),
        )

    async def test_a_mode_programme_keeps_its_own_mode(self) -> None:
        # A mode's programme that left machMode free must still start that mode, not
        # the one the unit runs (owner's decision of 2026-12-17).
        sent, _ = await _send(_start(mach_mode_free=True), "iot_heat", {"machMode": "1"})
        self.assertEqual("0", sent["machMode"])

    async def test_an_off_grid_setpoint_keeps_the_programme_value(self) -> None:
        sent, _ = await _send(_start(mach_mode_free=False), "iot_heat", {"tempSel": "22.5"})
        self.assertEqual("22", str(sent["tempSel"]))

    async def test_a_rule_an_earlier_value_fires_is_not_undone(self) -> None:
        # machMode 6 fixes the fan at 1; the fan's own "5" from settings is then refused
        # by the setter, so it is left out instead of aborting the start.
        rules = {"windSpeed": {"machMode": {"6": {"typology": "fixed", "fixedValue": "1"}}}}
        sent, _ = await _send(
            _start(mach_mode_free=True, rules=rules), "iot_simple_start",
            {"machMode": "6", "windSpeed": "5"},
        )
        self.assertEqual(("6", "1"), (sent["machMode"], sent["windSpeed"]))

    async def test_the_trial_leaves_the_programme_as_it_was(self) -> None:
        # Walked on its own, without the sender, whose rollback would hide a leftover.
        appliance, _ = await _unit(
            _start(mach_mode_free=False), "iot_heat", {"tempSel": "18", "windSpeed": "2"}
        )
        params = appliance.commands["startProgram"].parameters
        before = {name: dict(vars(param)) for name, param in params.items()}
        carried = dict(ac_command.program_settings(appliance, "iot_heat"))
        self.assertEqual(("18", "2"), (carried["tempSel"], carried["windSpeed"]))
        self.assertEqual(before, {name: dict(vars(param)) for name, param in params.items()})

    async def test_a_kept_louvre_the_programme_refuses_has_no_substitute(self) -> None:
        # Eco off gives back the programme's own position or none, never the safe one.
        appliance, _ = await _unit(_start(mach_mode_free=False), "iot_heat", {})
        appliance.commands["startProgram"].parameters["windDirectionVertical"].values = ["3"]
        key = "windDirectionVertical"
        self.assertNotIn(
            key, dict(ac_command.program_settings(appliance, "iot_heat", keep=(key,))))
        self.assertEqual("3", ac_command.program_settings(appliance, "iot_heat")[key])

    async def test_a_lookup_after_a_walk_reads_the_current_value(self) -> None:
        appliance, _ = await _unit(_start(mach_mode_free=False), "iot_heat", {"tempSel": "18"})
        carried = ac_command.program_settings(appliance, "iot_heat")
        self.assertEqual("18", dict(carried)["tempSel"])
        appliance.commands["settings"].parameters["tempSel"].value = "25"
        self.assertEqual("25", carried["tempSel"])

    async def test_extra_goes_on_top(self) -> None:
        sent, _ = await _send(
            _start(mach_mode_free=False), "iot_heat", {"tempSel": "18"},
            extra={"tempSel": "25"},
        )
        self.assertEqual("25", str(sent["tempSel"]))


class _LoopClient:
    """Runs each send as a task on the test's loop, as concurrent sends share the client's."""

    def __init__(self) -> None:
        self.tasks: list[asyncio.Task] = []

    def run_command_sync(self, coro) -> None:
        self.tasks.append(asyncio.ensure_future(coro))


class _InlineHass:
    async def async_add_executor_job(self, func, *args):
        return func(*args)


class _AwaitingHass:
    """An executor job ends with the send it runs, as in the real client."""

    data: dict = {}

    def __init__(self, client: _LoopClient) -> None:
        self._client = client

    async def async_add_executor_job(self, func, *args):
        before = len(self._client.tasks)
        func(*args)
        await asyncio.gather(*self._client.tasks[before:])


def _hold_answers(appliance) -> list[asyncio.Event]:
    """Every POST goes out at once; its answer waits for the event appended here."""
    api = appliance.commands["startProgram"].api
    send, answers = api.send_command, []

    async def _held(*args, **kwargs):
        answers.append(asyncio.Event())
        answer = answers[-1]
        result = await send(*args, **kwargs)
        await answer.wait()
        return result

    api.send_command = _held
    return answers


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


async def _answer_until_done(answers: list[asyncio.Event], sends: list[asyncio.Task]) -> None:
    for _ in range(50):  # bounded: an action waiting for itself fails, it does not hang
        if all(send.done() for send in sends):
            return
        await _settle()
        for answer in answers:
            answer.set()
    raise AssertionError("a send never ended")


def _stop() -> dict:
    return {"description": "", "protocolType": "", "parameters": {
        "onOffStatus": {"typology": "fixed", "category": "command", "mandatory": 1,
                        "fixedValue": "0"},
        "echoStatus": _enum("0", [0, 1]),
        "tempSel": _start(mach_mode_free=False)["parameters"]["tempSel"],
        "windDirectionVertical": _enum("5", _LOUVRE_V),
    }}


def _shadow(appliance, **values: str) -> None:
    from custom_components.addhon.client.engine.attributes import HonAttribute

    appliance.attributes["parameters"] = {
        key: HonAttribute({"parNewVal": value}) for key, value in values.items()
    }
    appliance.sync_params_to_command("settings")


def _shown(appliance, *keys: str) -> tuple[str, ...]:
    return tuple(str(appliance.attributes["parameters"][key]) for key in keys)


class AcStopEngineTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_wire_carries_the_power_state_alone(self) -> None:
        appliance, connection = await _unit(
            _start(mach_mode_free=False), "iot_heat", {}, stopProgram=_stop())
        await ac_command.async_send_ac_stop(_Hass(), _Client(), appliance)
        self.assertEqual("stopProgram", connection.posts[0]["commandName"])
        self.assertEqual({"onOffStatus": "0"}, connection.posts[0]["parameters"])


class AcSendsTakeTurnsTest(unittest.IsolatedAsyncioTestCase):
    """PR #162 review: two sends to one AC whose answers overlap."""

    async def test_eco_off_sent_while_eco_on_awaits_its_answer(self) -> None:
        connection = _Connection(_catalog())
        appliance = await _appliance(connection)
        answers, client = _hold_answers(appliance), _LoopClient()
        category = appliance.commands["startProgram"].categories["iot_cool"]
        for on in (True, False):
            await program_options.async_send_program(
                _InlineHass(), client, appliance, "iot_cool",
                ac_command.program_settings(
                    appliance, "iot_cool", extra=ac_eco.eco_overrides(category, on),
                    keep=() if on else ac_eco.ECO_VALUE_KEYS,
                ),
            )
        await _settle()
        self.assertEqual(1, len(connection.posts))
        answers[0].set()
        await _settle()
        answers[1].set()
        await asyncio.gather(*client.tasks)

        off = connection.posts[1]
        self.assertEqual("0", off["ancillaryParameters"]["ecoMode"])
        self.assertEqual(
            ("22", "5", "0", "5"),
            tuple(str(off["parameters"][key]) for key in ac_eco.ECO_VALUE_KEYS),
        )
        # Nothing of the Eco start stays behind for the next one.
        self.assertEqual("0", str(category.parameters["ecoMode"].value))
        self.assertIn("5", category.parameters["windDirectionVertical"].values)
        self.assertEqual({}, hon_commands._PROGRAM_TURNS)

    async def test_a_stop_does_not_mark_off_a_unit_started_after_it(self) -> None:
        appliance, connection = await _unit(
            _start(mach_mode_free=False), "iot_heat", {}, stopProgram=_stop())
        _shadow(appliance, onOffStatus="1", machMode="1")
        answers, client = _hold_answers(appliance), _LoopClient()
        await ac_command.async_send_ac_stop(_InlineHass(), client, appliance)
        await program_options.async_send_program(
            _InlineHass(), client, appliance, "iot_heat",
            ac_command.program_settings(appliance, "iot_heat"),
        )
        await _settle()
        self.assertEqual(["stopProgram"], [post["commandName"] for post in connection.posts])
        answers[0].set()
        await _settle()
        answers[1].set()
        await asyncio.gather(*client.tasks)
        self.assertEqual(("1", "4"), _shown(appliance, "onOffStatus", "machMode"))

    async def _setpoint_during(self, send_first, on: str) -> tuple:
        """tempSel 18 asked while `send_first`'s answer is awaited, on a unit in mode 1."""
        appliance, connection = await _unit(
            _start(mach_mode_free=False), "iot_heat", {}, stopProgram=_stop())
        _shadow(appliance, onOffStatus=on, machMode="1", tempSel="22")
        answers, client = _hold_answers(appliance), _LoopClient()
        await send_first(client, appliance)
        await ac_command.async_send_settings(
            _InlineHass(), client, appliance, {"tempSel": "18"})
        await _settle()
        self.assertEqual(1, len(connection.posts))
        answers[0].set()
        await _settle()
        answers[1].set()
        await asyncio.gather(*client.tasks)
        return connection.posts[1]["parameters"], appliance

    async def test_a_setpoint_asked_during_a_start_leaves_the_unit_on(self) -> None:
        async def _heat(client, appliance) -> None:
            await program_options.async_send_program(
                _InlineHass(), client, appliance, "iot_heat",
                ac_command.program_settings(appliance, "iot_heat"),
            )

        sent, appliance = await self._setpoint_during(_heat, on="0")
        keys = ("onOffStatus", "machMode", "tempSel")
        self.assertEqual(("1", "4", "18"), tuple(str(sent[key]) for key in keys))
        self.assertEqual(("1", "4", "18"), _shown(appliance, *keys))

    async def test_a_setpoint_asked_during_a_power_off_leaves_the_unit_off(self) -> None:
        async def _off(client, appliance) -> None:
            await ac_command.async_send_ac_stop(_InlineHass(), client, appliance)

        sent, appliance = await self._setpoint_during(_off, on="1")
        keys = ("onOffStatus", "machMode", "tempSel")
        self.assertEqual(("0", "1", "18"), tuple(str(sent[key]) for key in keys))
        self.assertEqual(("0", "1", "18"), _shown(appliance, *keys))

    async def _eco_on_during(self, first: str) -> tuple:
        """Eco turned on while `first` awaits its answer, on a unit running cool."""
        from custom_components.addhon.hon_client import _get_attributes

        connection = _Connection({**_catalog(), "stopProgram": _stop(), "settings": _settings()})
        appliance = await _appliance(connection)
        _shadow(appliance, onOffStatus="1", machMode="1", tempSel="22", windSpeed="5")
        answers, client = _hold_answers(appliance), _LoopClient()
        hass, uid = _AwaitingHass(client), appliance.unique_id
        entity = switch.HonAcEcoModeSwitch(_Coordinator({uid: {
            "type": "AC", "name": "AC", "appliance": appliance,
            "attributes": _get_attributes(appliance), "settings": {},
        }}), uid, client)
        entity.hass = hass
        sends = [asyncio.ensure_future(
            ac_command.async_send_ac_stop(hass, client, appliance) if first == "off"
            else program_options.async_send_program(
                hass, client, appliance, first, ac_command.program_settings(appliance, first))
        )]
        await _settle()
        sends.append(asyncio.ensure_future(entity.async_turn_on()))
        await _answer_until_done(answers, sends)
        outcome = await asyncio.gather(*sends, return_exceptions=True)
        return (
            [post.get("programName") or post["commandName"] for post in connection.posts],
            _shown(appliance, "onOffStatus", "machMode"), outcome[1],
        )

    async def test_eco_asked_during_a_mode_change_keeps_the_new_mode(self) -> None:
        posts, shown, outcome = await self._eco_on_during("iot_heat")
        self.assertEqual(["PROGRAMS.AC.IOT_HEAT", "PROGRAMS.AC.IOT_HEAT"], posts)
        self.assertEqual(("1", "4"), shown)
        self.assertIsNone(outcome)

    async def test_eco_asked_during_a_power_off_does_not_start_the_unit(self) -> None:
        posts, shown, outcome = await self._eco_on_during("off")
        self.assertEqual(["stopProgram"], posts)
        self.assertEqual(("0", "1"), shown)
        self.assertIsInstance(outcome, HomeAssistantError)
        self.assertEqual("program_not_supported", outcome.translation_key)

    async def test_a_refused_send_gives_the_turn_to_the_next(self) -> None:
        appliance, connection = await _unit(
            _start(mach_mode_free=False), "iot_heat", {}, stopProgram=_stop())
        api = appliance.commands["startProgram"].api
        send, api.send_command = api.send_command, mock.AsyncMock(return_value=False)
        with self.assertRaises(HomeAssistantError):
            await ac_command.async_send_ac_stop(_Hass(), _Client(), appliance)
        self.assertEqual({}, hon_commands._PROGRAM_TURNS)
        self.assertEqual({}, hon_commands._ACTION_TURNS)
        api.send_command = send
        await ac_command.async_send_ac_stop(_Hass(), _Client(), appliance)
        self.assertEqual(1, len(connection.posts))
        self.assertEqual({}, hon_commands._ACTION_TURNS)

    async def test_an_action_cancelled_before_a_worker_takes_it_is_not_sent(self) -> None:
        # One worker, busy: what Home Assistant's executor is when every thread is taken.
        busy, sent = threading.Event(), []
        loop, appliance = asyncio.get_running_loop(), object()
        with concurrent.futures.ThreadPoolExecutor(1) as workers:
            hass = types.SimpleNamespace(
                async_add_executor_job=lambda job: loop.run_in_executor(workers, job))
            workers.submit(busy.wait)

            async def _action(name: str) -> None:
                async with hon_commands.action_turn(appliance) as turn:
                    await turn.run(hass, lambda: sent.append(name))

            cancelled = asyncio.ensure_future(_action("cancelled"))
            await _settle()
            cancelled.cancel()
            later = asyncio.ensure_future(_action("later"))
            await _settle()
            busy.set()
            await asyncio.wait_for(later, 5)
        self.assertTrue(cancelled.cancelled())
        self.assertEqual(["later"], sent)
        self.assertEqual({}, hon_commands._ACTION_TURNS)


class AcSettingsFollowASendTest(unittest.IsolatedAsyncioTestCase):
    """PR #162 review: the next start reads what the last one set, before any refresh."""

    async def test_after_a_start(self) -> None:
        appliance, _ = await _unit(_start(mach_mode_free=False), "iot_heat", {})
        _shadow(appliance, onOffStatus="1", machMode="1", tempSel="18", windSpeed="2")
        await program_options.async_send_program(
            _Hass(), _Client(), appliance, "iot_heat",
            ac_command.program_settings(appliance, "iot_heat", extra={"tempSel": "25"}),
        )
        held = appliance.commands["settings"].parameters
        self.assertEqual(
            ("4", "25", "2"),
            tuple(str(held[key].value) for key in ("machMode", "tempSel", "windSpeed")),
        )

    async def test_a_power_state_the_cloud_never_reported(self) -> None:
        # No `onOffStatus` row: a fan change must still carry the state just sent.
        appliance, connection = await _unit(
            _start(mach_mode_free=False), "iot_heat", {}, stopProgram=_stop())
        _shadow(appliance, machMode="1")

        async def _power_in_a_fan_change() -> str:
            await ac_command.async_send_settings(
                _Hass(), _Client(), appliance, {"windSpeed": "2"})
            return str(connection.posts[-1]["parameters"]["onOffStatus"])

        await program_options.async_send_program(
            _Hass(), _Client(), appliance, "iot_heat",
            ac_command.program_settings(appliance, "iot_heat"),
        )
        self.assertEqual("1", await _power_in_a_fan_change())
        await ac_command.async_send_ac_stop(_Hass(), _Client(), appliance)
        self.assertEqual("0", await _power_in_a_fan_change())

    async def test_a_null_from_the_cloud_does_not_fail_an_accepted_stop(self) -> None:
        from custom_components.addhon.client.engine.attributes import HonAttribute

        appliance, connection = await _unit(
            _start(mach_mode_free=False), "iot_heat", {}, stopProgram=_stop())
        _shadow(appliance, onOffStatus="1", machMode="4", tempSel="18")
        appliance.attributes["parameters"]["windSpeed"] = HonAttribute({"parNewVal": None})
        await ac_command.async_send_ac_stop(_Hass(), _Client(), appliance)
        self.assertEqual(1, len(connection.posts))
        held = appliance.commands["settings"].parameters
        # The null keeps what the command held; the other rows are still read.
        self.assertEqual(
            ("0", "18", "5"),
            tuple(str(held[key].value) for key in ("onOffStatus", "tempSel", "windSpeed")),
        )

    async def test_a_null_from_the_cloud_fails_no_read_and_no_entity(self) -> None:
        from custom_components.addhon.hon_client import _get_attributes

        for key in ("machMode", "onOffStatus", "windSpeed", "tempSel"):
            with self.subTest(key=key):
                connection = _Connection({**_catalog(), "settings": _settings()})
                appliance = await _appliance(connection)
                rows = {"onOffStatus": "1", "machMode": "1", "tempSel": "21", "windSpeed": "2"}
                _shadow(appliance, **rows)
                context = {name: {"parNewVal": value} for name, value in rows.items()}
                context[key] = {"parNewVal": None}
                appliance.api.load_attributes = mock.AsyncMock(
                    return_value={"shadow": {"parameters": context}})
                self.assertTrue(await appliance.update(force=True))
                uid = appliance.unique_id
                entity = switch.HonAcEcoModeSwitch(_Coordinator({uid: {
                    "type": "AC", "name": "AC", "appliance": appliance,
                    "attributes": _get_attributes(appliance), "settings": {},
                }}), uid, _Client())
                self.assertFalse(entity.is_on)
                # Its programme needs the power and the mode, not the other two.
                self.assertEqual(key in ("windSpeed", "tempSel"), entity.available)

    async def test_after_a_stop(self) -> None:
        appliance, _ = await _unit(
            _start(mach_mode_free=False), "iot_heat", {}, stopProgram=_stop())
        _shadow(appliance, onOffStatus="1", machMode="4", tempSel="18")
        await ac_command.async_send_ac_stop(_Hass(), _Client(), appliance)
        held = appliance.commands["settings"].parameters
        self.assertEqual(
            ("0", "4", "18"),
            tuple(str(held[key].value) for key in ("onOffStatus", "machMode", "tempSel")),
        )
