# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The AC "energy saving" switch follows the hOn app 2.33.5 (`hasAiEcoCapability`).

It is not built, and is removed from the registry, only where the schema says so:
`energySavingStatus` fixed '0' in `settings` and offered by no program of
`startProgram`. An unreadable schema keeps it.
"""
import types
import unittest

# The registry fakes and the Home Assistant stubs of the cleanup tests, one place.
from tests.test_legacy_cleanup import FakeRegEntry, _mod, _run

_switch = _mod("homeassistant.components.switch")
_switch.SwitchEntity = getattr(_switch, "SwitchEntity", type("SwitchEntity", (), {}))

from custom_components.addhon import switch  # noqa: E402
from custom_components.addhon.client.engine.parameter.enum import HonParameterEnum  # noqa: E402
from custom_components.addhon.client.engine.parameter.fixed import HonParameterFixed  # noqa: E402
from custom_components.addhon.const import DOMAIN  # noqa: E402

PARAM = "energySavingStatus"


def _fixed(value):
    return HonParameterFixed(PARAM, {"typology": "fixed", "fixedValue": value}, "parameters")


def _free():
    return HonParameterEnum(
        PARAM, {"typology": "enum", "enumValues": ["0", "1"], "defaultValue": "0"}, "parameters"
    )


def _program(parameter):
    parameters = {"onOffStatus": object()}
    if parameter is not None:
        parameters[PARAM] = parameter
    return types.SimpleNamespace(parameters=parameters)


def _appliance(setting, programs):
    """`programs`: {name: energySavingStatus parameter or None}; None = no startProgram."""
    commands = {"settings": types.SimpleNamespace(parameters={PARAM: setting})}
    if programs is not None:
        commands["startProgram"] = types.SimpleNamespace(
            categories={name: _program(p) for name, p in programs.items()}
        )
    return types.SimpleNamespace(commands=commands)


WITHHELD = {
    "fixed 0 everywhere": _appliance(_fixed("0"), {"iot_cool": _fixed("0"), "iot_heat": _fixed("0")}),
    "no program has it": _appliance(_fixed("0"), {"iot_cool": None}),
}
KEPT = {
    "settings writable": _appliance(_free(), {"iot_cool": _fixed("0")}),
    "settings fixed 1": _appliance(_fixed("1"), {"iot_cool": _fixed("0")}),
    "a program leaves it free": _appliance(_fixed("0"), {"iot_cool": _fixed("0"), "iot_heat": _free()}),
    "a program fixes it at 1": _appliance(_fixed("0"), {"iot_cool": _fixed("1")}),
    "no startProgram": _appliance(_fixed("0"), None),
    "no categories": _appliance(_fixed("0"), {}),
    "an unreadable program": types.SimpleNamespace(commands={
        "settings": types.SimpleNamespace(parameters={PARAM: _fixed("0")}),
        "startProgram": types.SimpleNamespace(
            categories={"iot_cool": types.SimpleNamespace(parameters={})}
        ),
    }),
}


async def _build(appliance, app_type="AC") -> list:
    data = {"ac-1": {"type": app_type, "name": "AC", "appliance": appliance,
                     "attributes": {}, "settings": {}}}
    coordinator = types.SimpleNamespace(data=data, async_add_listener=lambda cb: lambda: None)
    hass = types.SimpleNamespace(
        data={DOMAIN: {"entry-1": {"coordinator": coordinator, "client": None}}}
    )
    entry = types.SimpleNamespace(entry_id="entry-1", options={}, async_on_unload=lambda f: None)
    added: list = []
    await switch.async_setup_entry(hass, entry, added.extend)
    return [e._attr_unique_id for e in added]


class EnergySavingSwitchTest(unittest.IsolatedAsyncioTestCase):
    async def test_not_built_where_the_schema_offers_it_nowhere(self) -> None:
        for name, appliance in WITHHELD.items():
            with self.subTest(name):
                self.assertNotIn("ac-1_energy_saving", await _build(appliance))

    async def test_built_everywhere_else(self) -> None:
        for name, appliance in KEPT.items():
            with self.subTest(name):
                self.assertIn("ac-1_energy_saving", await _build(appliance))


class EnergySavingCleanupTest(unittest.TestCase):
    ENTRIES = (
        ("switch.ac_energy_saving", "ac-1_energy_saving"),
        ("binary_sensor.ac_energy_saving", "ac-1_energy_saving"),
        ("switch.ac_light", "ac-1_light"),
    )

    def _removed(self, data) -> list:
        entries = [FakeRegEntry(entity_id, unique_id) for entity_id, unique_id in self.ENTRIES]
        removed, _ = _run(entries, coord_data=data)
        return removed

    def test_the_switch_of_a_withheld_model_leaves_the_registry(self) -> None:
        for name, appliance in WITHHELD.items():
            with self.subTest(name):
                data = {"ac-1": {"type": "AC", "appliance": appliance}}
                self.assertEqual(["switch.ac_energy_saving"], self._removed(data))

    def test_anything_less_than_a_readable_no_keeps_it(self) -> None:
        unreadable = [types.SimpleNamespace(commands={}), None]
        for appliance in [*KEPT.values(), *unreadable]:
            data = {"ac-1": {"type": "AC", "appliance": appliance}}
            self.assertEqual([], self._removed(data))
        self.assertEqual([], self._removed({}))


if __name__ == "__main__":
    unittest.main()
