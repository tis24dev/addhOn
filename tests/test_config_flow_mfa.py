# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the 2FA (email-OTP) config-flow step.

Covers the step graph driven by a paused MFAChallengeRequired: user/reauth -> 2fa
(which sends the code) -> submit (create/update entry with the refresh token) or
re-prompt on a wrong code / resend. stdlib unittest with HA + voluptuous stubs.
"""
from __future__ import annotations

import asyncio
import sys
import threading
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _mod(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = types.ModuleType(name)
        sys.modules[name] = module
    return module


def _install_stubs() -> None:
    ha = _mod("homeassistant")
    config_entries = _mod("homeassistant.config_entries")
    config_entries.ConfigEntry = getattr(config_entries, "ConfigEntry", type("ConfigEntry", (), {}))

    class ConfigFlow:
        def __init_subclass__(cls, **kwargs):
            super().__init_subclass__()

    config_entries.ConfigFlow = getattr(config_entries, "ConfigFlow", ConfigFlow)
    config_entries.OptionsFlow = getattr(config_entries, "OptionsFlow", type("OptionsFlow", (), {}))
    config_entries.SOURCE_REAUTH = getattr(config_entries, "SOURCE_REAUTH", "reauth")

    core = _mod("homeassistant.core")
    core.HomeAssistant = getattr(core, "HomeAssistant", type("HomeAssistant", (), {}))

    data_entry_flow = _mod("homeassistant.data_entry_flow")
    data_entry_flow.FlowResult = getattr(data_entry_flow, "FlowResult", dict)

    exceptions = _mod("homeassistant.exceptions")
    base_err = getattr(exceptions, "HomeAssistantError", type("HomeAssistantError", (Exception,), {}))
    exceptions.HomeAssistantError = base_err
    exceptions.ConfigEntryNotReady = getattr(exceptions, "ConfigEntryNotReady", type("ConfigEntryNotReady", (base_err,), {}))
    exceptions.ConfigEntryAuthFailed = getattr(exceptions, "ConfigEntryAuthFailed", type("ConfigEntryAuthFailed", (base_err,), {}))

    helpers = _mod("homeassistant.helpers")
    update_coordinator = _mod("homeassistant.helpers.update_coordinator")
    update_coordinator.DataUpdateCoordinator = getattr(update_coordinator, "DataUpdateCoordinator", type("DataUpdateCoordinator", (), {}))
    update_coordinator.UpdateFailed = getattr(update_coordinator, "UpdateFailed", type("UpdateFailed", (Exception,), {}))

    ha.config_entries = config_entries
    ha.core = core
    ha.exceptions = exceptions
    ha.helpers = helpers
    helpers.update_coordinator = update_coordinator

    if "voluptuous" not in sys.modules:
        vol = _mod("voluptuous")
        vol.Schema = lambda schema=None, **kwargs: schema

        class _Key:
            def __init__(self, key, *args, **kwargs):
                self.key = key

        vol.Required = _Key
        vol.Optional = _Key

    if "yarl" not in sys.modules:
        # auth.py (imported transitively below) does `from yarl import URL`; the CI env
        # is pytest-only, so stub yarl here too -- making this module self-contained
        # rather than relying solely on conftest._ensure_yarl ordering. The guard makes
        # whichever runs first win (real yarl, conftest stub, or this), so no conflict.
        yarl_stub = _mod("yarl")
        yarl_stub.URL = type(
            "URL",
            (),
            {
                "__init__": lambda self, s, encoded=False: setattr(self, "_s", s),
                "__str__": lambda self: self._s,
            },
        )


_install_stubs()

from custom_components.addhon.client.transport.auth import (  # noqa: E402
    MFACodeInvalid,
    MFAChallengeRequired,
)


class _FakeEntry:
    def __init__(self, email="person@example.com", unique_id="person@example.com"):
        self.entry_id = "entry-1"
        self.data = {"email": email, "password": "old"}
        self.unique_id = unique_id


class _FakeConfigEntries:
    def __init__(self, entry):
        self._entry = entry

    def async_get_entry(self, entry_id):
        return self._entry


class _FakeHass:
    def __init__(self, entry):
        self.config_entries = _FakeConfigEntries(entry)
        self.tasks: list = []

    def async_add_executor_job(self, func, *args):
        # HA's real one is SYNC and returns an awaitable Future, so it works both
        # awaited (validate_input) and fire-and-forget (the async_remove fallback).
        future = asyncio.get_running_loop().create_future()
        try:
            result = func(*args)
        except Exception as err:  # noqa: BLE001 - mirror the executor's error carry
            future.set_exception(err)
        else:
            future.set_result(result)
        return future

    def async_create_task(self, coro, *args, **kwargs):
        # HA schedules the coroutine on the running loop and returns the task; mirroring
        # that lets a test await the teardown that async_remove() only SCHEDULES.
        task = asyncio.ensure_future(coro)
        self.tasks.append(task)
        return task


class _FakeMfaClient:
    def __init__(self, *, refresh_token="rt-xyz", fail_code=False, send_raises=False):
        self._refresh_token = refresh_token
        self.fail_code = fail_code
        self.send_raises = send_raises
        self.closed = False
        self.closed_on_thread = ""
        self.sent = 0
        self.submitted: list[str] = []
        self.diagnostics_discarded = False

    def resend_mfa_code_sync(self, context):
        if self.send_raises:
            from custom_components.addhon.client.transport.auth import MFASendFailed

            raise MFASendFailed("mfa: could not send the verification code")
        self.sent += 1

    def submit_mfa_code_sync(self, context, code):
        self.submitted.append(code)
        if self.fail_code:
            raise MFACodeInvalid("mfa: invalid verification code")

    @property
    def refresh_token(self):
        return self._refresh_token

    async def async_close(self):
        self.closed = True

    def close_sync(self):
        self.closed = True
        self.closed_on_thread = threading.current_thread().name

    def discard_auth_diagnostics(self):
        self.diagnostics_discarded = True


def _make_flow(entry, *, source="user"):
    from custom_components.addhon.config_flow import ConfigFlow

    flow = ConfigFlow()
    flow.hass = _FakeHass(entry)
    flow.context = {"source": source, "entry_id": entry.entry_id}
    flow.unique_id = None
    flow.calls = {}

    async def _set_unique_id(unique_id):
        flow.unique_id = unique_id

    def _abort_if_unique_id_configured():
        return None

    def _show_form(*, step_id, data_schema=None, errors=None, description_placeholders=None):
        return {
            "type": "form",
            "step_id": step_id,
            "errors": errors or {},
            "description_placeholders": description_placeholders or {},
        }

    def _abort(*, reason):
        return {"type": "abort", "reason": reason}

    def _create_entry(*, title, data):
        flow.calls["create"] = {"title": title, "data": data}
        return {"type": "create_entry", "title": title, "data": data}

    def _update_reload_and_abort(target_entry, *, data=None, **kwargs):
        flow.calls["update"] = {"entry": target_entry, "data": data}
        return {"type": "abort", "reason": "reauth_successful", "data": data}

    flow.async_set_unique_id = _set_unique_id
    flow._abort_if_unique_id_configured = _abort_if_unique_id_configured
    flow.async_show_form = _show_form
    flow.async_abort = _abort
    flow.async_create_entry = _create_entry
    flow.async_update_reload_and_abort = _update_reload_and_abort
    return flow


def _challenge(client):
    err = MFAChallengeRequired(types.SimpleNamespace(challenge_kind="email"))
    err.client = client
    return err


class MfaFlowTest(unittest.IsolatedAsyncioTestCase):
    def _patch_validate(self, fn) -> None:
        from custom_components.addhon import config_flow

        original = config_flow.validate_input
        config_flow.validate_input = fn
        self.addCleanup(setattr, config_flow, "validate_input", original)

    async def test_user_challenge_routes_to_2fa_and_sends_code(self) -> None:
        client = _FakeMfaClient()

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())

        result = await flow.async_step_user(
            {
                "email": "P@x.com",
                "password": "p",
                "auth_diagnostics": True,
            }
        )

        self.assertEqual("form", result["type"])
        self.assertEqual("2fa", result["step_id"])
        self.assertEqual(1, client.sent)  # entering the step sends the code
        self.assertEqual(
            {"email": "P@x.com", "password": "p", "auth_backend": "ciam"},
            flow._mfa_data,
        )

    async def test_challenge_constructed_with_client_carries_through(self) -> None:
        # #4: the carry is a DECLARED field. Constructing MFAChallengeRequired(ctx,
        # client=c) must drive the 2fa step exactly like the post-hoc err.client = c
        # assignment, so a future re-raise can preserve the client via the constructor.
        client = _FakeMfaClient()

        async def challenge(hass, data, **kwargs):
            raise MFAChallengeRequired(
                types.SimpleNamespace(challenge_kind="email"), client=client
            )

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        result = await flow.async_step_user({"email": "P@x.com", "password": "p"})
        self.assertEqual("2fa", result["step_id"])
        self.assertEqual(1, client.sent)

    async def test_lost_carry_aborts_without_attribute_error(self) -> None:
        # #4: if a re-raise drops the client, the declared field still exists (None),
        # so _mfa_begin reads err.client WITHOUT AttributeError and the flow aborts
        # cleanly (mfa_no_challenge) rather than crashing.
        async def challenge(hass, data, **kwargs):
            raise MFAChallengeRequired(types.SimpleNamespace(challenge_kind="email"))

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        result = await flow.async_step_user({"email": "P@x.com", "password": "p"})
        self.assertEqual("abort", result["type"])
        self.assertEqual("mfa_no_challenge", result["reason"])

    async def test_submit_valid_code_creates_entry_with_refresh_token(self) -> None:
        client = _FakeMfaClient(refresh_token="RT-OK")

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        await flow.async_step_user({"email": "p@x.com", "password": "secret"})

        result = await flow.async_step_2fa({"code": "12345", "resend": False})

        self.assertEqual("create_entry", result["type"])
        self.assertEqual(
            {"email": "p@x.com", "password": "secret", "auth_backend": "ciam",
             "refresh_token": "RT-OK"},
            result["data"],
        )
        self.assertEqual(["12345"], client.submitted)
        self.assertTrue(client.closed)  # client torn down after success

    async def test_wrong_code_reshows_form(self) -> None:
        client = _FakeMfaClient(fail_code=True)

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        await flow.async_step_user({"email": "p@x.com", "password": "p"})

        result = await flow.async_step_2fa({"code": "00000", "resend": False})

        self.assertEqual("form", result["type"])
        self.assertEqual("2fa", result["step_id"])
        self.assertEqual("mfa_code_invalid", result["errors"]["base"])
        self.assertEqual("ADDHON-161", result["description_placeholders"]["error_code"])
        self.assertFalse(client.closed)  # kept open for the retry

    async def test_empty_code_reshows_without_submitting(self) -> None:
        client = _FakeMfaClient()

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        await flow.async_step_user({"email": "p@x.com", "password": "p"})

        result = await flow.async_step_2fa({"code": "  ", "resend": False})

        self.assertEqual("form", result["type"])
        self.assertEqual("mfa_code_invalid", result["errors"]["base"])
        self.assertEqual([], client.submitted)  # never submitted

    async def test_resend_re_sends_and_reshows(self) -> None:
        client = _FakeMfaClient()

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        await flow.async_step_user({"email": "p@x.com", "password": "p"})  # sent=1
        result = await flow.async_step_2fa({"code": "", "resend": True})

        self.assertEqual("form", result["type"])
        self.assertEqual("2fa", result["step_id"])
        self.assertEqual({}, result["errors"])
        self.assertEqual(2, client.sent)  # initial + resend
        self.assertEqual([], client.submitted)

    async def test_ciam_entry_does_not_resend_the_code_the_sign_in_sent(self) -> None:
        from custom_components.addhon.client.transport.ciam_protocol import CiamMfaContext

        client = _FakeMfaClient()

        async def challenge(hass, data, **kwargs):
            err = MFAChallengeRequired(CiamMfaContext(session_id="S1", code_verifier="V"))
            err.client = client
            raise err

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        result = await flow.async_step_user({"email": "p@x.com", "password": "p"})

        self.assertEqual("2fa", result["step_id"])
        self.assertEqual({}, result["errors"])
        self.assertEqual(0, client.sent)  # the authorize that asked for it sent it
        result = await flow.async_step_2fa({"code": "", "resend": True})
        self.assertEqual(1, client.sent)  # another code only when the user asks

    async def test_reauth_challenge_updates_entry(self) -> None:
        entry = _FakeEntry()
        client = _FakeMfaClient(refresh_token="RT-RE")

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(entry, source="reauth")
        await flow.async_step_reauth_confirm({"password": "newpass"})

        result = await flow.async_step_2fa({"code": "54321", "resend": False})

        self.assertEqual("abort", result["type"])
        self.assertEqual("reauth_successful", result["reason"])
        self.assertEqual(
            {"email": "person@example.com", "password": "newpass", "auth_backend": "ciam",
             "refresh_token": "RT-RE"},
            flow.calls["update"]["data"],
        )

    async def test_non_2fa_user_step_persists_refresh_token(self) -> None:
        async def ok(hass, data, **kwargs):
            return {"title": "x", "appliance_count": 1, "refresh_token": "RT-NEW"}

        self._patch_validate(ok)
        flow = _make_flow(_FakeEntry())
        result = await flow.async_step_user({"email": "p@x.com", "password": "pw"})

        self.assertEqual("create_entry", result["type"])
        self.assertEqual("RT-NEW", result["data"]["refresh_token"])

    async def test_async_remove_is_not_a_coroutine_function(self) -> None:
        # data_entry_flow calls flow.async_remove() WITHOUT awaiting it. As a coroutine
        # it was never executed: HA only logged "coroutine 'ConfigFlow.async_remove' was
        # never awaited" and the held 2FA client kept its loop/thread/session.
        from custom_components.addhon.config_flow import ConfigFlow

        self.assertFalse(asyncio.iscoroutinefunction(ConfigFlow.async_remove))

    async def _wait_closed(self, client, timeout: float = 2.0) -> bool:
        """Await a teardown that may have been handed to another thread."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not client.closed and loop.time() < deadline:
            await asyncio.sleep(0.01)
        return client.closed

    async def test_async_remove_never_closes_on_the_calling_thread(self) -> None:
        # The teardown waits on the client's dedicated loop and joins its thread, so even
        # when HA refuses BOTH of its schedulers it must not run here: HA's event loop
        # would stall for the whole teardown timeout.
        client = _FakeMfaClient()

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        await flow.async_step_user({"email": "p@x.com", "password": "p"})

        def _refuse(*args, **kwargs):
            raise RuntimeError("event loop is closed")

        flow.hass.async_create_task = _refuse
        flow.hass.async_add_executor_job = _refuse

        flow.async_remove()

        self.assertTrue(await self._wait_closed(client))
        self.assertNotEqual(
            threading.current_thread().name, client.closed_on_thread
        )
        self.assertIsNone(flow._mfa_client)

    async def test_async_remove_closes_the_client_without_hass(self) -> None:
        # The other fallback: async_remove() before self.hass is assigned has neither a
        # loop nor an executor, so the teardown must happen on the calling thread.
        client = _FakeMfaClient()

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        await flow.async_step_user({"email": "p@x.com", "password": "p"})
        del flow.hass

        flow.async_remove()

        self.assertTrue(await self._wait_closed(client))
        self.assertTrue(client.diagnostics_discarded)
        self.assertIsNone(flow._mfa_client)

    async def test_async_remove_closes_the_client_when_scheduling_fails(self) -> None:
        # A loop already going away (or any scheduling refusal) must not silently leak
        # the held client: the teardown then runs on the calling thread.
        client = _FakeMfaClient()

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        await flow.async_step_user({"email": "p@x.com", "password": "p"})

        def _refuse(coro, *args, **kwargs):
            raise RuntimeError("event loop is closed")

        flow.hass.async_create_task = _refuse
        flow.async_remove()  # falls back to the executor, never blocks the loop

        self.assertTrue(client.closed)
        self.assertTrue(client.diagnostics_discarded)
        self.assertIsNone(flow._mfa_client)

    async def test_async_remove_closes_abandoned_client(self) -> None:
        client = _FakeMfaClient()

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        await flow.async_step_user({"email": "p@x.com", "password": "p"})  # held client
        self.assertFalse(client.closed)
        flow.async_remove()  # HA removes the abandoned flow (SYNC call, never awaited)
        await asyncio.gather(*flow.hass.tasks)
        self.assertTrue(client.closed)
        self.assertTrue(client.diagnostics_discarded)

    async def test_teardown_clears_cached_mfa_form_data(self) -> None:
        # #9: the held _mfa_data (plaintext password) and _mfa_reauth_entry must be
        # dropped on teardown, not left reachable on the flow object.
        client = _FakeMfaClient()

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        await flow.async_step_user({"email": "p@x.com", "password": "secret-pw"})
        self.assertIsNotNone(flow._mfa_data)  # cached during the challenge
        flow.async_remove()
        await asyncio.gather(*flow.hass.tasks)
        self.assertIsNone(flow._mfa_data)
        self.assertIsNone(flow._mfa_reauth_entry)

    async def test_reentry_closes_previously_held_client(self) -> None:
        # Re-entering the user step while a prior challenge client is still held must
        # close the old client (no orphaned loop/thread/session).
        c1, c2 = _FakeMfaClient(), _FakeMfaClient()
        clients = iter([c1, c2])

        async def challenge(hass, data, **kwargs):
            raise _challenge(next(clients))

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        await flow.async_step_user({"email": "p@x.com", "password": "p"})  # holds c1
        self.assertFalse(c1.closed)
        await flow.async_step_user({"email": "p@x.com", "password": "p"})  # holds c2
        self.assertTrue(c1.closed)   # old client torn down
        self.assertFalse(c2.closed)  # new one held for the 2FA step

    async def test_no_challenge_state_aborts(self) -> None:
        flow = _make_flow(_FakeEntry())
        result = await flow.async_step_2fa({"code": "1"})
        self.assertEqual("abort", result["type"])
        self.assertEqual("mfa_no_challenge", result["reason"])

    async def test_send_failure_shows_error(self) -> None:
        client = _FakeMfaClient(send_raises=True)

        async def challenge(hass, data, **kwargs):
            raise _challenge(client)

        self._patch_validate(challenge)
        flow = _make_flow(_FakeEntry())
        result = await flow.async_step_user({"email": "p@x.com", "password": "p"})

        self.assertEqual("form", result["type"])
        self.assertEqual("2fa", result["step_id"])
        # the precise transient code surfaces, NOT a generic auth/credentials error
        self.assertEqual("mfa_send_failed", result["errors"]["base"])
        self.assertEqual("ADDHON-162", result["description_placeholders"]["error_code"])


if __name__ == "__main__":
    unittest.main()
