# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What of a cloud mapping a public diagnostics file may show in clear (issue #158).

`diagnostics._TO_REDACT` names the keys to hide, which is enough for data whose keys
are known. The appliance-level attributes are not that: `userId`, an account id, sits
among them in the hOn app's own sample appliances. So the rule here is the opposite
one, a list of the keys whose VALUE may be shown. Every other key keeps its name and
gives the type and the length of its value. Null and "" carry nothing and stay.

A name can be a value too: one shaped like a MAC address, separators or not, is hidden.

Pure module: no Home Assistant and no aiohttp import, so the transport can use it.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

HIDDEN = "***"

# The attributes the hOn app reads to decide zones, domestic hot water and modes of an
# air-to-water heat pump (apk2 decomp.txt:2315990-2316160, 2671768-2671795).
AW_SETUP_ATTRIBUTES = ("configSetup", "zone1Type", "zone2Type", "dhwType")

# The appliance-level attributes shown in clear: the four above, and the platform keys
# seen so far that are a version or a type (a real heat-pump water heater, and the
# appliances in the app's own sample, decomp.txt:3235659). Left out on purpose from the
# same two sources: `userId`, the two endpoints, `lang`, and `dictionaryId`,
# `eppParserSet` and `test`, which are none of the two.
CLEAR_ATTRIBUTES = frozenset(
    {
        *AW_SETUP_ATTRIBUTES,
        "acuVersion",
        "chipset",
        "fwLabel",
        "idfVersion",
        "kernelVersion",
        "series",
        "uiVersion",
        "windType",
    }
)

# A MAC in a key name: any run of twelve hex digits, whatever separates the pairs.
_MAC_NAME_RE = re.compile(r"[0-9A-Fa-f]{2}(?:[\s:._-]?[0-9A-Fa-f]{2}){5}")
# A MAC in a value shown in clear. Tighter, because dates and versions are shown: one
# separator throughout, three groups of four, or an unbroken run (twelve digits, or
# twelve and more hex digits with a letter among them).
_MAC_VALUE_RE = re.compile(
    r"[0-9A-Fa-f]{2}([\s:._-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}"
    r"|(?<![0-9A-Za-z])[0-9A-Fa-f]{4}([:.-])[0-9A-Fa-f]{4}\2[0-9A-Fa-f]{4}(?![0-9A-Za-z])"
    r"|(?=[0-9]*[A-Fa-f])[0-9A-Fa-f]{12,}"
    r"|(?<![0-9])[0-9]{12}(?![0-9])"
)
# What a field name looks like: `airToWaterConfiguration`, `zone1`, `D`.
_FIELD_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,39}")
_LONG_NUMBER_RE = re.compile(r"[0-9]{5}")
# Longer than any version, type, code or date these blocks show.
_CLEAR_MAX_CHARS = 64


def shape(value: Any) -> Any:
    """The type and length of a value, never the value; null and "" as they are."""
    if value is None or value == "":
        return value
    if isinstance(value, bool):
        return {"type": "bool"}
    if isinstance(value, (int, float)):
        return {"type": type(value).__name__, "len": len(str(value))}
    if isinstance(value, str):
        return {"type": "str", "len": len(value)}
    if isinstance(value, Mapping):
        return {"type": "object", "len": len(value)}
    if isinstance(value, (list, tuple)):
        return {"type": "list", "len": len(value)}
    return {"type": "other"}


def clear(value: Any) -> Any:
    """A scalar in clear, its MAC addresses hidden; anything else as its `shape`."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str) and len(value) <= _CLEAR_MAX_CHARS and "@" not in value:
        return _MAC_VALUE_RE.sub(HIDDEN, value)
    return shape(value)


def visible_name(name: Any) -> str:
    """A key name as the dump may print it."""
    text = str(name)
    return HIDDEN if _MAC_NAME_RE.search(text) else text


def safe_name(name: Any) -> str:
    """A key name of a cloud answer, hidden unless it reads like a field name.

    Stricter than `visible_name`: an answer can be keyed by an id or by a name somebody
    typed, which the attributes of an appliance are not.
    """
    text = visible_name(name)
    if _FIELD_NAME_RE.fullmatch(text) and not _LONG_NUMBER_RE.search(text):
        return text
    return HIDDEN


def masked(
    pairs: Iterable[tuple[Any, Any]],
    value_fn: Callable[[Any, Any], Any],
    name_fn: Callable[[Any], str] = visible_name,
) -> dict[str, Any]:
    """{shown name: value_fn(name, value)}, two hidden names kept apart."""
    out: dict[str, Any] = {}
    for name, value in pairs:
        label = base = name_fn(name)
        count = 1
        while label in out and base == HIDDEN:
            count += 1
            label = f"{HIDDEN} {count}"
        out[label] = value_fn(name, value)
    return out


def attribute_rows(raw: Any) -> list[tuple[Any, Any]] | None:
    """The (name, value) pairs of an appliance's `attributes`, None if it has none.

    The cloud sends a list of `{parName, parValue}` rows, or a mapping; the engine
    keeps the mapping (`HonAppliance.__init__`).
    """
    if isinstance(raw, Mapping):
        return list(raw.items())
    if isinstance(raw, (list, tuple)):
        rows = [
            (row["parName"], row.get("parValue"))
            for row in raw
            if isinstance(row, Mapping) and row.get("parName")
        ]
        return rows if rows or not raw else None
    return None


def attribute_block(container: Any) -> dict[str, Any]:
    """`container["attributes"]` for the dump: its state, its form and its values.

    `state` tells apart no such key ("absent"), a null, an empty container, a readable
    one ("present") and anything else ("unexpected").
    """
    if not isinstance(container, Mapping) or "attributes" not in container:
        return {"state": "absent", "values": {}}
    raw = container["attributes"]
    if raw is None:
        return {"state": "null", "values": {}}
    rows = attribute_rows(raw)
    if rows is None:
        return {"state": "unexpected", "found": shape(raw), "values": {}}
    return {
        "state": "present" if rows else "empty",
        "form": "object" if isinstance(raw, Mapping) else "list",
        "values": masked(
            rows,
            lambda name, value: (
                clear(value)
                if isinstance(name, str) and name in CLEAR_ATTRIBUTES
                else shape(value)
            ),
        ),
    }
