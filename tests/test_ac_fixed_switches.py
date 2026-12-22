# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The AC switches not built where the schema fixes their parameter at '0'.

Three of them, and only these: energy saving, light and half degree. Each is withheld,
and removed from the registry, only where `settings` fixes it at '0' and no program of
`startProgram` offers it. An unreadable schema keeps it. `fresh_air`, `child_lock` and
`electric_heating` answer on a real unit although fixed the same way: they stay.
"""
import types
import unittest

# The registry fakes and the Home Assistant stubs of the cleanup tests, one place.
from tests.test_legacy_cleanup import FakeRegEntry, _mod, _run

_switch = _mod("homeassistant.components.switch")
_switch.SwitchEntity = getattr(_switch, "SwitchEntity", type("SwitchEntity", (), {}))

from custom_components.addhon import diagnostics, switch  # noqa: E402
from custom_components.addhon.client.engine.parameter.enum import HonParameterEnum  # noqa: E402
from custom_components.addhon.client.engine.parameter.fixed import HonParameterFixed  # noqa: E402
from custom_components.addhon.const import DOMAIN  # noqa: E402

PARAM = "energySavingStatus"
WITHHELD_SWITCHES = {
    "energy_saving": "energySavingStatus",
    "light": "lightStatus",
    "half_degree": "halfDegreeSettingStatus",
}
ANSWERING = {
    "fresh_air": "freshAirStatus",
    "child_lock": "lockStatus",
    "electric_heating": "electricHeatingStatus",
}


def _fixed(value, key=PARAM):
    return HonParameterFixed(key, {"typology": "fixed", "fixedValue": value}, "parameters")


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


def _renamed(appliance, param):
    """The same schema, carrying `param` where the builders above put PARAM."""
    def swap(command):
        return types.SimpleNamespace(
            **{**vars(command), "parameters": {
                (param if name == PARAM else name): value
                for name, value in command.parameters.items()
            }}
        ) if hasattr(command, "parameters") else types.SimpleNamespace(
            categories={name: swap(c) for name, c in command.categories.items()}
        )

    return types.SimpleNamespace(
        commands={name: swap(command) for name, command in appliance.commands.items()}
    )


class WithheldSwitchTest(unittest.IsolatedAsyncioTestCase):
    async def test_not_built_where_the_schema_offers_it_nowhere(self) -> None:
        for key, param in WITHHELD_SWITCHES.items():
            for name, appliance in WITHHELD.items():
                with self.subTest(key=key, schema=name):
                    self.assertNotIn(f"ac-1_{key}", await _build(_renamed(appliance, param)))

    async def test_built_everywhere_else(self) -> None:
        for key, param in WITHHELD_SWITCHES.items():
            for name, appliance in KEPT.items():
                with self.subTest(key=key, schema=name):
                    self.assertIn(f"ac-1_{key}", await _build(_renamed(appliance, param)))

    async def test_the_answering_switches_stay_although_fixed_at_zero(self) -> None:
        for key, param in ANSWERING.items():
            with self.subTest(key=key):
                appliance = _renamed(WITHHELD["fixed 0 everywhere"], param)
                self.assertIn(f"ac-1_{key}", await _build(appliance))

    async def test_the_light_of_a_wine_cellar_or_a_hood_stays(self) -> None:
        # The rule is the air conditioner's alone, whatever their schema says.
        appliance = _renamed(WITHHELD["fixed 0 everywhere"], "lightStatus")
        for app_type in ("WC", "HO"):
            with self.subTest(app_type):
                self.assertIn("ac-1_light", await _build(appliance, app_type))


class WithheldSwitchCleanupTest(unittest.TestCase):
    def _removed(self, data, key) -> list:
        entries = [
            FakeRegEntry(f"switch.ac_{key}", f"ac-1_{key}"),
            FakeRegEntry(f"binary_sensor.ac_{key}", f"ac-1_{key}"),
            *(FakeRegEntry(f"switch.ac_{k}", f"ac-1_{k}") for k in ANSWERING),
        ]
        removed, _ = _run(entries, coord_data=data)
        return removed

    def test_the_switch_of_a_withheld_model_leaves_the_registry(self) -> None:
        for key, param in WITHHELD_SWITCHES.items():
            for name, appliance in WITHHELD.items():
                with self.subTest(key=key, schema=name):
                    data = {"ac-1": {"type": "AC", "appliance": _renamed(appliance, param)}}
                    self.assertEqual([f"switch.ac_{key}"], self._removed(data, key))

    def test_anything_less_than_a_readable_no_keeps_it(self) -> None:
        unreadable = [types.SimpleNamespace(commands={}), None]
        for key, param in WITHHELD_SWITCHES.items():
            kept = [_renamed(a, param) for a in KEPT.values()]
            for appliance in [*kept, *unreadable]:
                data = {"ac-1": {"type": "AC", "appliance": appliance}}
                self.assertEqual([], self._removed(data, key))
            self.assertEqual([], self._removed({}, key))

    def test_other_types_keep_their_light(self) -> None:
        appliance = _renamed(WITHHELD["fixed 0 everywhere"], "lightStatus")
        for app_type in ("WC", "HO"):
            data = {"ac-1": {"type": app_type, "appliance": appliance}}
            self.assertEqual([], self._removed(data, "light"), app_type)


class WithheldSwitchDiagnosticsTest(unittest.TestCase):
    """The dump counts as covered only what an entity of THIS appliance writes."""

    PARAMS = tuple(WITHHELD_SWITCHES.values())
    TAGS = tuple(f"switch.{key}" for key in WITHHELD_SWITCHES)

    @staticmethod
    def _schema(value):
        """Settings and one program carrying the three, built by `value(param)`."""
        parameters = {p: value(p) for p in WITHHELD_SWITCHES.values()}
        return types.SimpleNamespace(commands={
            "settings": types.SimpleNamespace(parameters=parameters),
            "startProgram": types.SimpleNamespace(
                categories={"iot_cool": types.SimpleNamespace(parameters=parameters)}
            ),
        })

    def _block(self, appliance, app_type="AC"):
        entry = {"type": app_type, "name": "AC", "appliance": appliance,
                 "attributes": {}, "settings": {}}
        entities = {"by_domain": {"switch": [*WITHHELD_SWITCHES, "fresh_air"]}}
        return diagnostics._appliance_block("ac-1", entry, entities)

    def test_a_withheld_switch_covers_nothing(self) -> None:
        block = self._block(self._schema(lambda p: _fixed("0", p)))
        coverage = block["coverage"]
        listed = coverage["command_params_unmapped"] + coverage["command_params_unmapped_meta"]
        for param in self.PARAMS:
            self.assertIn(param, listed)
        for tag in self.TAGS:
            self.assertIsNone(block["entities"]["sources"][tag], tag)
        self.assertIsNotNone(block["entities"]["sources"]["switch.fresh_air"])

    def test_a_unit_that_has_the_switches_and_the_other_types_do_not_change(self) -> None:
        writable = self._schema(lambda p: _fixed("1", p))
        fixed = self._schema(lambda p: _fixed("0", p))
        for app_type, appliance in (("AC", writable), ("WC", fixed), ("HO", fixed)):
            with self.subTest(app_type):
                block = self._block(appliance, app_type)
                self.assertEqual(
                    diagnostics._coverage(app_type, {}, {}, appliance), block["coverage"]
                )

    def test_a_parameter_another_entity_reads_stays_mapped(self) -> None:
        mapped = (set(), set(self.PARAMS), {
            "switch.light": {"read": ["lightStatus"], "write": ["lightStatus"]},
            "binary_sensor.light": {"read": ["lightStatus"], "write": []},
        }, [])
        _attrs, params, sources, _missing = diagnostics._drop_withheld_ac_switches(
            mapped, "AC", self._schema(lambda p: _fixed("0", p))
        )
        self.assertEqual({"lightStatus"}, params)
        self.assertEqual(["binary_sensor.light"], list(sources))


if __name__ == "__main__":
    unittest.main()
