# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What of a cloud mapping a public diagnostics file may show in clear (issue #158).

`diagnostics._TO_REDACT` names the keys to hide, which is enough for data whose keys
are known. The appliance-level attributes are not that: `userId`, an account id, sits
among them in the hOn app's own sample appliances. So the rule here is the opposite
one, a list of the keys whose VALUE may be shown. Every other key keeps its name and
gives the type and the length of its value. Null and "" carry nothing and stay.

A name can be a value too: one shaped like a MAC address, separators or not, or holding
an "@" is hidden.

`catalog` is the exception that goes the other way round: a command catalog is the
vendor's, hundreds of known names, so there the names that identify somebody are the
ones left out.

Pure module: no Home Assistant and no aiohttp import, so the transport can use it.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from .debug_utils import _is_identity_key

HIDDEN = "***"

# The attributes the hOn app reads to decide zones, domestic hot water and modes of an
# air-to-water heat pump (apk2 decomp.txt:2315990-2316160, 2671768-2671795).
AW_SETUP_ATTRIBUTES = ("configSetup", "zone1Type", "zone2Type", "dhwType")

# The appliance-level attributes shown in clear: the four above, the others the app reads
# there for an AW (the tanks @4612379-4612451, and @2318378-2318398; the shadow can carry
# them too), and the platform keys seen so far that are a version or a type (a real
# heat-pump water heater, and the appliances in the app's own sample, @3235659). Left out
# on purpose from the same two sources: `userId`, the two endpoints, `lang`, and
# `dictionaryId`, `eppParserSet` and `test`, which are none of the two.
CLEAR_ATTRIBUTES = frozenset(
    {
        *AW_SETUP_ATTRIBUTES,
        "auxiliaryHeatSource",
        "bufferTankStatus",
        "dhwTankHeaterStatus",
        "tempDeltaDhw",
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
# separator throughout, three groups of four, two of six, or an unbroken run (twelve
# digits, or twelve and more hex digits with a letter among them).
_MAC_VALUE_RE = re.compile(
    r"[0-9A-Fa-f]{2}([\s:._-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}"
    r"|(?<![0-9A-Za-z])[0-9A-Fa-f]{4}([:.-])[0-9A-Fa-f]{4}\2[0-9A-Fa-f]{4}(?![0-9A-Za-z])"
    r"|(?<![0-9A-Za-z])[0-9A-Fa-f]{6}[\s:._-][0-9A-Fa-f]{6}(?![0-9A-Za-z])"
    r"|(?=[0-9]*[A-Fa-f])[0-9A-Fa-f]{12,}"
    r"|(?<![0-9])(?<![0-9][.,])[0-9]{12}(?![0-9])"
)
# Twelve digits that are no address: all zeros, and the compact date and time the cloud
# uses in places ('202611031400').
_NO_MAC_RE = re.compile(
    r"0+|20[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])(?:[01][0-9]|2[0-3])[0-5][0-9]"
)
# An error register is a mask of bits in hex digits, and gets as long as a MAC: a washer
# sent '100000000000' (issue #138). Both halves must hold: the whole name one of the
# registers seen (the dumps, our tables, and the room thermostats of the app), and the
# whole value hex digits. A text about an error is neither. What cannot be told apart is
# a MAC without separators sent as the register itself.
_ERROR_REGISTER_RE = re.compile(
    r"errors?|(?:WM|TD)errors|errorZ[1-6]|errorProbe[12]|errorsTempCon(?:[1-9]|1[0-6])"
)
_BIT_MASK_RE = re.compile(r"[0-9A-Fa-f]+")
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


def without_mac(value: Any, name: Any = "", sent: str | None = None) -> Any:
    """A scalar the dump prints under `name`, less the MAC addresses in it.

    `sent` is the text the cloud sent, where printing it lost something: a MAC of
    digits alone becomes a number, and a number has no leading zeros.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, float):
        if not value.is_integer():
            return value
        text = str(int(value))
    else:
        text = str(value)
    text = text if sent is None else sent
    if (
        isinstance(name, str)
        and _ERROR_REGISTER_RE.fullmatch(name)
        and _BIT_MASK_RE.fullmatch(text)
    ):
        return value
    if _hide_macs(text) == text:
        return value
    return _hide_macs(value) if isinstance(value, str) else HIDDEN


def _hide_macs(text: str) -> str:
    return _MAC_VALUE_RE.sub(
        lambda found: found[0] if _NO_MAC_RE.fullmatch(found[0]) else HIDDEN, text
    )


def clear(value: Any, name: Any = "") -> Any:
    """A scalar in clear, its MAC addresses hidden; anything else as its `shape`."""
    if value is None or isinstance(value, (bool, int, float)):
        return without_mac(value, name)
    if isinstance(value, str) and len(value) <= _CLEAR_MAX_CHARS and "@" not in value:
        return without_mac(value, name)
    return shape(value)


def visible_name(name: Any) -> str:
    """A key name as the dump may print it."""
    text = str(name)
    return HIDDEN if "@" in text or _MAC_NAME_RE.search(text) else text


def safe_name(name: Any) -> str:
    """A key name of a cloud answer, hidden unless it reads like a field name.

    Stricter than `visible_name`: it also hides an id, a long number and any name with
    a space or a sign in it. It cannot tell a single word somebody typed ("Kitchen")
    from a field: where a container may be keyed by such names, the caller has to go by
    a list of the known ones (`air_to_water_forms`).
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


# --- A command catalog ---------------------------------------------------------------

# What the catalog of a type is made of; anything beside these is not a command.
_CATALOG_SECTIONS = frozenset(
    {
        "settings",
        "startProgram",
        "stopProgram",
        "applianceModel",
        "options",
        "dictionaryId",
    }
)
# Names that say who or where, beyond the ones the logs mask (`_is_identity_key`): the
# first anywhere in the name, the second only as a word of it (`platform` is not `lat`).
_IDENTIFYING_PARTS = (
    "userid", "owner", "account", "email", "latitude", "longitude", "cognito",
    "authinfo",
)
_IDENTIFYING_WORDS = frozenset(
    {
        "user", "person", "contact", "mail", "phone", "auth", "identity", "lat", "lng",
        "lon", "gps", "geo", "coordinates", "address", "city", "country", "postal",
        "zip", "ssid", "bssid", "wifi", "ip",
    }
)
_WORD_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")
# A token or an account id under a name that does not give it away: fifteen and more
# letters and digits in a row, of both kinds.
_OPAQUE_RE = re.compile(
    r"(?<![0-9A-Za-z])(?=[A-Za-z]*[0-9])(?=[0-9]*[A-Za-z])[0-9A-Za-z]{15,}"
)


def identifies(name: Any) -> bool:
    """Whether a key name says that its value is an account, a secret or a place."""
    if not isinstance(name, str):
        return False
    lowered = name.lower()
    return (
        _is_identity_key(name)
        or any(part in lowered for part in _IDENTIFYING_PARTS)
        or any(word.lower() in _IDENTIFYING_WORDS for word in _WORD_RE.findall(name))
    )


def catalog(payload: Mapping[str, Any]) -> dict[str, Any]:
    """A command catalog as the cloud sent it, less what could identify somebody.

    What lies outside the known sections gives type and length. Inside them so does
    whatever sits under a name that `identifies`, or is the `parValue` of such a
    `parName`; the texts lose their MAC addresses.
    """
    return masked(
        payload.items(),
        lambda name, value: (
            _catalog_value(value) if name in _CATALOG_SECTIONS else shape(value)
        ),
    )


def _catalog_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        named = identifies(value.get("parName"))
        return masked(
            value.items(),
            lambda name, item: (
                shape(item)
                if identifies(name) or (named and name == "parValue")
                else _catalog_value(item)
            ),
            _catalog_name,
        )
    if isinstance(value, (list, tuple)):
        return [_catalog_value(item) for item in value]
    if isinstance(value, str) and "@" not in value and not _OPAQUE_RE.search(value):
        # Not `clear`: the descriptions of the commands are longer than it allows.
        return _hide_macs(value)
    return shape(value) if isinstance(value, str) else clear(value)


def _catalog_name(name: Any) -> str:
    """`visible_name`, but a rule names its target with a leading "@"."""
    text = str(name)
    lead = "@" if text.startswith("@") else ""
    shown = visible_name(text[len(lead):])
    return shown if shown == HIDDEN else lead + shown
