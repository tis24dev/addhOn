# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The changed-inventory notice can be fixed from the Repairs page (owner's decision
of 2026-12-01, C2-2): a confirmation step, then a reload of the entry."""
from __future__ import annotations

import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _golden import install_stubs  # noqa: E402

install_stubs()


def _module(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = sys.modules[name] = types.ModuleType(name)
    return module


def _install_repairs_stubs() -> None:
    """The bare minimum of the HA repairs platform and voluptuous; real ones win."""
    if "voluptuous" not in sys.modules:
        vol = _module("voluptuous")
        vol.Schema = lambda schema=None, **kwargs: schema
    _module("homeassistant.data_entry_flow").FlowResult = dict
    _module("homeassistant.components")
    repairs = _module("homeassistant.components.repairs")
    if not hasattr(repairs, "RepairsFlow"):
        class RepairsFlow:
            hass = None
            issue_id = ""

            def async_show_form(self, *, step_id, data_schema=None,
                                description_placeholders=None):
                return {"type": "form", "step_id": step_id,
                        "description_placeholders": description_placeholders}

            def async_create_entry(self, *, data, title=None):
                return {"type": "create_entry", "data": data}

        repairs.RepairsFlow = RepairsFlow
        repairs.ConfirmRepairFlow = type("ConfirmRepairFlow", (RepairsFlow,), {})
    ir = _module("homeassistant.helpers.issue_registry")
    ir.IssueSeverity = getattr(
        ir, "IssueSeverity", type("IssueSeverity", (), {"WARNING": "warning"})
    )
    _module("homeassistant.helpers").issue_registry = ir


_install_repairs_stubs()

from custom_components.addhon import repairs  # noqa: E402
from custom_components.addhon.const import DOMAIN  # noqa: E402


class _Entries:
    def __init__(self, known) -> None:
        self.known = set(known)
        self.reloads: list[str] = []

    def async_get_entry(self, entry_id):
        return object() if entry_id in self.known else None

    def async_schedule_reload(self, entry_id) -> None:
        self.reloads.append(entry_id)


class _Registry:
    def __init__(self, issues) -> None:
        self.issues = issues

    def async_get_issue(self, domain, issue_id):
        return self.issues.get((domain, issue_id))


class FixFlowTest(unittest.TestCase):
    def _flow(self, entry_id="E1", known=("E1",), issue_id="inventory_changed_E1"):
        flow = asyncio.run(
            repairs.async_create_fix_flow(None, issue_id, {"entry_id": entry_id})
        )
        flow.hass = types.SimpleNamespace(config_entries=_Entries(known))
        flow.issue_id = issue_id
        return flow

    def test_the_inventory_notice_gets_the_reload_flow(self) -> None:
        self.assertIsInstance(self._flow(), repairs.InventoryReloadFlow)

    def test_another_notice_gets_a_plain_confirmation(self) -> None:
        flow = asyncio.run(repairs.async_create_fix_flow(None, "something_else", None))
        self.assertNotIsInstance(flow, repairs.InventoryReloadFlow)

    def test_the_form_shows_the_counts_of_the_notice(self) -> None:
        flow = self._flow()
        issue = types.SimpleNamespace(translation_placeholders={"added": "1"})
        registry = _Registry({(DOMAIN, "inventory_changed_E1"): issue})
        with mock.patch.object(repairs.ir, "async_get", lambda hass: registry, create=True):
            result = asyncio.run(flow.async_step_init())
        self.assertEqual("form", result["type"])
        self.assertEqual("confirm", result["step_id"])
        self.assertEqual({"added": "1"}, result["description_placeholders"])
        self.assertEqual([], flow.hass.config_entries.reloads)

    def test_confirming_reloads_the_entry(self) -> None:
        flow = self._flow()
        result = asyncio.run(flow.async_step_confirm({}))
        self.assertEqual("create_entry", result["type"])
        self.assertEqual(["E1"], flow.hass.config_entries.reloads)

    def test_an_entry_gone_meanwhile_is_not_reloaded(self) -> None:
        flow = self._flow(known=())
        result = asyncio.run(flow.async_step_confirm({}))
        self.assertEqual("create_entry", result["type"])
        self.assertEqual([], flow.hass.config_entries.reloads)

    def test_without_data_the_entry_comes_from_the_issue_id(self) -> None:
        flow = asyncio.run(repairs.async_create_fix_flow(None, "inventory_changed_E9", None))
        flow.hass = types.SimpleNamespace(config_entries=_Entries(("E9",)))
        asyncio.run(flow.async_step_confirm({}))
        self.assertEqual(["E9"], flow.hass.config_entries.reloads)


class NoticeIsFixableTest(unittest.TestCase):
    """`_start_inventory_watch` raises the notice as fixable, with the entry id."""

    def test_the_notice_is_fixable_and_names_the_entry(self) -> None:
        from custom_components import addhon
        from custom_components.addhon.client.inventory import inventory_signature

        ir = sys.modules["homeassistant.helpers.issue_registry"]
        helpers_event = _module("homeassistant.helpers.event")
        created: list = []
        checks: list = []
        with (
            mock.patch.object(ir, "async_delete_issue", lambda *a, **k: None, create=True),
            mock.patch.object(
                ir, "async_create_issue",
                lambda hass, domain, issue_id, **kw: created.append((issue_id, kw)),
                create=True,
            ),
            mock.patch.object(
                helpers_event, "async_track_time_interval",
                lambda hass, action, interval: checks.append(action) or (lambda: None),
                create=True,
            ),
        ):
            changed = inventory_signature([{"macAddress": "B"}])

            class Hass:
                async def async_add_executor_job(self, job):
                    return job()

            client = types.SimpleNamespace(
                inventory_signature=inventory_signature([{"macAddress": "A"}]),
                read_inventory_signature=lambda: changed,
            )
            entry = types.SimpleNamespace(entry_id="E1", async_on_unload=lambda unsub: None)
            addhon._start_inventory_watch(Hass(), entry, client)
            for _ in range(2):
                asyncio.run(checks[0](None))
        [(issue_id, kwargs)] = created
        self.assertEqual("inventory_changed_E1", issue_id)
        self.assertTrue(kwargs["is_fixable"])
        self.assertEqual({"entry_id": "E1"}, kwargs["data"])


if __name__ == "__main__":
    unittest.main()
