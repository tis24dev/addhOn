# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Command.

A command = a dict of parameter groups (parameters / ancillaryParameters / ...)
plus category/program metadata. It builds the parameters (range/enum/
fixed/program), collects the rules from the `category=="rule"` parameters, and knows how
to send itself to the cloud via the injected api (appliance.api).

`appliance` is duck-typed (the ROOT HonAppliance):
it needs `.api`, `.zone`, `.commands`, `.sync_command_to_params`.

Error-path: on `NoAuthenticationException` the error propagates -> the caller
(button/switch/hon_commands) turns it into an honest HomeAssistantError instead of a
false "sent".
"""
from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from copy import copy, deepcopy
from typing import Any, Optional, Union

from .energy_label import actual_duration, ancillary_values
from .energy_label import energy_label as label_for_duration
from .exceptions import ApiError, NoAuthenticationException
from .hqd_duration import (
    DELAY_TIME_MAX,
    delay_counts_to_end,
    delay_to_send,
    programme_duration,
)
from .parameter.base import HonParameter
from .parameter.enum import HonParameterEnum
from .parameter.fixed import HonParameterFixed
from .parameter.program import HonParameterProgram
from .parameter.range import HonParameterRange
from .rules import HonRuleSet

import logging

_LOGGER = logging.getLogger(__name__)

# The keys of a washer, washer-dryer or tumble-dryer start that the send path decides
# afresh on every start (issue #133). After each start the history recovery writes the
# parameters it read back into the parameters of the same name, so without this a
# duration, a dry-mode flag or a category key from an earlier start would ride the next.
# `dryTimeMM` only where its node offers no choice: an enum or a range is the timer of a
# Haier dryer, which the user sets (see `_reset_computed_start_keys`).
_COMPUTED_START_KEYS = ("remainingTimeMM", "dryTimeMM", "dryProgFlag", "prStr")
# The platforms whose tumble dryers carry the estimated duration in a start, compared
# exactly as the app does (apk2 decomp.txt:1362586-1362599): the raw attribute
# `=== PlaftormWashing.HQD` (`getCommonCycleDurationSeries` @1366809-1366816) or
# `=== PlaftormWashing.CHG`.
_DURATION_PLATFORMS = ("HQD", "CHG")
# The types whose `startProgram` carries the category's `programRules` back, as the
# app's bodies do (issue #150): a washer-dryer and an air conditioner.
_PROGRAM_RULES_ECHO_TYPES = ("WD", "AC")


def _js_number(value: object) -> float:
    """The app's `value - 0`: a blank string is 0, anything unreadable NaN.

    None stands for JavaScript's `undefined` (a missing node), which is NaN too.
    """
    if value is None:
        return math.nan
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return 0.0
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return math.nan


def _whole_minutes(value: object) -> int:
    """`value` as a whole number of minutes; 0 when absent or unreadable."""
    try:
        return int(float(str(value)))
    except (TypeError, ValueError, OverflowError):
        return 0


def _schema_wire_value(parameter: HonParameter) -> str | None:
    """The value the schema node prescribes, as the wire carries it; None for none.

    `fixedValue`, then `defaultValue`, read off the raw node: `schema_value` gives the
    same order, but an enum's reads back lower-cased (`clean_value`).
    """
    node = parameter.schema_node
    for name in ("fixedValue", "defaultValue"):
        declared = node.get(name)
        if declared not in (None, ""):
            return str(declared)
    return None


def _minutes_text(minutes: float) -> str:
    """Minutes as text: 108, not 108.0; a fraction kept as it is.

    For a log line, and for a dryer start's duration, which the app writes with
    `asMinutes().toString()` (apk2 decomp.txt:1362638-1362668).
    """
    return str(int(minutes)) if float(minutes).is_integer() else str(minutes)


class _CanonicalExactPayload(dict[str, str | float]):
    __slots__ = ("command",)

    def __init__(
        self,
        command: HonCommand,
        params: Mapping[str, str | float],
    ) -> None:
        super().__init__(params)
        self.command = command


class HonCommand:
    def __init__(
        self,
        name: str,
        attributes: dict[str, Any],
        appliance: Any,
        categories: Optional[dict[str, "HonCommand"]] = None,
        category_name: str = "",
    ) -> None:
        self._name = name
        self._api: Any = None
        self._appliance = appliance
        self._categories = categories
        self._category_name = category_name
        self._parameters: dict[str, HonParameter] = {}
        self._data: dict[str, Any] = {}
        self._rules: list[HonRuleSet] = []
        # Set only when this category is deliberately chosen (see the `category` setter
        # and `mark_selected_explicitly`). Declared here rather than created on first
        # write so the state is explicit and `__copy__` can reset it.
        self._selected_explicitly = False
        # Set only on the category the last history recovery chose, at load or when a
        # cycle started elsewhere is followed (see `mark_recovered`); cleared on the
        # others by the next recovery.
        self._recovered_from_history = False
        # The name the user gave a favourite in the app; empty on a schema category.
        # Set by `HonCommandLoader._add_favourites` on its copy (see `favourite_name`).
        self._favourite_name = ""
        # The category's `remainingTimes` group exactly as the cloud sent it (issue #99,
        # see `remaining_times`). Kept aside, not instead: `_load_parameters` still files
        # its sub-nodes as before.
        self._remaining_times: Any = attributes.get("remainingTimes")
        # The category's `ancillaryParameters` group exactly as the cloud sent it (issue
        # #131, see `ancillary_group`), nodes without a typology included.
        self._ancillary_group: Any = attributes.get("ancillaryParameters")
        attributes.pop("description", "")
        attributes.pop("protocolType", "")
        self._load_parameters(attributes)

    def __repr__(self) -> str:
        return f"{self._name} command"

    def __copy__(self) -> "HonCommand":
        # `_add_favourites` (command_loader) does `copy(base)` and then MUTATES the
        # copy's parameters (sets values, injects a `favourite` fixed, sets the program
        # value). A default shallow copy shares the SAME `_parameters` dict AND the same
        # parameter objects with the base program command (also reachable via
        # `parent.categories`), so those mutations corrupt the base program: its values
        # get overwritten, it gains `favourite="1"`, and it then disappears from
        # `HonParameterProgram.ids` (which filters favourites out). Give each copy its own
        # parameter dict with copied parameter objects so the base stays pristine.
        new = self.__class__.__new__(self.__class__)
        new.__dict__.update(self.__dict__)
        new._parameters = {name: copy(param) for name, param in self._parameters.items()}
        # A copy has NOT been selected, whatever the original was. `_add_favourites`
        # copies a base program category, so without this a favourite could inherit the
        # flag and `HonParameterProgram.name_for_code` would trust it as the running
        # program. Unreachable today only because `_add_favourites` runs before
        # `_recover_last_command_states` and nothing is marked yet -- an ordering, not an
        # invariant. Isolating it here matches what this method already does for
        # `_parameters`, the triggers and the rule sets.
        new._selected_explicitly = False
        new._recovered_from_history = False
        # A shallow-copied parameter still SHARES its `_triggers` table with the base, and
        # every rule callback in it closes over THIS command -- so setting a value on the
        # copy would fire rules that mutate the base's parameters (the exact corruption the
        # `_parameters` isolation above prevents, via the trigger back-door). Give each
        # copied param a fresh trigger table and rebind the rule sets to the copy, so its
        # rules act only on itself.
        for parameter in new._parameters.values():
            parameter.reset_triggers()
            # A copied HonParameterProgram keeps its base back-references intact:
            # `_command` points at the BASE command and its value-setter does
            # `self._command.category = value` (which swaps `appliance.commands`).
            # Rebind them to the copy so a write on the copy's program parameter can
            # never reach the base command. The current favourite loader never hits
            # this (the raw "PROGRAMS.X" value is not in the cleaned `.values`, so the
            # setter raises a suppressed ValueError), but rebinding removes the latent
            # back-door for good.
            if isinstance(parameter, HonParameterProgram):
                parameter._command = new
                parameter._programs = new.categories
        new._rules = [ruleset.rebound(new) for ruleset in self._rules]
        return new

    @property
    def name(self) -> str:
        return self._name

    @property
    def api(self) -> Any:
        if self._api is None and self._appliance is not None:
            self._api = self._appliance.api  # may raise if not authenticated
        if self._api is None:
            raise NoAuthenticationException("Missing hOn login")
        return self._api

    @property
    def appliance(self) -> Any:
        return self._appliance

    @property
    def data(self) -> dict[str, Any]:
        return self._data

    @property
    def remaining_times(self) -> Any:
        """The category's raw `remainingTimes` group, None when the catalog has none.

        The table the hOn app sums a washer programme's duration from off the HQD
        platform (issue #99, see `energy_label.actual_duration`). `_load_parameters`
        also walks this group, but files each sub-node flat in `data` under its own
        name (`dirtyLevel`, `spinSpeed`, `prewash`...), where the group is lost and a
        same-named node of another group would overwrite it; this keeps the group
        whole. A favourite is a `copy` of its category and shares it.
        """
        return self._remaining_times

    @property
    def ancillary_group(self) -> Any:
        """The category's raw `ancillaryParameters` group, None when the catalog has none.

        What the hOn app hands its HQD duration engine as the catalogue's ancillaries
        (issue #131, `hqd_duration.programme_duration`). The parameters keep only the
        nodes with a typology; a node without one is still part of this group, as
        `suggestedLoadW` may be for the engine. A favourite shares its category's.
        """
        return self._ancillary_group

    @property
    def parameters(self) -> dict[str, HonParameter]:
        return self._parameters

    @property
    def settings(self) -> dict[str, HonParameter]:
        return self._parameters

    @property
    def parameter_groups(self) -> dict[str, dict[str, Union[str, float]]]:
        result: dict[str, dict[str, Union[str, float]]] = {}
        for name, parameter in self._parameters.items():
            result.setdefault(parameter.group, {})[name] = parameter.intern_value
        return result

    @property
    def mandatory_parameter_groups(self) -> dict[str, dict[str, Union[str, float]]]:
        result: dict[str, dict[str, Union[str, float]]] = {}
        for name, parameter in self._parameters.items():
            if parameter.mandatory:
                result.setdefault(parameter.group, {})[name] = parameter.intern_value
        return result

    @property
    def parameter_value(self) -> dict[str, Union[str, float]]:
        return {n: p.value for n, p in self._parameters.items()}

    def _load_parameters(self, attributes: dict[str, Any]) -> None:
        for key, items in attributes.items():
            if not isinstance(items, dict):
                _LOGGER.info("Loading Attributes - Skipping %s", str(items))
                continue
            for name, data in items.items():
                self._create_parameters(data, name, key)
        for rule in self._rules:
            rule.patch()

    def _create_parameters(
        self, data: dict[str, Any], name: str, parameter: str
    ) -> None:
        if name == "zoneMap" and self._appliance.zone:
            data["default"] = self._appliance.zone
        if data.get("category") == "rule":
            if "fixedValue" in data:
                self._rules.append(HonRuleSet(self, data["fixedValue"]))
            elif "enumValues" in data:
                self._rules.append(HonRuleSet(self, data["enumValues"]))
            else:
                _LOGGER.warning("Rule not supported: %s", data)
        match data.get("typology"):
            case "range":
                self._parameters[name] = HonParameterRange(name, data, parameter)
            case "enum":
                self._parameters[name] = HonParameterEnum(name, data, parameter)
            case "fixed":
                self._parameters[name] = HonParameterFixed(name, data, parameter)
            case _:
                self._data[name] = data
                return
        if self._category_name:
            name = "program" if "PROGRAM" in self._category_name else "category"
            self._parameters[name] = HonParameterProgram(name, self, "custom")

    async def send(
        self,
        only_mandatory: bool = False,
        *,
        program_label: str | None = None,
        chosen_options: Collection[str] = (),
    ) -> bool:
        """Send this command's parameters.

        `program_label`: the programme's name in the user's language, which a washer,
        washer-dryer or tumble-dryer start carries as `attributes.prStr` (see
        `_program_label_to_send`). The catalog it comes from lives in the Home
        Assistant layer, hence the argument.

        `chosen_options`: the parameters the user set in Home Assistant for this start,
        which the engine must not take for leftovers (see `_restore_level_mode_dry_time`).
        """
        grouped_params = (
            self.mandatory_parameter_groups if only_mandatory else self.parameter_groups
        )
        params = grouped_params.get("parameters", {})
        return await self.send_parameters(
            params, program_label=program_label, chosen_options=chosen_options
        )

    def _is_washer_start(self) -> bool:
        """A `startProgram` of a washer (WM) or washer-dryer (WD). Issue #112.

        Where the app's washer builder (`getSendCommandPayload`, apk2
        decomp.txt:1362211-1362920) adds what the generic body lacks. Every other
        command and type goes out exactly as before.
        """
        appliance_type = getattr(self._appliance, "appliance_type", "")
        return self._name == "startProgram" and appliance_type in ("WM", "WD")

    def _is_laundry_start(self) -> bool:
        """A `startProgram` of a washer, washer-dryer or tumble dryer. Issue #133.

        The starts this integration shapes as the app's new programme screen does
        (`usePrepareSendCommand`, apk2 decomp.txt:2632069; see `_send_parameters`).
        Every other command and type goes out exactly as before.
        """
        appliance_type = getattr(self._appliance, "appliance_type", "")
        return self._name == "startProgram" and appliance_type in ("WM", "WD", "TD")

    def _is_washer_resume(self) -> bool:
        """A `resumeProgram` of a washer (WM) or washer-dryer (WD)."""
        appliance_type = getattr(self._appliance, "appliance_type", "")
        return self._name == "resumeProgram" and appliance_type in ("WM", "WD")

    def _night_wash_on(self) -> bool:
        """The shadow's `nightWashStatus` reads '1', compared as the app compares it."""
        attributes = getattr(self._appliance, "attributes", None)
        shadow = attributes.get("parameters") if isinstance(attributes, Mapping) else None
        if not isinstance(shadow, Mapping):
            return False
        status = shadow.get("nightWashStatus")
        return status is not None and str(status) == "1"

    def _drop_unarmed_restart(self, params: dict[str, str | float]) -> None:
        """A washer resume carries `restartGN` only after a night wash, as the app's.

        `getWmWdSendCommandPayload` (apk2 decomp.txt:1361985-1362041) sends a resume as
        `{pause: 0}` and adds `restartGN: '1'` only when the shadow's `nightWashStatus`
        is '1' and the category declares `restartGN`. The fixed node otherwise rode
        every resume. On a Hoover HW 411AMC a resume with `restartGN` did not resume
        and one with `pause` alone did (hon-revived issue #28, compared in
        apk2/analysis/repo-esterni-2026-11-27/B-hon-revived.md 5a).
        """
        if self._is_washer_resume() and not self._night_wash_on():
            params.pop("restartGN", None)

    def _program_label_to_send(self, program_label: str | None) -> str:
        """`attributes.prStr` of a laundry start, as the app names the programme.

        A washer, washer-dryer or tumble-dryer start (`_is_laundry_start`, issue #133).
        The app sends `translate(key)` with the key itself as the fallback (issue
        #112, apk/analysis/issue112-wm-hqd-program-options.md section 7.4): the
        catalog label in the user's language, else the raw category key such as
        `PROGRAMS.WM_WD.HQD_COTTONS`. A favourite goes by the name the user gave it,
        whatever label its base programme has. "" when there is nothing to name.
        """
        return self._favourite_name or program_label or self._category_name

    def _raw_platform(self) -> Any:
        """The model's `platform` attribute as the cloud gave it, None when it has none."""
        model = getattr(self._appliance, "model_attributes", None)
        return model.get("platform") if isinstance(model, Mapping) else None

    def _platform(self) -> str:
        """The model's `platform` attribute upper-cased, "" when the model has none.

        Matched in any case, as `program_options.keep_fresh_hidden` matches it.
        """
        return str(self._raw_platform() or "").upper()

    def _is_hqd(self) -> bool:
        """True on the HQD platform (`platform` in the model attributes, any case)."""
        return self._platform() == "HQD"

    def _energy_label(self, params: Mapping[str, str | float]) -> str:
        """`energyLabel` as the app computes it for a washer start. Issue #112.

        The builder (apk2 decomp.txt:1362480-1362560, 1362660-1362760) and
        `calculateEnergyLabel` (@1364133-1364170):

            temp not an enum, or no tempContribution.fixedValue  ->  '0'
            floor((500 - 1.6*minutes + 5*tc*(maxT - temp)) / 100), clamped to 1..5
            NaN                                                  ->  '0'

        `maxT` is the LAST entry of the schema's `enumValues` in the order the cloud
        sent them, not the highest; `minutes` the program's `remainingTime`; `temp`
        the value this body carries. `tc` is tested the JavaScript way: only a
        missing or blank value fails, the string '0' passes and zeroes the term.

        Evidence: the app sends the result in both `attributes` and
        `ancillaryParameters` (apk/analysis/issue112-wm-hqd-program-options.md
        section 7.4); addhOn used to send '0' and the schema's default.
        """
        temp = self._parameters.get("temp")
        contribution = self._parameters.get("tempContribution")
        tc = contribution.schema_node.get("fixedValue") if contribution else None
        if temp is None or temp.typology != "enum" or not tc:
            return "0"
        # `enumValues[length - 1]`: a list's last entry; on the rare `A|B|C` string
        # shape, its last character, exactly as the app indexes it.
        enum_values = temp.schema_node.get("enumValues")
        max_temp = (
            _js_number(enum_values[-1])
            if isinstance(enum_values, (list, str)) and enum_values
            else math.nan
        )
        remaining = self._parameters.get("remainingTime")
        minutes = _js_number(remaining.schema_value) if remaining else math.nan
        sent = _js_number(params.get("temp") or 0)
        # Same operations in the same order as the app, so the float rounding agrees.
        score = (500 - minutes * 1.6 + 5 * _js_number(tc) * (max_temp - sent)) / 100
        if math.isnan(score):
            return "0"
        label = math.floor(score) if math.isfinite(score) else score
        if label > 5:
            return "5"
        if label <= 0:
            return "1"
        return str(int(label))

    def _table_energy_label(self, params: Mapping[str, str | float]) -> str | None:
        """`energyLabel` of a washer start off HQD, or None to send what we always did.

        Issue #99. Outside HQD the app has no `remainingTime` to read: it sums the
        category's `remainingTimes` table for the values this body carries (apk2
        decomp.txt:1367613-1368630) and writes the label in both places, as above.
        The duration sees what the builder passes it: `params` as they go on the
        wire, the ancillary schema mapped by `mapCommandParameters` (@1362222-1362234),
        `parameters.temp` and `ancillaryParameters.tempContribution.fixedValue` of
        the category (@1362207-1362221, @1362680-1362692).

        None when the app would send '0': no table, no duration out of it, a
        temperature that is not an enum, no contribution, or an unreadable value.
        Those starts deliberately keep the body they had (the schema's ancillary
        value and the attributes' "0") instead of switching to the app's '0'.
        Reference and cases: apk2/analysis/issue99-wd/4-actual-duration-energy-label.md.
        """
        ancillary_nodes = {
            name: parameter.schema_node
            for name, parameter in self._parameters.items()
            if parameter.group == "ancillaryParameters"
        }
        minutes = actual_duration(
            getattr(self._appliance, "appliance_type", ""),
            params,
            ancillary_values(ancillary_nodes),
            self._remaining_times,
        )
        if minutes is None:
            return None
        temp = self._parameters.get("temp")
        contribution = self._parameters.get("tempContribution")
        label = label_for_duration(
            minutes,
            temp.schema_node if temp is not None and temp.group == "parameters" else None,
            contribution.schema_node.get("fixedValue")
            if contribution is not None and contribution.group == "ancillaryParameters"
            else None,
            params.get("temp"),
        )
        return str(label) if label else None

    def _delay_to_end(
        self, params: dict[str, str | float], ancillary: Mapping[str, str | float]
    ) -> None:
        """Turn a delayed start into the delay to the END this washer counts. Issue #131.

        With `delayType: end` the appliance finishes `delayTime` minutes from now, so the
        app adds the programme's duration to the start the user picks and rounds to the
        half hour (`getRightDelayTime` @2646628, apk2/analysis/issue131-wm-delay/).
        `number.opt_delay_time` keeps meaning minutes to the start. Decisions of
        2026-10-16: without a duration the delay goes out unchanged, as the app's
        (D6); above 1410 it stops at 1410 (D7); each conversion is logged at INFO (H3).
        """
        chosen = _whole_minutes(params.get("delayTime"))
        duration = programme_duration(self._appliance, self, params, ancillary)
        if duration is None:
            _LOGGER.warning(
                "Delayed start of %s: no programme duration, delayTime %s sent as chosen;"
                " this appliance counts it to the end of the cycle, which will start earlier",
                self._category_name,
                chosen,
            )
            return
        sent, capped = delay_to_send(chosen, duration)
        if capped:
            _LOGGER.warning(
                "Delayed start of %s: %s min to the start + %s min of programme is above"
                " %s, delayTime %s sent; the cycle will start early",
                self._category_name,
                chosen,
                _minutes_text(duration),
                DELAY_TIME_MAX,
                sent,
            )
        _LOGGER.info(
            "Delayed start of %s: %s min to the start + %s min of programme -> delayTime %s",
            self._category_name,
            chosen,
            _minutes_text(duration),
            sent,
        )
        params["delayTime"] = str(sent) if isinstance(params.get("delayTime"), str) else float(sent)

    def _reset_computed_start_keys(self, params: dict[str, str | float]) -> None:
        """Put the keys a laundry start computes back to the schema's value, or drop them.

        Issue #133. After every start, ours included, the history recovery writes each
        parameter of the last start into the parameter of the same name, and a write
        sticks until the programme is picked again. A `remainingTimeMM` of 136 read back
        that way would stop the dryer's duration lookup at its fourth step
        (apk2 decomp.txt:1365518-1365522) and go out again at any other level; a
        `dryProgFlag "1"` would ride a start the dry-mode rule leaves alone; a `prStr`
        from before this release would bring the category key back once. So each of
        `_COMPUTED_START_KEYS` goes out as its schema node prescribes it, whatever a
        write, a rule or the recovery left in it, or not at all; the duration and the
        dry-mode rule then decide them from scratch.

        Except a `dryTimeMM` whose node offers a choice (owner's decision of 2026-10-18).
        On the Haier HQD dryers it is the timer the user sets, an enum such as
        HQD_TIMER's 30..150 (16 or 17 programmes per catalog in hon-test-data). It holds
        the schema's default unless a favourite saved the user's own value: no control
        of this integration writes it, and the history recovery leaves it alone, since a
        dryer's start carries the duration there and not the timer
        (`command_loader._NOT_RECOVERED`). The app computes the duration from that
        value. An enum or a range keeps what it holds, written or default (an unwritten
        one without a default still leaves with `_drop_unset_start_keys`), and
        `_add_dryer_duration` computes from it; a fixed node, or one that is not a
        parameter, is reset as the other keys are.
        """
        for key in _COMPUTED_START_KEYS:
            if key not in params:
                continue
            parameter = self._parameters.get(key)
            if parameter is None or parameter.group != "parameters":
                del params[key]
            elif key == "dryTimeMM" and isinstance(
                parameter, (HonParameterEnum, HonParameterRange)
            ):
                continue
            elif (value := _schema_wire_value(parameter)) is not None:
                params[key] = value
            else:
                del params[key]

    def _drop_unset_start_keys(self, params: dict[str, str | float]) -> None:
        """Leave out of a laundry start every parameter that has no value. Issue #133.

        The app's new screen passes the parameters through `_normalize`
        (apk2 decomp.txt:2632008-2632067, called @2632296-2632304), which drops every
        key whose value is null or ''. Here a parameter whose schema prescribes no
        value, and that nothing wrote, still carries one this engine invented so reads
        never come back empty (a range's min, a fixed or enum "0"); `is_unset` tells it
        apart, and it stays out as the app's empty value does. In the laundry catalogs
        of hon-test-data that is only ever an unset `dryTime` on a washer-dryer (161
        programmes, a range without default, as on the washer-dryer of issue #99); the
        computed keys without a value, such as a `prStr` without `fixedValue`, have
        already left with `_reset_computed_start_keys`. Only the `parameters` group
        counts, which leaves out the `program` view (group "custom").
        """
        for key in list(params):
            parameter = self._parameters.get(key)
            if (
                parameter is not None
                and parameter.group == "parameters"
                and parameter.is_unset
            ):
                del params[key]

    def _add_dryer_duration(
        self, params: dict[str, str | float], ancillary: Mapping[str, str | float]
    ) -> None:
        """Send a tumble dryer's estimated duration, as the app's builder does. Issue #133.

        `getWmWdSendCommandPayload` (apk2 decomp.txt:1362586-1362668): on an HQD or CHG
        model, for a TD with a duration and `Number(dryLevel) > 0 || Number(dryTime) > 0`,
        `remainingTimeMM` and `dryTimeMM` both carry the minutes. The duration is the
        one the app shows (`useCurrentCycleDuration`, @2632174-2632177), computed by
        `programme_duration` on the parameters as they are before the dry-mode rule.
        No duration, no key: the catalog's own `dryTimeMM` stays in the ancillaries.
        The platform is matched exactly, as the app's `===` does (see
        `_DURATION_PLATFORMS`): a lower-case "hqd" is not HQD there.
        """
        if (
            getattr(self._appliance, "appliance_type", "") != "TD"
            or self._raw_platform() not in _DURATION_PLATFORMS
            or not (
                _js_number(params.get("dryLevel")) > 0
                or _js_number(params.get("dryTime")) > 0
            )
        ):
            return
        minutes = programme_duration(self._appliance, self, params, ancillary)
        if minutes is not None:
            params["remainingTimeMM"] = params["dryTimeMM"] = _minutes_text(minutes)

    def _restore_level_mode_dry_time(
        self, params: dict[str, str | float], chosen_options: Collection[str] = ()
    ) -> None:
        """Put back the drying time a level-mode start turned into "0". Issue #133.

        The dry-mode rule (`_apply_dry_mode`) sends a level plus a time as `dryTime "0"`
        and `dryProgFlag "1"`. Where the catalog's `dryTime` accepts 0 (57 programmes of
        the Haier washer-dryer wd_1889 in hon-test-data, a range 0..7 with default 1;
        a fixed node, which takes any write, such as td_144's CARE_30), the history
        recovery writes that "0" back, and so does a favourite saved in level mode: the
        next start then finds no time, the rule does not fire, and
        `_reset_computed_start_keys` has put `dryProgFlag` back to the schema's "0".
        With a dry level set, an outgoing `dryTime` of 0 and a schema `dryTime` above 0,
        the "0" comes from such a write, so it goes back to the schema's value and the
        rule fires as on the first start (owner's decision of 2026-10-18). Called by
        `_apply_dry_mode` past its drying-only gate: where the rule never fires, a written
        0 stays as it is.

        Unless the user set it in Home Assistant for this start (`chosen_options`, issue
        #142): the dryer's drying-time select buffers `dryTime "0"` when a level is picked
        after a time, as the app's drying page does (`checkAndApplyDryingRules`, apk2
        decomp.txt:2638175), and the app then sends the level with that "0" and no flag.
        """
        if "dryTime" in chosen_options:
            return
        if not (
            _js_number(params.get("dryLevel")) > 0
            and "dryTime" in params
            and _js_number(params["dryTime"]) == 0
        ):
            return
        parameter = self._parameters.get("dryTime")
        if parameter is None or parameter.group != "parameters":
            return
        schema = _schema_wire_value(parameter)
        if schema is not None and _js_number(schema) > 0:
            params["dryTime"] = schema

    def _apply_dry_mode(
        self, params: dict[str, str | float], chosen_options: Collection[str] = ()
    ) -> None:
        """A dry level and a drying time together become the app's level mode. Issue #133.

        `checkDryAndAutodoseOptions` (apk2 decomp.txt:1363771-1363818): when
        `Number(dryTime) > 0 && Number(dryLevel) > 0`, `dryTime` goes as '0' and
        `dryProgFlag` as '1'. The new screen runs it after the builder, unless the
        category's `programType` is 'D' (@2632516-2632523), so a drying-only programme
        keeps both. programType is matched on its raw value, as the app reads
        `fixedValue`: an enum reads back lower-cased (`clean_value`), so `value` would
        never equal 'D'. A level-mode start's `dryTime "0"` that came back through a
        write is undone first (`_restore_level_mode_dry_time`), so the rule fires again.

        On a tumble dryer the function's tail is kept too (issue #142, owner's decision
        of 2026-11-02): with `anticrease` above 0 it rebuilds the parameters from the
        ones it was given plus `bestIroning '0'`, otherwise with `bestIroning` above 0
        from those plus `anticrease '0'` (@1363819-1363870), so the level-mode rewrite
        is lost and the level leaves with the drying time it had. On the HLE
        H9A3TE-80/N of the issue the app's start went out that way and the machine dried
        to the level. Washers and washer-dryers keep the rewrite: on the washer-dryer of
        issue #99 a time beside a level added a timed drying.
        """
        program_type = self._parameters.get("programType")
        if program_type is not None and program_type.intern_value == "D":
            return
        self._restore_level_mode_dry_time(params, chosen_options)
        if getattr(self._appliance, "appliance_type", "") == "TD":
            if _js_number(params.get("anticrease")) > 0:
                params["bestIroning"] = "0"
                return
            if _js_number(params.get("bestIroning")) > 0:
                params["anticrease"] = "0"
                return
        if _js_number(params.get("dryTime")) > 0 and _js_number(params.get("dryLevel")) > 0:
            params["dryTime"] = "0"
            params["dryProgFlag"] = "1"

    def _drop_level_zero_beside_time(self, params: dict[str, str | float]) -> None:
        """A washer start with a drying time does not send a dry level "0",
        except on an HQD washer-dryer.

        The app 2.33.5 deletes `dryLevel` from a WM or WD start when
        `Number(dryTime) > 0` and `dryLevel === '0'`, after the builder and
        `checkDryAndAutodoseOptions` (apk3 decomp.txt:2667124-2667161), whatever the
        `programType`. Runs after `_apply_dry_mode`, as there.

        That is the app's new programme screen. Its HQD Haier screen puts `dryLevel`
        "0" in with the drying on (`checkWashParameters`, @4474120-4474314, run by the
        start at @4466807) and does not delete it, so an HQD washer-dryer, the one
        `_apply_hqd_dry_flag` treats as that screen does, keeps it (owner's decision
        of 2026-12-22). That an HQD washer-dryer gets that screen is presumed: the app
        chooses by a remote setting we cannot read.
        """
        if getattr(self._appliance, "appliance_type", "") == "WD" and self._is_hqd():
            return
        if (
            self._is_washer_start()
            and _js_number(params.get("dryTime")) > 0
            and params.get("dryLevel") in ("0", 0)
        ):
            del params["dryLevel"]

    def _apply_hqd_dry_flag(self, params: dict[str, str | float]) -> None:
        """`dryProgFlag` follows the drying on an HQD washer-dryer, as the Haier screen.

        `checkWashParameters` (apk2 decomp.txt:4870836), run by the start of the app's
        screen for HQD Haier appliances (@4862712): drying on puts `dryProgFlag '1'`
        (@4870946-4870966), drying off `'0'` (@4870888-4870900). Here drying is on when
        the body leaves with a dry level or a drying time above 0. The schema's default
        '0' otherwise rode a start with a level and no time, and on an HQD washer-dryer
        (HWD80-B14959U1-S, hon-revived issue #106) that start washed only; with '1' it
        washed and dried. The HQD duration already counts the drying
        (`hqd_duration.programme_duration`). Only where the category declares a
        settable flag: a fixed one (the drying-only programmes' '1') stays, and the CHG
        washer-dryers, whose schemas carry no flag, are unchanged
        (apk2/analysis/repo-esterni-2026-11-27/F-dryprogflag-wd.md).
        """
        if getattr(self._appliance, "appliance_type", "") != "WD" or not self._is_hqd():
            return
        node = self._parameters.get("dryProgFlag")
        if node is None or node.group != "parameters" or isinstance(node, HonParameterFixed):
            return
        drying = (
            _js_number(params.get("dryLevel")) > 0 or _js_number(params.get("dryTime")) > 0
        )
        params["dryProgFlag"] = "1" if drying else "0"

    async def _send_parameters(
        self,
        params: dict[str, str | float],
        *,
        sync_shadow: bool,
        program_name: str | None = None,
        wire_command: str | None = None,
        energy_label: bool = True,
        ancillary_params: Mapping[str, str | float] | None = None,
        program_label: str | None = None,
        chosen_options: Collection[str] = (),
    ) -> bool:
        """Transmit `params`; `program_name` overrides the category on the wire.

        A washer, washer-dryer or tumble-dryer start (`_is_laundry_start`) goes out
        as the app's new programme screen sends it (issue #133, `usePrepareSendCommand`
        apk2 decomp.txt:2632069): `_normalize`, then the builder, then
        `checkDryAndAutodoseOptions` (@2632296-2632304, @2632501, @2632516-2632523).
        Here: keys we compute reset (`_reset_computed_start_keys`), keys without a
        value dropped (`_drop_unset_start_keys`), the washer label and delay as before,
        a dryer's energyLabel '0' and duration (`_add_dryer_duration`), the dry-mode
        rule (`_apply_dry_mode`), then a washer's dry level "0" beside a drying time
        is left out (`_drop_level_zero_beside_time`, not on an HQD washer-dryer). Every
        other body is unchanged.

        `program_label` is the translated programme name for a washer, washer-dryer
        or tumble-dryer start's `attributes.prStr` (see `_program_label_to_send`);
        ignored by every other send.

        `chosen_options` names the parameters the user set in Home Assistant for this
        start; the dry-mode rule keeps a "0" among them (`_apply_dry_mode`).

        `ancillary_params` None (the default) sends this command's own
        `ancillary_parameters()`, as always; a mapping, even an empty one, is sent
        instead (the heat-pump water heater's profile takes them from
        `settings.setParameters` for every command).

        `program_name` is the top-level `programName` of a `startProgram` body, and
        the default (None) keeps the historical behaviour: the command's own raw
        cloud category key, which is what a washer or a fridge program start has to
        carry. An explicit "" SUPPRESSES the key -- the caller is telling us this
        `startProgram` is not a program start at all.

        The cooker hood is why the override exists. Its `startProgram` is filed
        under a placeholder category the cloud invented for a command that starts
        nothing (the app never names it, and no such key exists in the app's
        translation catalogue), while the app's own hood body -- proven three times
        over in the decompiled sources -- carries no `programName` field whatsoever.
        Without a way to say "not a program" the hood could not use the only command
        that can set its `onOffStatus`. Every other caller passes nothing and is
        unaffected.
        """
        laundry_start = self._is_laundry_start()
        if laundry_start:
            # Issue #133: reshaped on an own copy, even of a payload already
            # canonical, so a caller that keeps it (the dispatcher's `send_exact`)
            # keeps what it handed in. First what `_normalize` does (apk2
            # decomp.txt:2632296-2632304), then the keys we compute start from nothing.
            params = self.canonical_exact_payload(params)
            self._reset_computed_start_keys(params)
            self._drop_unset_start_keys(params)
        elif not (
            isinstance(params, _CanonicalExactPayload)
            and params.command is self
        ):
            params = self.canonical_exact_payload(params)
        if "restartGN" in params and self._is_washer_resume():
            # On a copy, as the delay below: a payload the caller keeps stays whole.
            params = self.canonical_exact_payload(params)
            self._drop_unarmed_restart(params)
        ancillary = (
            self.ancillary_parameters()
            if ancillary_params is None
            else dict(ancillary_params)
        )
        wire_energy_label: bool | str = energy_label
        if energy_label and self._is_washer_start() and self._is_hqd():
            # Issue #112: the app's value, the same in both places. Elsewhere the
            # attributes keep "0" and the ancillaries the schema's own value.
            wire_energy_label = self._energy_label(params)
            ancillary["energyLabel"] = wire_energy_label
        elif energy_label and self._is_washer_start():
            # Issue #99: off HQD the app works the label out of the remainingTimes
            # table, again the same in both places. Without a label the body stays
            # as it was: "0" and the schema's value.
            label = self._table_energy_label(params)
            if label is not None:
                wire_energy_label = label
                ancillary["energyLabel"] = label
        if self._is_washer_start() and _whole_minutes(params.get("delayTime")) > 0:
            if delay_counts_to_end(self._appliance):
                # Converted on a copy (PR #132 review): a payload the caller keeps,
                # as `send_exact` receives one, stays at the minutes to the start; the
                # copy goes on the wire and to the mirror below, as what went out.
                params = self.canonical_exact_payload(params)
                self._delay_to_end(params, ancillary)
            # Issue #112: the app confirms every delayed washer start with
            # ecoDelayStart '0' (seen in each delayed command of the reporters'
            # histories); '1' belongs to its Eco Delay configuration, which we lack.
            ancillary["ecoDelayStart"] = "0"
        if self._is_washer_start():
            self._add_stain_key(params, ancillary)
        if laundry_start:
            # Issue #133, the rest of the app's order: the builder (call @2632501)
            # has seen the cleaned parameters above, for the label and the delay; it
            # sends a dryer's energyLabel as '0', in the ancillaries too, whatever the
            # catalog holds (@1362546, @1363028), and adds its duration; the dry-mode
            # rule comes last (@2632516-2632523). A send without the label leaves
            # the ancillaries as they were, as the washer branches above do.
            if energy_label and getattr(self._appliance, "appliance_type", "") == "TD":
                ancillary["energyLabel"] = "0"
            self._add_dryer_duration(params, ancillary)
            self._apply_dry_mode(params, chosen_options)
            self._drop_level_zero_beside_time(params)
            self._apply_hqd_dry_flag(params)
        # Only a washer, washer-dryer or dryer start names its programme; every other
        # body keeps its shape.
        extra: dict[str, str] = {}
        if self._is_laundry_start() and (
            label := self._program_label_to_send(program_label)
        ):
            extra["program_label"] = label
        result = await self.api.send_command(
            self._appliance,
            self._name,
            params,
            ancillary,
            self._category_name if program_name is None else program_name,
            wire_command=wire_command,
            energy_label=wire_energy_label,
            **extra,
        )
        if not result:
            _LOGGER.error("Command rejected by cloud: %s", self._name)
            raise ApiError("Can't send command")
        # The optimistic shadow mirror only AFTER the cloud accepted, as the sparse
        # dispatcher already does (command_dispatch.py). Run before the call, a refused
        # or failed command still showed as applied for the shield window plus a poll,
        # then "reverted by itself". The payload is built above either way, so what is
        # transmitted does not change (decision F2 of 2026-10-06).
        # The mirror copies `params`, what went out, not the command: a push landing
        # during the await resyncs `settings` from the old shadow, and mirroring the
        # command then shielded those old values (PR #121 review). The `settings`
        # command, the only one a push rewrites, is then realigned to the shadow: on an
        # AC after a start too, since the next start carries the `settings` values and
        # would send the previous mode and setpoint again, and with the values sent
        # where the shadow has none: a fan change after a start the cloud reports no
        # power state for would turn the unit off (PR #162 review).
        if sync_shadow:
            self.appliance.sync_payload_to_params(params)
            if self._is_ac():
                self.appliance.sync_params_to_command("settings", params)
            elif self._name == "settings":
                self.appliance.sync_params_to_command("settings")
        return result

    def _add_stain_key(self, params: Mapping, ancillary: dict) -> None:
        """`stainTypeKey: "1"` beside a stain, as the app's Haier flow sends it (issue
        #138): choosing a stain writes the flag to `ancillaryParameters.stainTypeKey`
        and the code to `parameters.stainType` (apk2 decomp.txt @4910616-4910618).

        Only when the `stainType` sent is a number other than 0 and the category files
        a `stainTypeKey` node among its ancillaries (an enum of stain names with no
        default, so `ancillary_parameters` leaves it out); any other body is unchanged.
        """
        node = self._parameters.get("stainTypeKey")
        if node is None or node.group != "ancillaryParameters":
            return
        try:
            code = float(params.get("stainType"))
        except (TypeError, ValueError):
            return
        if math.isfinite(code) and code != 0:
            ancillary["stainTypeKey"] = "1"

    def ancillary_parameters(self) -> dict[str, Any]:
        """This command's `ancillaryParameters` as they go on the wire.

        Built from the parameters rather than from `parameter_groups`, which has
        already collapsed everything to `intern_value` and so cannot tell a value the
        schema asked for from one a subclass invented to keep reads non-None. Only
        the former belongs on the wire: a descriptor-only node such as the AC's
        windDirectionVerticalPositionSequence would otherwise travel as "0", a value
        outside its own enumValues, into the slot the app reads the louvre position
        sequence from. See `HonParameter.declares_value`.

        programRules goes back only on the `startProgram` of a washer-dryer or an air
        conditioner, as the app sends it there (issue #150): the category's rule tree,
        the node's `fixedValue`, as an object. The app's bodies carry it on the WD
        starts of the #150 diagnostics (Eco 40-60, Denim) and on AC starts. The cloud
        does not apply a rule echoed this way: on a live AC (Clima bar, 2026-11-26)
        a start with ecoMode 1, tempSel 23 and the IOT_COOL rule pinning 26 kept 23
        (apk2/analysis/issue150-programrules-ac-mik.md). On a washer-dryer that is
        still to be confirmed with a drying start, so if one reports a wash-and-dry
        programme starting wash-only, this rule tree (`dryLevel <- dryOption==0 ->
        "0"`, with dryOption "0" on every W+D programme) is the first suspect: the
        body in the diagnostics' command history shows whether it rode along. Every
        other command and type still drops it: the constraint set the cloud handed
        us is applied locally, and no app body says it travels there.
        """
        ancillary: dict[str, Any] = {}
        for name, parameter in self._parameters.items():
            if parameter.group != "ancillaryParameters" or not parameter.declares_value:
                continue
            if name == "programRules":
                if self._echoes_program_rules() and isinstance(parameter.value, Mapping):
                    # Wash-and-dry starts carry it too (PR #154 review): the app's
                    # `mapAncillaries` copies programRules into every start, whatever the
                    # dry level (apk2 decomp.txt:1055787-1055798), and a live AC kept the
                    # value its echoed rule pins (2026-11-26). A WD drying start with
                    # the rule is still to be seen on beta3 (issue #150).
                    ancillary[name] = deepcopy(dict(parameter.value))  # the tree, a copy
                continue
            ancillary[name] = parameter.intern_value
        return ancillary

    def _is_ac(self) -> bool:
        return getattr(self._appliance, "appliance_type", "") == "AC"

    def _echoes_program_rules(self) -> bool:
        """A start whose body carries `programRules` back, as the app's does (#150)."""
        appliance_type = getattr(self._appliance, "appliance_type", "")
        return self._name == "startProgram" and appliance_type in _PROGRAM_RULES_ECHO_TYPES

    async def send_parameters(
        self,
        params: dict[str, str | float],
        *,
        program_label: str | None = None,
        chosen_options: Collection[str] = (),
    ) -> bool:
        return await self._send_parameters(
            params,
            sync_shadow=True,
            program_label=program_label,
            chosen_options=chosen_options,
        )

    def canonical_exact_payload(
        self,
        params: Mapping[str, str | float],
    ) -> dict[str, str | float]:
        """`params` as this command's own payload, `prStr` set to the category key.

        The rewrite comes from pyhOn (v2.7.0, `678d0a1`) and stays for every body but a
        laundry start's (issue #133): the app's new screen sends a `prStr` the
        schema gives a value as that value and drops one without (`_normalize`, apk2
        decomp.txt:2632008-2632067), as `_reset_computed_start_keys` and
        `_drop_unset_start_keys` do.
        """
        payload = _CanonicalExactPayload(self, params)
        if "prStr" in payload and not self._is_laundry_start():
            payload["prStr"] = self._category_name.upper()
        return payload

    async def send_exact(
        self,
        params: dict[str, str | float],
        *,
        program_name: str | None = None,
        wire_command: str | None = None,
        energy_label: bool = True,
        ancillary_params: Mapping[str, str | float] | None = None,
    ) -> bool:
        return await self._send_parameters(
            params,
            sync_shadow=False,
            program_name=program_name,
            wire_command=wire_command,
            energy_label=energy_label,
            ancillary_params=ancillary_params,
        )

    @property
    def categories(self) -> dict[str, "HonCommand"]:
        if self._categories is None:
            return {"_": self}
        return self._categories

    @property
    def category(self) -> str:
        return self._category_name

    @category.setter
    def category(self, category: str) -> None:
        if category in self.categories:
            selected = self.categories[category]
            # Record that THIS category was deliberately chosen (a program set by the
            # user, or the last-started one recovered from the command history), as
            # opposed to being the schema's first entry that a fresh load leaves active
            # by default. `HonParameterProgram.name_for_code` needs to tell the two
            # apart: a default category sharing the reported prCode is a coincidence,
            # not evidence of what is running. See `selected_explicitly`.
            selected.mark_selected_explicitly()
            self._appliance.commands[self._name] = selected

    def mark_selected_explicitly(self) -> None:
        """Flag this category command as deliberately selected (see the category setter).

        Lives on the CATEGORY command rather than on the program parameter because a
        selection swaps the whole command object: a flag on the pre-swap parameter would
        not survive, while this one travels with the category that was picked.
        """
        self._selected_explicitly = True

    @property
    def selected_explicitly(self) -> bool:
        """True if this category was chosen, rather than left active by default."""
        return self._selected_explicitly

    def mark_recovered(self, recovered: bool = True) -> None:
        """Flag this category as the one the last history recovery chose.

        `/history` named it as the programme the appliance was last started with, so
        `HonParameterProgram.name_for_code` trusts it even when the shadow reports a
        prPosition the catalog does not declare (issue #112, decision D5: the
        dishwasher's shadow disagrees with its catalog in 2 dumps out of 2).
        """
        self._recovered_from_history = recovered

    @property
    def recovered_from_history(self) -> bool:
        """True on the category the last history recovery chose."""
        return self._recovered_from_history

    @property
    def setting_keys(self) -> list[str]:
        return list(
            {param for cmd in self.categories.values() for param in cmd.parameters}
        )

    @staticmethod
    def _more_options(first: HonParameter, second: HonParameter) -> HonParameter:
        if isinstance(first, HonParameterFixed) and not isinstance(
            second, HonParameterFixed
        ):
            return second
        if second.option_count() > first.option_count():
            return second
        return first

    @property
    def available_settings(self) -> dict[str, HonParameter]:
        result: dict[str, HonParameter] = {}
        for command in self.categories.values():
            for name, parameter in command.parameters.items():
                if name in result:
                    result[name] = self._more_options(result[name], parameter)
                else:
                    result[name] = parameter
        return result

    def reset(self) -> None:
        for parameter in self._parameters.values():
            parameter.reset()

    @property
    def rule_targets(self) -> set[str]:
        """Names of the parameters this command's rules can write (see `HonRuleSet`)."""
        targets: set[str] = set()
        for ruleset in self._rules:
            targets |= ruleset.rule_targets
        return targets

    def rule_fixed_value(self, trigger_key: str, trigger_value: str, param_key: str) -> str | None:
        """The `fixedValue` a rule of this command writes into ``param_key`` when
        ``trigger_key`` takes ``trigger_value``, or None.

        Only the plain rules: one with extra conditions holds only alongside other
        values, which a caller asking about one trigger cannot know (issue #142).
        """
        for ruleset in self._rules:
            for rule in ruleset.rules.get(trigger_key, ()):
                if rule.extras or rule.param_key != param_key:
                    continue
                if str(rule.trigger_value) != str(trigger_value):
                    continue
                value = rule.param_data.get("fixedValue")
                if value not in (None, ""):
                    return str(value)
        return None

    @property
    def favourite_name(self) -> str:
        """The user's name for this favourite, "" on a schema category.

        The favourite is a copy of its base category, so its `category` is still the
        base's raw key; this is the one place its own name survives. The app sends it
        as `prStr` when the favourite starts (issue #112).
        """
        return self._favourite_name

    @favourite_name.setter
    def favourite_name(self, name: str) -> None:
        self._favourite_name = name

    @property
    def is_favourite(self) -> bool:
        """True if this category is a saved favourite.

        Reads the `favourite="1"` marker `HonCommandLoader._add_favourites` injects into
        the copy -- the same one `HonParameterProgram._is_favourite` uses to tell a schema
        slug apart from a user-typed name."""
        favourite = self._parameters.get("favourite")
        return favourite is not None and str(getattr(favourite, "value", "")) == "1"

    def rebuild_from_schema(self) -> bool:
        """Put every parameter back to what its schema declares. True if it ran.

        This is `openProgramEpic` (@3618118-3618266), which the hOn app runs on every
        program opening: it rebuilds the whole parameter map from `dictionaryParameters`
        and drops it on unmount, so its display and its payload cannot drift apart. Our
        categories instead live for the whole config entry and are written by the Start
        path (`apply_pending_options`, kept on success), by `_recover_last_command_states`
        and by the favourites, with nothing ever putting them back -- which is why a
        program the user has run before starts at their old choice rather than at what it
        prescribes. Analysis: apk/analysis/issue98-99-program-options-and-wd-dry.md section 9.

        A FAVOURITE is refused: it IS the user's saved configuration, so rebuilding it
        would erase the thing they asked for. The app agrees -- opening a favourite feeds
        the saved values into `setValue`'s highest-precedence slot instead of reading the
        schema (@3617979).

        The program parameter is left alone by its own no-op `reset()`, and the static
        `$...` config rules go back on afterwards (see `HonRuleSet.reapply_static_rules`,
        which deliberately is not `patch()`). `_category_name`, `_selected_explicitly` and
        `_data` are not touched: they are identity and transport, not schema.
        """
        if self.is_favourite:
            return False
        for parameter in self._parameters.values():
            parameter.reset()
        for rule in self._rules:
            rule.reapply_static_rules()
        return True
