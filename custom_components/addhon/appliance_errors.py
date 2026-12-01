# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The appliance `errors` register, decoded the way the hOn app decodes it.

THE BITMASK. The app never shows the raw `errors` value. Both on a push
(apk2 decomp.txt @1529284-1529300, every `errors` row other than '00') and on the
initial read of the shadow (@3398700-3398775, every type but the fridge) it runs
`errorBitmask` (@1551402-1551498) over it, and from then on only the result exists:
the app's shadow no longer carries the raw value. `errorBitmask`:

  1. strips the leading zeros and parses what is left as HEXADECIMAL (JS parseInt);
  2. writes that number in binary, padded to 8 digits, and counts the '1's;
  3. more than one bit set: bit i (least significant first) becomes the code
     `(2**i).toString(16).padStart(2, '0')`, and the app keeps the FIRST one, i.e.
     the lowest bit ('03' -> '01', also '02');
  4. zero or one bit set: the stripped string, left-padded with '0' to 2 characters.

`decode_errors` reproduces exactly that, JS edge cases included, and also returns
every code (the app's own second form, `errorBitmask(value, true)`).

THE TEXT. For the code it shows, the app asks the cloud for a title and the steps to
follow (`troubleshooting_params`, `troubleshooting_text` below).

Pure module: no Home Assistant import.
"""
from __future__ import annotations

import json
import re
from typing import Any

# JS parseInt(text, 16): leading whitespace, an optional sign, an optional 0x prefix,
# then the longest run of hex digits; no digit at all is NaN.
_JS_HEX_INT = re.compile(r"\s*([+-]?)(?:0[xX])?([0-9a-fA-F]+)")


def _js_parse_hex(text: str) -> int | None:
    """`parseInt(text, 16)`, with None standing for NaN."""
    match = _JS_HEX_INT.match(text)
    if match is None:
        return None
    value = int(match.group(2), 16)
    return -value if match.group(1) == "-" else value


def _js_binary(value: int | None) -> str:
    """`value.toString(2)` as JS writes it: 'NaN' for NaN, a '-' before a negative."""
    if value is None:
        return "NaN"
    return f"-{-value:b}" if value < 0 else f"{value:b}"


def decode_errors(raw: object) -> tuple[object, list[str]]:
    """(state, every code) for one raw `errors` value, as the app's `errorBitmask`.

    The state is what the app keeps (the first code). The list holds every code the
    register carries, lowest bit first; it is empty when no bit is set.

    A value the app would not decode (empty, or not a string) comes back as it is,
    with no code: `errorBitmask` returns it untouched (@1551402-1551411).
    """
    if not raw or not isinstance(raw, str):
        return raw, []
    stripped = raw.lstrip("0")
    parsed = _js_parse_hex(stripped)
    binary = _js_binary(parsed).rjust(8, "0")
    if binary.count("1") > 1:
        codes = [
            f"{1 << index:x}".rjust(2, "0")
            for index, digit in enumerate(reversed(binary))
            if digit == "1"
        ]
        return codes[0], codes
    state = stripped.rjust(2, "0")
    return state, ([state] if binary.count("1") == 1 else [])


def is_no_error(raw: object) -> bool:
    """True when the register says "no fault": missing, empty, or a zero.

    Zero in any spelling ('0', '00', '0000'): no bit is set, so nothing to look up.
    """
    if raw is None or raw == "":
        return True
    if not isinstance(raw, str):
        try:
            return float(raw) == 0.0
        except (TypeError, ValueError):
            return False
    return set(raw) == {"0"}


def error_state(raw: object) -> str | None:
    """Sensor state for the `errors` register.

    No fault keeps the raw spelling the sensor has always shown ('0', '00'), so an
    automation written against it keeps working. Any other value shows the code the
    app shows. A value that is not a string is shown as text, as before.
    """
    if raw is None:
        return None
    if not isinstance(raw, str) or is_no_error(raw):
        return str(raw)
    state, _codes = decode_errors(raw)
    return None if state is None else str(state)


def error_codes(raw: object) -> list[str]:
    """Every code in the register (empty for no fault or an undecodable value)."""
    if not isinstance(raw, str) or is_no_error(raw):
        return []
    return decode_errors(raw)[1]


# --- The cloud's text for an error (`config/v1/troubleshooting`) -------------------
#
# The app asks the config microservice for a title and a list of steps for the code it
# shows (`retrieveConfigTroubleshootingEpic`, apk2 decomp.txt @3183879-3184397, calling
# `configMicroservice.getTroubleShooting`, @3366780-3366818). The parameters below are
# built the way that epic builds them.

# Enum values the epic compares against (@580927, @599360-599368, @599743).
_PLATFORM_HQD = "hqd"
_BRAND_HAIER = "haier"
_BRAND_ALL = "all"
_SERIES_HWASH700 = "h-wash700Pro"
# Types whose `applianceModel` is the series rather than the model name (@3184114-3184160,
# @3184245-3184252). The fridge has a rule of its own and never reaches this module.
_MODEL_BY_SERIES = frozenset({"AP", "BL", "TO", "KT"})
# The dryer's E07 on the "Eolo" filter-LED models is looked up under a firmware
# variant instead of the model name (@3183870-3183876, @3184040-3184055, @3184190-3184244).
_EOLO_OLD_FW_LIMIT = (3, 0, 0)
_EOLO_FIXED_LED = "eolo-new-fw-fixed-led"
_EOLO_BLINKING_LED = "eolo-new-fw-blinking-led"


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None


def _field(appliance: Any, name: str) -> str | None:
    """An appliance-list field, then the appliance attribute, then the model attribute.

    The app reads these off its appliance object; ours keeps the appliance-list entry
    in `info` (with its `attributes` flattened) and the model catalogue apart.
    """
    info = getattr(appliance, "info", None)
    info = info if isinstance(info, dict) else {}
    value = _text(info.get(name))
    if value is None:
        attributes = info.get("attributes")
        if isinstance(attributes, dict):
            value = _text(attributes.get(name))
    if value is None:
        model = getattr(appliance, "model_attributes", None)
        if isinstance(model, dict):
            value = _text(model.get(name))
    return value


def _model_attribute(appliance: Any, name: str) -> object:
    model = getattr(appliance, "model_attributes", None)
    return model.get(name) if isinstance(model, dict) else None


def _version_after(version: str | None, limit: tuple[int, ...]) -> bool:
    """`compareVersions('3.0.0', version) < 0`: True when `version` is newer.

    An unreadable version counts as not newer (the app's comparator would throw).
    """
    if not version:
        return False
    try:
        parts = tuple(int(part) for part in version.strip().lstrip("vV").split("."))
    except ValueError:
        return False
    width = max(len(parts), len(limit))
    return parts + (0,) * (width - len(parts)) > limit + (0,) * (width - len(limit))


def _troubleshooting_platform(appliance: Any) -> str | None:
    platform = _model_attribute(appliance, "platform")
    return str(platform).lower() if platform else None


def _troubleshooting_brand(appliance_type: str, platform: str | None, appliance: Any) -> str | None:
    """`brand`, @3184266-3184310: 'all' for the air conditioner and for a dryer that
    is not on the HQD platform; otherwise 'haier' for the h-wash700Pro series and the
    appliance's own brand for anything else."""
    if appliance_type == "AC" or (appliance_type == "TD" and platform != _PLATFORM_HQD):
        return _BRAND_ALL
    if _field(appliance, "series") == _SERIES_HWASH700:
        return _BRAND_HAIER
    return _field(appliance, "brand")


def _troubleshooting_model(
    appliance_type: str, appliance: Any, code: str, shadow: dict
) -> str | None:
    """`applianceModel`, @3184114-3184252."""
    if appliance_type in _MODEL_BY_SERIES:
        return _field(appliance, "series")
    if appliance_type != "TD":
        return _field(appliance, "modelName")
    option = _model_attribute(appliance, "option")
    filter_led = option is not None and "filterLED" in option
    if code != "07" or not filter_led:
        return _field(appliance, "modelName")
    new_fw = _version_after(_field(appliance, "fwVersion"), _EOLO_OLD_FW_LIMIT)
    if new_fw and _field(appliance, "fwLabel") == "sdui":
        return _EOLO_BLINKING_LED
    if str(shadow.get("dryFilterStatus")) == "2":
        return _EOLO_BLINKING_LED
    return _EOLO_FIXED_LED


def troubleshooting_params(
    appliance: Any, code: str, language: str, shadow: dict | None = None
) -> dict[str, str]:
    """The query of `config/v1/troubleshooting` for `code`, as the app builds it.

    `shadow` is the appliance's current attributes (only the dryer's E07 reads it).
    A parameter the app would leave undefined is left out, as its http client does;
    `dryingTechnology` is always sent, JSON-encoded in a one-item list
    (`JSON.stringify([structure])`, @3366782-3366789), so a missing one is '[null]'.
    """
    shadow = shadow if isinstance(shadow, dict) else {}
    appliance_type = str(getattr(appliance, "appliance_type", "") or "")
    platform = _troubleshooting_platform(appliance)
    params: dict[str, str | None] = {
        "applianceType": appliance_type or None,
        "brand": _troubleshooting_brand(appliance_type, platform, appliance),
        "applianceModel": _troubleshooting_model(appliance_type, appliance, code, shadow),
        "lang": language,
        "errorCode": code,
        "tankType": _field(appliance, "tankPosition"),
        "dryingTechnology": json.dumps(
            [_field(appliance, "structure")], separators=(",", ":")
        ),
        "platform": platform,
    }
    return {key: value for key, value in params.items() if value is not None}


def troubleshooting_text(payload: object) -> dict[str, object] | None:
    """{title, steps} out of a troubleshooting payload, or None when it has neither.

    An empty payload is the app's "no troubleshooting" case (@3184331-3184340).
    """
    if not isinstance(payload, dict):
        return None
    title = payload.get("title")
    steps = payload.get("steps")
    text: dict[str, object] = {}
    if isinstance(title, str) and title:
        text["title"] = title
    if isinstance(steps, list) and steps:
        text["steps"] = steps
    return text or None
