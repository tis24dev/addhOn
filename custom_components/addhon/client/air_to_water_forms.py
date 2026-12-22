# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The forms of the extra reads of an air-to-water heat pump (AW, issue #158).

`transport/air_to_water_reads` sends them. Here is the one body they need, with the hOn
app's keys (2.30.7, apk2 decomp.txt), and what a diagnostics file shows of the answers:
one function per answer finds the part the app reads and reduces it. Every key name stays, the value only for
the keys the app itself reads; a key it does not read, a name the user typed and an
account id give type and length (`dump_mask`). An answer in another form is reported as
such, with the names found, and never passes for an empty one.

Pure module: no request is made here.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..dump_mask import (
    AW_SETUP_ATTRIBUTES,
    attribute_block,
    clear,
    masked,
    safe_name,
    shape,
)

# The reads, as the file names them.
APPLIANCE = "appliance"
STATISTICS = "statistics"
ERROR_LOG = "error_log"
SCHEDULE = "schedule"
ZONES = "zones"

# In place of an answer: an HTTP status outside 2xx, and a success that was not JSON.
REFUSED = object()
NOT_JSON = object()


def dashboard_body(appliance: Any, country: str, device_id: str) -> dict[str, Any]:
    """The body of the dashboard request, with the app's keys (@2056280-2056394).

    A key the appliance list does not carry is left out, as `JSON.stringify` drops the
    app's undefined ones; `brand` is the app's `capitalizeFirstLetter(brand || '')`.
    `device_id` is the one addhOn already gives `view/appliance-list`, where the app
    sends the id of the phone's installation.
    """
    info = appliance.info if isinstance(appliance.info, dict) else {}
    brand = str(info.get("brand") or "")
    listed = ("connectivity", "exclusive", "series", "seriesVersion")
    return {
        "applianceType": appliance.appliance_type,
        "brand": brand[:1].upper() + brand[1:],
        "macAddress": appliance.mac_address,
        **{name: info[name] for name in listed if name in info},
        "country": country,
        "deviceId": device_id,
        "isDemoMode": False,
    }


# --- The answers ---------------------------------------------------------------------


@dataclass(frozen=True)
class _Keys:
    """The keys of one answer whose value is shown, containers included.

    A key outside `shown` gives the type and length of its value, and so does all that
    is under it. `named` are texts the user wrote: shown only when they are one of the
    app's own translation keys.
    """

    shown: re.Pattern[str]
    named: frozenset[str] = frozenset()


# The names the app gives a zone or a room before the user does (`ATW.ZONES.NAME_...`).
_APP_TEXT_KEY = re.compile(r"ATW(?:\.[A-Z0-9_]+)+")

_STATISTICS_KEYS = _Keys(
    # `stats.<series>.{H,D,M,Y}`; the app names seven series (@2305140-2305160).
    re.compile(r"stats|[A-Za-z]{1,40}(?:EnergyConsumption|HeatProduction)|[HDMY]")
)
_ERROR_KEYS = _Keys(
    # @1068445-1068455, @2666274-2666420, @4515600-4515640.
    re.compile(r"currentError|errorLogs|records|errorCode|title|titleKey|createdAt")
)
# The parameters a programmed command can carry (@4622800-4623150 and the AW writes).
_COMMAND_KEYS = (
    r"machMode|onOffStatus|tempSel(?:Dhw|Pool|Z[0-9]|TempCon[0-9]{1,2})"
    r"|(?:onOffStatus|mode|fanSpeed)TempCon[0-9]{1,2}"
)
SCHEDULE_KEYS = _Keys(
    # @4518280-4518362, @4622800-4622930. `timezone` is a position and stays out.
    re.compile(
        r"scheduling|active|once|period|startDate|endDate|timeSlots|startTime|endTime"
        r"|temperature|weekType|days|day|thermostatList|intensity|zone[0-9]|zoneId"
        r"|roomId|command|createdAt|updatedAt|" + _COMMAND_KEYS
    ),
    frozenset({"name", "zoneName", "roomName"}),
)
ZONE_KEYS = _Keys(
    # @2057069-2057109, @1066080-1066290, @2668860-2669160.
    re.compile(
        r"success|payload|data|zones|zone[0-9]{0,2}|rooms|id|zoneId|roomId|idZone|type"
        r"|zoneType"
    ),
    frozenset({"name", "zoneName", "roomName", "category"}),
)

_MAX_ITEMS = 60
_MAX_DEPTH = 8


def reduced(value: Any, keys: _Keys, *, shown: bool = True, depth: int = 0) -> Any:
    """`value` with every name kept and only the values `keys` allows."""
    if isinstance(value, Mapping):
        if depth >= _MAX_DEPTH:
            return shape(value)
        items = list(value.items())
        out = masked(
            items[:_MAX_ITEMS],
            lambda name, item: _reduce_item(name, item, keys, shown, depth),
            safe_name,
        )
        if len(items) > _MAX_ITEMS:
            out["omitted_keys"] = len(items) - _MAX_ITEMS
        return out
    if isinstance(value, (list, tuple)):
        if depth >= _MAX_DEPTH:
            return shape(value)
        if not value:
            return []
        if not shown:
            # The form of one item is enough where no value is shown.
            first = reduced(value[0], keys, shown=False, depth=depth + 1)
            return {**shape(value), "first": first}
        rows = [reduced(item, keys, depth=depth + 1) for item in value[:_MAX_ITEMS]]
        if len(value) > _MAX_ITEMS:
            rows.append({"omitted_items": len(value) - _MAX_ITEMS})
        return rows
    return clear(value) if shown else shape(value)


