# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The forms of the extra reads of an air-to-water heat pump (AW, issue #158).

`transport/air_to_water_reads` sends them. Here is the one body they need, with the hOn
app's keys (2.30.7, apk2 decomp.txt), and what a diagnostics file shows of the answers:
one function per answer finds the part the app reads and reduces it. A value stays only
for a key the app itself reads, plus the date the statistics were stored, and for some
of those only in the form it must have; all else gives type and length (`dump_mask`). A
key name stays if it reads like a field, or, where the user's own names could be the
keys, if it is a known one. An answer in another form is reported as such, with the names
found, and never passes for an empty one.

Pure module: no request is made here.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ..dump_mask import (
    AW_SETUP_ATTRIBUTES,
    HIDDEN,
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
    """The body of the dashboard request, with the app's keys (@2056305-2056364).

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
    is under it. `named` are texts the user wrote, or a place: shown only when they are
    one of the app's own translation keys. `forms` holds, for a key of `shown`, the only
    form its value is shown in.

    Under a container of `keyed`, which could be keyed by what the user typed, a name
    outside `shown` and `named` is hidden, however much it looks like a field.
    """

    shown: re.Pattern[str]
    named: frozenset[str] = frozenset()
    forms: Mapping[str, re.Pattern[str]] = field(default_factory=dict)
    keyed: frozenset[str] = frozenset()

    def knows(self, name: Any) -> bool:
        return isinstance(name, str) and (
            name in self.named or self.shown.fullmatch(name) is not None
        )


# The names the app gives a zone or a room before the user does: its placeholders and the
# room categories. Not any `ATW.` text, which a user could have typed as well.
_APP_TEXT_KEY = re.compile(
    r"ATW\.(?:ZONES|ROOMS)\.[A-Z]+_PLACEHOLDER|ATW\.ROOMS\.CATEGORY\.[A-Z0-9_]+"
)
# Any translation key: `ATW.ERRORS.E7`, `ROBOT_CMD&CTRL.DASHBOARD.HISTORY`.
_TEXT_KEY = re.compile(r"[A-Z0-9_&]+(?:\.[A-Z0-9_&]+)+")
_MOMENT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:[ T][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:?[0-9]{2})?)?"
)
_ERROR_CODE = re.compile(r"[0-9A-Za-z]{1,6}")
_ID = re.compile(r"[0-9]{1,4}|zone[0-9]{0,2}")
# `ZoneType` is a digit (@1069871-1069880); a room's type can be a text key.
_TYPE = re.compile(r"[0-9]{1,4}|" + _APP_TEXT_KEY.pattern)

_STATISTICS_KEYS = _Keys(
    # `stats.<series>.{H,D,M,Y}`; the app names seven series (@2305147-2305165).
    # `storageDate` is the one shown key the app does not read: it tells how often the
    # cloud updates the series.
    re.compile(
        r"stats|[A-Za-z]{1,40}(?:EnergyConsumption|HeatProduction)|[HDMY]|storageDate"
    ),
    forms={"storageDate": _MOMENT},
)
_ERROR_KEYS = _Keys(
    # @1068445-1068455, @2666274-2666367, @4515613-4515645.
    re.compile(r"currentError|errorLogs|records|errorCode|title|titleKey|createdAt"),
    forms={"errorCode": _ERROR_CODE, "title": _TEXT_KEY, "titleKey": _TEXT_KEY},
)
# The parameters a programmed command can carry (@4623076-4623147 and the AW writes).
_COMMAND_KEYS = (
    r"machMode|onOffStatus|tempSel(?:Dhw|Pool|Z[0-9]|TempCon[0-9]{1,2})"
    r"|(?:onOffStatus|mode|fanSpeed)TempCon[0-9]{1,2}"
)
_KEYED = frozenset({"scheduling", "data", "zones", "rooms"})
SCHEDULE_KEYS = _Keys(
    # The weekly schedule of the zones as the app saves it (`getPayload`,
    # @4519413-4519590) and the one of the whole unit (@4622836-4622917), then what the
    # app only reads (@4518280-4518359, @4518622, @4518890-4518970). The rooms a
    # schedule drives are in `zones[0].zoneN.rooms`. `timezone` is a position.
    re.compile(
        r"scheduling|active|once|period|startDate|endDate|timeSlots|startTime|endTime"
        r"|temperature|weekType|days|day|thermostatList|intensity|zones|zone[0-9]"
        r"|rooms|id|zoneId|roomId|isWaterTank|command|createdAt|updatedAt|"
        + _COMMAND_KEYS
    ),
    frozenset({"name", "zoneName", "roomName", "category", "timezone", "PK", "SK"}),
    dict.fromkeys(("id", "zoneId", "roomId", "thermostatList"), _ID),
    _KEYED,
)
ZONE_KEYS = _Keys(
    # @2057069-2057102, @1066110-1066256, @2668882-2669151.
    re.compile(
        r"success|payload|data|zones|zone[0-9]{0,2}|rooms|id|zoneId|roomId|idZone|type"
        r"|zoneType"
    ),
    frozenset({"name", "zoneName", "roomName", "category"}),
    {
        **dict.fromkeys(("id", "zoneId", "roomId", "idZone"), _ID),
        **dict.fromkeys(("type", "zoneType"), _TYPE),
    },
    _KEYED,
)

_MAX_ITEMS = 60
_MAX_DEPTH = 8


def reduced(
    value: Any,
    keys: _Keys,
    *,
    shown: bool = True,
    form: re.Pattern[str] | None = None,
    keyed: bool = False,
    depth: int = 0,
) -> Any:
    """`value` with the names and the values `keys` allows.

    `shown`, `form` and `keyed` are what the container above says of this value.
    """
    if isinstance(value, (Mapping, list, tuple)) and depth >= _MAX_DEPTH:
        return shape(value)
    if isinstance(value, Mapping):

        def _item(name: Any, item: Any) -> Any:
            known = shown and keys.knows(name)
            return reduced(
                item,
                keys,
                shown=known and (name not in keys.named or isinstance(item, str)),
                form=_APP_TEXT_KEY if name in keys.named else keys.forms.get(name),
                keyed=keyed or name in keys.keyed,
                depth=depth + 1,
            )

        items = list(value.items())
        out = masked(
            items[:_MAX_ITEMS],
            _item,
            lambda name: HIDDEN if keyed and not keys.knows(name) else safe_name(name),
        )
        if len(items) > _MAX_ITEMS:
            out["omitted_keys"] = len(items) - _MAX_ITEMS
        return out
    if isinstance(value, (list, tuple)):
        if not value:
            return []
        below = {"form": form, "keyed": keyed, "depth": depth + 1}
        if not shown:
            # The form of one item is enough where no value is shown.
            return {**shape(value), "first": reduced(value[0], keys, shown=False, **below)}
        rows = [reduced(item, keys, **below) for item in value[:_MAX_ITEMS]]
        if len(value) > _MAX_ITEMS:
            rows.append({"omitted_items": len(value) - _MAX_ITEMS})
        return rows
    if form is not None and (isinstance(value, bool) or not form.fullmatch(str(value))):
        return shape(value)
    return clear(value) if shown else shape(value)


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
    """`payload.payload` or `payload`, as the app reads it (@3210620-3210664)."""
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
