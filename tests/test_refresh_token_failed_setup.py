# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A refresh token renewed by a setup that then fails is kept (owner's decision of
2026-12-01, C1-1).

`entry.data` got the rotated token only after a successful setup or poll. A setup that
renewed the token and failed afterwards (the appliance list, the first poll) lost it with
the closed session, and the next attempt started from a token the rotation had consumed.
"""
from __future__ import annotations

import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _golden import install_stubs  # noqa: E402

install_stubs()

from custom_components import addhon  # noqa: E402
from custom_components.addhon.hon_client import HonClient  # noqa: E402


class SeedTest(unittest.TestCase):
    """The client keeps the token a failed setup held, past the close."""

    class _Session:
        def __init__(self, token: str) -> None:
            self.refresh_token = ""
            self._token = token

        async def __aenter__(self):
            self.refresh_token = self._token  # the renewal succeeded
            raise RuntimeError("hOn server error (status 503)")  # then the list failed

    def _client(self, renewed: str) -> HonClient:
        import custom_components.addhon.client.factory as factory

        original = factory.create_session
        factory.create_session = lambda email, password, **kw: self._Session(renewed)
        self.addCleanup(setattr, factory, "create_session", original)
        client = HonClient(email="e@x", password="p", refresh_token="stored")
        client._start_hon_loop = lambda: None
        client._run_on_hon_loop = lambda coro, timeout=None: asyncio.run(coro)

        def close() -> None:
            client._hon_instance = None  # what the real close does to the session

        client._close_sync = close
        return client

    def test_a_renewed_token_outlives_the_failed_setup(self) -> None:
        client = self._client("rotated")
        with self.assertRaises(RuntimeError):
            client.setup_sync()
        self.assertEqual("", client.refresh_token)  # the session is gone
        self.assertEqual("rotated", client.refresh_token_seed)

    def test_no_renewal_keeps_the_stored_token(self) -> None:
        client = self._client("")
        with self.assertRaises(RuntimeError):
            client.setup_sync()
        self.assertEqual("stored", client.refresh_token_seed)


class _Entries:
    def __init__(self) -> None:
        self.writes: list[dict] = []

    def async_update_entry(self, entry, data=None) -> None:
        self.writes.append(data)
        entry.data = data


class _Entry:
    entry_id = "entry-1"
    title = "Account"
    options: dict = {}

    def __init__(self) -> None:
        self.data = {"email": "user@example.com", "password": "secret",
                     "refresh_token": "stored"}


class _Hass:
    config = types.SimpleNamespace(language="en")

    def __init__(self) -> None:
        self.data: dict = {}
        self.config_entries = _Entries()

    async def async_add_executor_job(self, target, *args):
        return target(*args)


class _Store:
    def __init__(self, _hass, _entry_id) -> None:
        return None

    async def async_load(self) -> dict:
        return {}

    async def async_sync(self, _client) -> None:
        return None


def _client_class(seed: str, setup_error: Exception | None):
    class Client:
        def __init__(self, **_kwargs) -> None:
            self.refresh_token = ""  # closed: no live session
            self.refresh_token_seed = seed

        def setup_sync(self) -> None:
            if setup_error is not None:
                raise setup_error

        async def async_close(self) -> None:
            return None

    return Client


class SetupEntryTest(unittest.IsolatedAsyncioTestCase):
    """`async_setup_entry` writes the kept token on both failure branches."""

    async def _setup(self, seed, setup_error=None, coordinator_error=None):
        hass, entry = _Hass(), _Entry()

        class FailingCoordinator:
            def __init__(self, *_args, **_kwargs) -> None:
                raise coordinator_error

        patches = [
            patch.object(addhon, "_async_register_services"),
            patch.object(addhon, "_apply_debug_options"),
            patch("custom_components.addhon.hon_client.HonClient",
                  _client_class(seed, setup_error)),
            patch("custom_components.addhon.command_catalog_store.CommandCatalogStore",
                  _Store),
        ]
        if coordinator_error is not None:
            patches.append(patch.object(addhon, "DataUpdateCoordinator", FailingCoordinator))
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        with self.assertRaises(Exception):
            await addhon.async_setup_entry(hass, entry)
        return hass, entry

    async def test_a_failed_client_setup_keeps_the_renewed_token(self) -> None:
        hass, entry = await self._setup("rotated", RuntimeError("hOn server error"))
        self.assertEqual("rotated", entry.data["refresh_token"])
        self.assertEqual(1, len(hass.config_entries.writes))

    async def test_a_failed_first_refresh_keeps_the_renewed_token(self) -> None:
        hass, entry = await self._setup("rotated", coordinator_error=RuntimeError("boom"))
        self.assertEqual("rotated", entry.data["refresh_token"])

    async def test_an_unchanged_token_writes_nothing(self) -> None:
        hass, entry = await self._setup("stored", RuntimeError("hOn server error"))
        self.assertEqual([], hass.config_entries.writes)

    async def test_no_token_writes_nothing(self) -> None:
        hass, entry = await self._setup("", RuntimeError("hOn server error"))
        self.assertEqual([], hass.config_entries.writes)
        self.assertEqual("stored", entry.data["refresh_token"])


if __name__ == "__main__":
    unittest.main()