def _reduce_item(name: Any, value: Any, keys: _Keys, shown: bool, depth: int) -> Any:
    if name in keys.named:
        if shown and isinstance(value, str) and _APP_TEXT_KEY.fullmatch(value):
            return clear(value)
        return reduced(value, keys, shown=False, depth=depth + 1)
    allowed = shown and isinstance(name, str) and keys.shown.fullmatch(name) is not None
    return reduced(value, keys, shown=allowed, depth=depth + 1)


def _found(node: Any) -> Any:
    """What was there instead of the expected form: key names, or type and length."""
    if not isinstance(node, Mapping):
        return shape(node) if node is not None else {"type": "null"}
    names = sorted(safe_name(name) for name in node)
    out: dict[str, Any] = {"type": "object", "keys": names[:_MAX_ITEMS]}
    if len(names) > _MAX_ITEMS:
        out["omitted_keys"] = len(names) - _MAX_ITEMS
    return out


class _Unexpected(Exception):
    """An answer in another form than the one the app reads."""

    def __init__(self, at: str, node: Any) -> None:
        super().__init__(at)
        self.at = at
        self.found = _found(node)


def _descend(body: Any, *path: str) -> Mapping[str, Any]:
    """The mapping at `path`, or `_Unexpected` naming the last place reached."""
    node, at = body, "root"
    for step in path:
        if not isinstance(node, Mapping) or step not in node:
            raise _Unexpected(at, node)
        node, at = node[step], step if at == "root" else f"{at}.{step}"
    if not isinstance(node, Mapping):
        raise _Unexpected(at, node)
    return node


def _appliance_answer(body: Any) -> dict[str, Any]:
    """`payload.appliance.attributes` alone, under the rule of the appliance list's."""
    appliance = _descend(body, "payload", "appliance")
    block = attribute_block(appliance)
    if block["state"] == "absent":
        raise _Unexpected("payload.appliance", appliance)
    if block["state"] == "unexpected":
        raise _Unexpected("payload.appliance.attributes", appliance["attributes"])
    return {"data": {"attributes": block}}


def _statistics_answer(body: Any) -> dict[str, Any]:
    """`payload.payload` or `payload`, as the app reads it (@3210622-3210672)."""
    payload, at = _descend(body, "payload"), "payload"
    if isinstance(payload.get("payload"), Mapping) and payload["payload"]:
        payload, at = payload["payload"], "payload.payload"
    if not isinstance(payload.get("stats"), Mapping):
        raise _Unexpected(at, payload)
    return {"at": at, "data": reduced(payload, _STATISTICS_KEYS)}


def _error_log_answer(body: Any) -> dict[str, Any]:
    root = _descend(body)
    expected = ("currentError", "errorLogs")
    present = {name: root[name] for name in expected if name in root}
    if not present:
        raise _Unexpected("root", root)
    missing = [name for name in expected if name not in present]
    return {
        **({"missing": missing} if missing else {}),
        "data": reduced(present, _ERROR_KEYS),
    }


def _schedule_answer(body: Any) -> dict[str, Any]:
    root = _descend(body)
    if "scheduling" not in root:
        raise _Unexpected("root", root)
    return {"data": reduced({"scheduling": root["scheduling"]}, SCHEDULE_KEYS)}


def _zones_answer(body: Any) -> dict[str, Any]:
    """The module `airToWaterConfiguration`; of the others, the names at most."""
    modules = _descend(body, "modules")
    module = _descend(body, "modules", "airToWaterConfiguration")
    kept = {name: module[name] for name in ("success", "payload") if name in module}
    if "payload" not in kept:
        raise _Unexpected("modules.airToWaterConfiguration", module)
    return {"data": reduced(kept, ZONE_KEYS), "modules": _found(modules)["keys"]}


_ANSWERS = {
    APPLIANCE: _appliance_answer,
    STATISTICS: _statistics_answer,
    ERROR_LOG: _error_log_answer,
    SCHEDULE: _schedule_answer,
    ZONES: _zones_answer,
}


def outcome_of(name: str, body: Any) -> dict[str, Any]:
    """The outcome of the read `name` that got `body`, its reduction included."""
    if body is REFUSED:
        return {"outcome": "refused"}
    odd = {"outcome": "unexpected_shape"}
    if body is NOT_JSON:
        return {**odd, "at": "root", "found": {"type": "not_json"}}
    try:
        return {"outcome": "ok", **_ANSWERS[name](body)}
    except _Unexpected as unexpected:
        return {**odd, "at": unexpected.at, "found": unexpected.found}


def setup_attribute_sources(
    appliance_list: Mapping[str, Any], read: Mapping[str, Any]
) -> dict[str, dict[str, str]]:
    """For each setup attribute, whether the appliance list and the read carry it.

    `appliance_list` is that source's `attribute_block`, `read` the outcome of
    `retrieve-appliance`. With no answer it says "not_read", with one in another form
    "unexpected_shape", never "absent".
    """
    outcome = read.get("outcome")
    if outcome == "ok":
        answered = read["data"]["attributes"]
    else:
        answered = "unexpected_shape" if outcome == "unexpected_shape" else "not_read"
    return {
        name: {
            "appliance_list": _presence(appliance_list, name),
            "retrieve_appliance": (
                answered if isinstance(answered, str) else _presence(answered, name)
            ),
        }
        for name in AW_SETUP_ATTRIBUTES
    }


def _presence(block: Mapping[str, Any], name: str) -> str:
    values = block["values"]
    if name not in values:
        return "absent"
    if values[name] is None:
        return "null"
    return "empty" if values[name] == "" else "present"
