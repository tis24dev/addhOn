# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The extra reads of an air-to-water heat pump for a diagnostics file (issue #158).

Five requests the hOn app makes for an AW (2.30.7, apk2 decomp.txt) and addhOn does
not. They run in this order, only while a diagnostics file is being built, and nothing
else uses them:

    GET  commands/v1/retrieve-appliance/{mac}        @594571-594582
    GET  statistics/v1/retrieve                      @3333835-3333916
    GET  commands/v1/error-log/{mac}                 @3369373-3369390
    GET  cron/v1/air-to-water/schedule/{mac}         @3316758-3316791
    POST unified-api/v1/view/appliance-dashboard     @3370063-3370085

Each is sent once with the tokens already held (`HonConnection.send_once`): a refusal
is an answer to write down, never a reason to renew or to sign in. No body leaves this
module: what does is an outcome and the reduction `air_to_water_forms` makes.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

from .. import budget
from ..air_to_water_forms import (
    APPLIANCE,
    ERROR_LOG,
    NOT_JSON,
    REFUSED,
    SCHEDULE,
    STATISTICS,
    ZONES,
    dashboard_body,
    outcome_of,
)
from .device import MOBILE_ID
from .tokens import token_country
from .values import API_URL

_LOGGER = logging.getLogger(__name__)

# In the order they are sent.
_PATHS = {
    APPLIANCE: "commands/v1/retrieve-appliance/{mac}",
    STATISTICS: "statistics/v1/retrieve",
    ERROR_LOG: "commands/v1/error-log/{mac}",
    SCHEDULE: "cron/v1/air-to-water/schedule/{mac}",
    ZONES: "unified-api/v1/view/appliance-dashboard",
}
READS = tuple(_PATHS)

# Outcomes of one read:
#   ok                the answer had the form the app reads; `data` is its reduction
#   unexpected_shape  a success in another form; `at` and `found` say what came
#   refused           any other HTTP status
#   transport_error   no usable answer: `error` names it, `status` if one had come
#   not_run           never sent; `reason` says why


def all_not_run(reason: str) -> dict[str, dict[str, Any]]:
    """Every read marked as never sent: also what a caller starts from."""
    return {name: {"outcome": "not_run", "reason": reason} for name in READS}


def _withheld(name: str, connection: Any) -> str | None:
    """Why the request `name` cannot be sent now, None when it can.

    Asked before each one: a sign-in under way elsewhere leaves no token for a while.
    """
    auth = connection.auth
    if not (auth.cognito_token and auth.id_token):
        return "no_tokens"
    if name == ZONES and token_country(auth.id_token) is None:
        return "no_country_in_token"
    return None


async def _read(name: str, connection: Any, appliance: Any, row: dict[str, Any]) -> None:
    """Send the request `name` and turn `row` into its outcome."""
    mac = appliance.mac_address
    method, sent = "get", {}
    if name == STATISTICS:
        sent["params"] = {"applianceType": appliance.appliance_type, "macAddress": mac}
    elif name == ZONES:
        method, sent["json"] = "post", dashboard_body(
            appliance,
            token_country(connection.auth.id_token),
            connection.device.mobile_id or MOBILE_ID,
        )
    url = f"{API_URL}/{_PATHS[name]}".format(mac=quote(mac, safe=":"))
    try:
        async with connection.send_once(method, url, **sent) as response:
            row["status"] = response.status
            if 200 <= response.status < 300:
                try:
                    body = await response.json(content_type=None)
                except ValueError:
                    body = NOT_JSON
            else:
                body = REFUSED
    except Exception as error:  # noqa: BLE001 - every failure is an outcome to report
        # The class name only: the message of an aiohttp error carries the URL.
        row["error"] = "timeout" if isinstance(error, TimeoutError) else type(error).__name__
        return
    del row["error"]
    row.update(outcome_of(name, body))


async def read_air_to_water(
    connection: Any, appliance: Any, results: dict[str, dict[str, Any]]
) -> None:
    """Run the five reads in order, writing each outcome into `results` as it comes.

    `results` belongs to the caller, so what was read before a cancellation is not
    lost. The series stops at the first 429 and when `budget.AW_READS` is spent.
    """
    results.update(all_not_run("not_reached"))
    clock = asyncio.get_running_loop().time
    deadline = clock() + budget.AW_READS
    stopped = None
    for name in READS:
        left = deadline - clock()
        if left <= 0:
            stopped = stopped or "time_budget_spent"
        if reason := stopped or _withheld(name, connection):
            results[name] = {"outcome": "not_run", "reason": reason}
            continue
        # In place while the request is out: what a cancellation leaves behind.
        row = results[name] = {
            "outcome": "transport_error", "status": None, "error": "interrupted"
        }
        try:
            async with asyncio.timeout(min(budget.AW_READ, left)):
                await _read(name, connection, appliance, row)
        except TimeoutError:
            row["error"] = "timeout"
        if row["status"] == 429:
            stopped = "rate_limited"
    _LOGGER.debug(
        "Air-to-water reads: %s",
        {name: (row["outcome"], row.get("status")) for name, row in results.items()},
    )
