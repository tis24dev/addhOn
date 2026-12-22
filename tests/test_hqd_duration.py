# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Issue #131: programme duration on HQD, and the delayed start built on it.

The hOn app 2.30.7 evaluates the model's `remainingTime*` formulas for a washer on the
HQD platform (`getCommonCycleDuration` -> `actualDuration`, apk2 decomp.txt:1365720-1366807,
behind `getProgramDuration` @2624910). With `delayType: end` it counts `delayTime` to the
END of the cycle and adds that duration to the start the user picks (@4077209-4077270).

The expected durations in tests/fixtures/wm_hqd_duration are `getProgramDuration` of the
decompiled app executed in Node on the real starts of the published dumps (Haier
HW80-B14959TU1-S of #112/#131, HW90-B14387TU1-S of #112, Candy BP 49SBL8-FR of #112);
the port matched it on all 54 and on 37,000 random cases
(apk2/analysis/issue131-wm-delay/2-motore-durata-hqd.md, strumenti/duration/).

Haier corrected the engine in 2.33.5 (apk3 decomp.txt:1322238-1323247). The expected
values of `App2335DurationTest`, and of the Candy starts of the fixture, are those of
that version's bytecode executed in Node on the same inputs.
"""
from __future__ import annotations

import json
import types
import unittest
from pathlib import Path

from tests._golden import install_stubs

install_stubs()

from custom_components.addhon.client.engine import hqd_duration  # noqa: E402
from custom_components.addhon.client.engine.hqd_duration import (  # noqa: E402
    delay_counts_to_end,
    delay_to_send,
    programme_duration,
    start_duration,
    started_programme_duration,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "wm_hqd_duration" / "cases.json"
MODELS: dict = json.loads(FIXTURE.read_text(encoding="utf-8"))["models"]
HW80 = "HW80-B14959TU1-S"


def _appliance(model: str = HW80, **overrides) -> types.SimpleNamespace:
    data = MODELS[model]
    fields = dict(
        appliance_type=data["type"],
        model_attributes=dict(data["model_attributes"]),
        brand="Haier",
        command_history=[],
        commands={},
    )
    fields.update(overrides)
    return types.SimpleNamespace(**fields)


def _category(model: str, program_name: str) -> types.SimpleNamespace:
    node = MODELS[model]["categories"][program_name]
    return types.SimpleNamespace(
        ancillary_group=node["ancillaryParameters"], remaining_times=node["remainingTimes"]
    )


def _start(model: str, index: int) -> dict:
    return MODELS[model]["starts"][index]


class ProgrammeDurationTest(unittest.TestCase):
    def test_real_starts_last_what_the_app_computes(self) -> None:
        for model, data in MODELS.items():
            for start in data["starts"]:
                with self.subTest(model=model, programme=start["programName"],
                                  expected=start["expected"]):
                    got = programme_duration(
                        _appliance(model),
                        _category(model, start["programName"]),
                        start["parameters"],
                        start["ancillaryParameters"],
                    )
                    self.assertEqual(start["expected"], got)

    def test_the_delayed_start_of_issue_131_lasts_108_minutes(self) -> None:
        # IOT_WASH_DARK, prCode 116, soak prewash on, main wash 15, three rinses:
        # 20 + 45 + 37 + 5 + 1, where the catalogue says a fixed 115.
        start = _start(HW80, 0)
        self.assertEqual("570", start["parameters"]["delayTime"])
        got = programme_duration(
            _appliance(), _category(HW80, start["programName"]),
            start["parameters"], start["ancillaryParameters"],
        )
        self.assertEqual(108.0, got)

    def test_without_formulas_the_catalogue_remaining_time_is_used(self) -> None:
        # validateResult @1366541-1366592: nothing to evaluate -> remainingTime.fixedValue.
        appliance = _appliance(model_attributes={"platform": "HQD"})
        category = types.SimpleNamespace(
            ancillary_group={},
            remaining_times={"remainingTime": {"typology": "fixed", "fixedValue": "63"}},
        )
        self.assertEqual(63.0, programme_duration(appliance, category, {"prCode": "1"}))

    def test_no_formula_and_no_catalogue_value_is_no_duration(self) -> None:
        appliance = _appliance(model_attributes={"platform": "HQD"})
        category = types.SimpleNamespace(ancillary_group={}, remaining_times=None)
        self.assertIsNone(programme_duration(appliance, category, {"prCode": "1"}))

    def test_off_hqd_there_is_no_duration(self) -> None:
        start = _start(HW80, 0)
        attributes = dict(MODELS[HW80]["model_attributes"], platform="CHG")
        self.assertIsNone(
            programme_duration(
                _appliance(model_attributes=attributes),
                _category(HW80, start["programName"]),
                start["parameters"],
                start["ancillaryParameters"],
            )
        )

    def test_a_zero_or_negative_result_is_no_duration(self) -> None:
        # Decision H4 of 2026-10-16: the app would use a negative one, we do not; a
        # zero falls back to the catalogue, here absent.
        category = types.SimpleNamespace(ancillary_group={}, remaining_times=None)
        for formula in ("2-9", "3-3"):
            with self.subTest(formula=formula):
                appliance = _appliance(
                    model_attributes={"platform": "HQD", "remainingTime": formula}
                )
                self.assertIsNone(programme_duration(appliance, category, {"prCode": "1"}))

    def test_a_single_positive_number_is_the_result_as_in_the_app(self) -> None:
        # checkValuesInLex @1366594-1366641: "0-5" is 5, not -5.
        category = types.SimpleNamespace(ancillary_group={}, remaining_times=None)
        appliance = _appliance(model_attributes={"platform": "HQD", "remainingTime": "0-5"})
        self.assertEqual(5.0, programme_duration(appliance, category, {"prCode": "1"}))

    def test_formulas_that_cite_themselves_are_no_duration(self) -> None:
        # Decision H2: the JavaScript stack overflow, whose result depends on its depth.
        # The shape the fuzz found: `#finalSpinDuration` inside finalSpinDuration.
        loop = '{"prCode":{"default":"#finalSpinDuration+2"}}'
        appliance = _appliance(
            model_attributes={
                "platform": "HQD",
                "remainingTime": "remainingTimeFinalSpin",
                "remainingTimeFinalSpin": loop,
                "finalSpinDuration": loop,
            }
        )
        category = types.SimpleNamespace(
            ancillary_group={},
            remaining_times={"remainingTime": {"typology": "fixed", "fixedValue": "63"}},
        )
        self.assertIsNone(programme_duration(appliance, category, {"prCode": "1"}))

    def test_no_category_or_no_model_is_no_duration(self) -> None:
        start = _start(HW80, 0)
        self.assertIsNone(programme_duration(_appliance(), None, start["parameters"]))
        self.assertIsNone(
            programme_duration(
                _appliance(model_attributes=None),
                _category(HW80, start["programName"]),
                start["parameters"],
            )
        )


def _minutes(formulas: dict, parameters: dict, *, kind: str = "WM", options=None,
             ancillaries=None, remaining_times=None):
    """The duration of a start under made-up formulas, on an HQD washer."""
    attributes = {"platform": "HQD"}
    for name, value in formulas.items():
        attributes[name] = value if isinstance(value, str) else json.dumps(value)
    appliance = types.SimpleNamespace(
        appliance_type=kind, model_attributes=attributes, options=options or {}
    )
    category = types.SimpleNamespace(
        ancillary_group=ancillaries or {}, remaining_times=remaining_times
    )
    return programme_duration(appliance, category, parameters)


class App2335DurationTest(unittest.TestCase):
    """What the 2.33.5 engine answers where the 2.30.7 one answered something else."""

    SPIN = {"spinSpeed": {"0": 0, "400|600|800": 3, "1000": 4, "1200": 5}}

    def _spin(self, parameters, tree=None):
        return _minutes(
            {"remainingTime": "remainingTimeFinalSpin+10",
             "remainingTimeFinalSpin": tree or self.SPIN},
            parameters,
        )

    def test_a_pipe_key_matches_a_whole_part_only(self) -> None:
        # "0" is a substring of "1200": 2.30.7 took 5 minutes for no spin at all.
        for speed, minutes in (("0", 10.0), ("600", 13.0), ("1200", 15.0)):
            with self.subTest(spinSpeed=speed):
                self.assertEqual(minutes, self._spin({"spinSpeed": speed}))

    def test_spaces_around_a_pipe_are_not_part_of_the_value(self) -> None:
        tree = {"spinSpeed": {"400 | 600": 3, "default": 7}}
        for speed in ("400", "600"):
            with self.subTest(spinSpeed=speed):
                self.assertEqual(13.0, self._spin({"spinSpeed": speed}, tree))

    def test_the_default_key_is_no_match_for_a_value(self) -> None:
        # A value spelled "default" goes on to a key that lists it, not to the fallback.
        tree = {"spinSpeed": {"default": 7, "default|1": 3}}
        self.assertEqual(13.0, self._spin({"spinSpeed": "default"}, tree))

    def test_default_covers_an_unlisted_and_an_absent_parameter(self) -> None:
        tree = {"spinSpeed": {"400|600": 3, "default": 7}}
        for parameters in ({"spinSpeed": "900"}, {"prCode": "1"}):
            with self.subTest(parameters=parameters):
                self.assertEqual(17.0, self._spin(parameters, tree))

    def test_an_option_slot_reads_its_parameter_through_the_models_options(self) -> None:
        formulas = {
            "remainingTime": "remainingTimePrewash+40",
            "remainingTimePrewash": {"opt1": {"0": 0, "default": "opt1+20"}},
        }
        options = {"opt1": "prewash"}
        self.assertEqual(61.0, _minutes(formulas, {"prewash": "1"}, options=options))
        self.assertEqual(40.0, _minutes(formulas, {"prewash": "0"}, options=options))

    def test_an_absent_option_slot_is_zero(self) -> None:
        formulas = {
            "remainingTime": "remainingTimePrewash+40",
            "remainingTimePrewash": {"opt1": {"0": 7, "default": 25}},
        }
        self.assertEqual(47.0, _minutes(formulas, {"prewash": "1"}))

    def test_an_option_slot_already_among_the_parameters_is_kept(self) -> None:
        formulas = {
            "remainingTime": "remainingTimePrewash+40",
            "remainingTimePrewash": {"opt1": {"0": 0, "default": 20}},
        }
        self.assertEqual(
            60.0,
            _minutes(formulas, {"opt1": "1", "prewash": "0"}, options={"opt1": "prewash"}),
        )

    def test_a_term_that_fails_counts_as_zero(self) -> None:
        # One unreadable term took the whole formula down to the catalogue's 63.
        formulas = {
            "remainingTime": "remainingTimeMainWash+remainingTimeRinse+5",
            "remainingTimeMainWash": {"prCode": {"default": 30}},
            "remainingTimeRinse": "{broken",
        }
        catalogue = {"remainingTime": {"typology": "fixed", "fixedValue": "63"}}
        self.assertEqual(
            35.0, _minutes(formulas, {"prCode": "1"}, remaining_times=catalogue)
        )

    def test_only_unreadable_terms_and_no_fallback_is_no_duration(self) -> None:
        # Where the app would show what is left of the formula, 5 minutes here, we show
        # and send nothing: no term was really worked out.
        cases = {
            "not JSON": "{broken",
            "not a finite number": {"prCode": {"default": "1/0"}},
            "an unbalanced expression": {"prCode": {"default": "("}},
        }
        for name, term in cases.items():
            with self.subTest(name):
                formulas = {"remainingTime": "remainingTimeRinse+5", "remainingTimeRinse": term}
                self.assertIsNone(_minutes(formulas, {"prCode": "1"}))

    def test_one_term_really_worked_out_keeps_the_app_answer(self) -> None:
        formulas = {
            "remainingTime": "remainingTimeMainWash+remainingTimeRinse+5",
            "remainingTimeMainWash": {"prCode": {"default": 0}},
            "remainingTimeRinse": "{broken",
        }
        self.assertEqual(5.0, _minutes(formulas, {"prCode": "1"}))

    def test_unreadable_terms_leave_the_catalogue_value(self) -> None:
        # Not the 5 minutes of the formula's constant, which the app would show.
        formulas = {"remainingTime": "remainingTimeRinse+5", "remainingTimeRinse": "{broken"}
        catalogue = {"remainingTime": {"typology": "fixed", "fixedValue": "63"}}
        self.assertEqual(
            63.0, _minutes(formulas, {"prCode": "1"}, remaining_times=catalogue)
        )

    def test_a_nested_expression_with_no_result_is_a_failed_term(self) -> None:
        # The search turns the NaN of the leaf "0/0" into 0 before the term sees it.
        catalogue = {"remainingTime": {"typology": "fixed", "fixedValue": "63"}}
        formulas = {
            "remainingTime": "remainingTimeMainWash+remainingTimeRinse+5",
            "remainingTimeMainWash": {"prCode": {"default": "0/0"}},
            "remainingTimeRinse": "{broken",
        }
        self.assertEqual(
            63.0, _minutes(formulas, {"prCode": "1"}, remaining_times=catalogue)
        )
        self.assertIsNone(_minutes(formulas, {"prCode": "1"}))

    def test_a_term_that_is_the_number_zero_is_worked_out(self) -> None:
        catalogue = {"remainingTime": {"typology": "fixed", "fixedValue": "63"}}
        for zero in ("0", {"prCode": {"default": "0"}}, {"prCode": {"default": "1-1"}}):
            with self.subTest(zero=zero):
                formulas = {
                    "remainingTime": "remainingTimeMainWash+remainingTimeRinse+5",
                    "remainingTimeMainWash": zero,
                    "remainingTimeRinse": "{broken",
                }
                self.assertEqual(
                    5.0, _minutes(formulas, {"prCode": "1"}, remaining_times=catalogue)
                )

    def test_a_term_that_is_no_finite_number_counts_as_zero(self) -> None:
        # Infinity and NaN, beside a term that is worked out.
        for expression in ("1/0", "0/0"):
            with self.subTest(expression=expression):
                formulas = {
                    "remainingTime": "remainingTimeMainWash+remainingTimeRinse+5",
                    "remainingTimeMainWash": {"prCode": {"default": 30}},
                    "remainingTimeRinse": {"prCode": {"default": expression}},
                }
                self.assertEqual(35.0, _minutes(formulas, {"prCode": "1"}))

    def test_an_identifier_without_a_value_counts_as_zero(self) -> None:
        formulas = {
            "remainingTime": "remainingTimeMainWash+5",
            "remainingTimeMainWash": {"prCode": {"default": "nothing+30"}},
        }
        self.assertEqual(35.0, _minutes(formulas, {"prCode": "1"}))

    def test_remaining_time_4_wins_over_3_and_loses_to_2(self) -> None:
        formulas = {"remainingTime": "9+1", "remainingTime3": "19+1", "remainingTime4": "29+1"}
        self.assertEqual(30.0, _minutes(formulas, {"prCode": "1"}))
        formulas["remainingTime2"] = "39+1"
        self.assertEqual(40.0, _minutes(formulas, {"prCode": "1"}))

    def test_keep_fresh_adds_no_minutes(self) -> None:
        formulas = {
            "remainingTime": "remainingTimeAntiWrinkle+40",
            "remainingTimeAntiWrinkle": {"permanentPressStatus": {"0": 0, "default": 1}},
        }
        self.assertEqual(40.0, _minutes(formulas, {"permanentPressStatus": "1"}))

    def test_the_standard_duration_of_a_wash_only_washer_dryer_start_has_no_drying(self) -> None:
        formulas = {
            "remainingTime": "remainingTimeMainDry+40",
            "remainingTimeMainDry": {"dryProgFlag": {"0": 0, "default": 50}},
        }
        parameters = {"dryProgFlag": "1", "dryTime": "0", "dryLevel": "0"}
        self.assertEqual(40.0, _minutes(formulas, parameters, kind="WD"))


class LexerTest(unittest.TestCase):
    def _value(self, expression: str, values: dict) -> float:
        tokens = hqd_duration._lex(expression, lambda token: values.get(token))
        return hqd_duration._evaluate(tokens)

    def test_the_rinse_expression_of_the_hw80(self) -> None:
        # (rinseIterationTime+2)*(rinseIterations-1)+rinseIterationTime, 9 and 3: 31.
        self.assertEqual(
            31.0,
            self._value(
                "(rinseIterationTime+2)*(rinseIterations-1)+rinseIterationTime",
                {"rinseIterationTime": 9.0, "rinseIterations": 3.0},
            ),
        )

    def test_a_decimal_comma_and_unary_minus(self) -> None:
        self.assertEqual(-5.0, self._value("-2*2.5", {}))

    def test_a_single_positive_number_wins_without_evaluating(self) -> None:
        # checkValuesInLex @1366594-1366641: "a-b" with a=0, b=10 gives 10.
        engine = hqd_duration._HqdEngine({}, {}, {}, None)
        self.assertEqual(10.0, engine._single_value([0.0, 10.0, "-"]))


class DelayCountsToEndTest(unittest.TestCase):
    def test_hqd_with_an_end_delay(self) -> None:
        self.assertTrue(delay_counts_to_end(_appliance()))

    def test_an_hqd_model_without_delay_type_counts_to_the_end_too(self) -> None:
        # The app tests `delayType !== 'start'` (@4077209-4077227).
        attributes = {"platform": "HQD"}
        self.assertTrue(delay_counts_to_end(_appliance(model_attributes=attributes)))

    def test_the_other_models_count_to_the_start(self) -> None:
        cases = (
            dict(model_attributes={"platform": "HQD", "delayType": "start"}),
            dict(model_attributes={"platform": "CHG", "delayType": "end"}),
            dict(model_attributes={}),
            dict(model_attributes=None),
            dict(brand="Hoover"),
            dict(appliance_type="TD"),
            dict(appliance_type="DW"),
        )
        for overrides in cases:
            with self.subTest(**overrides):
                self.assertFalse(delay_counts_to_end(_appliance(**overrides)))

    def test_the_candy_of_issue_112_counts_to_the_start(self) -> None:
        self.assertFalse(delay_counts_to_end(_appliance("BP 49SBL8-FR", brand="Candy")))

    def test_a_washer_dryer_counts_as_a_washer(self) -> None:
        self.assertTrue(delay_counts_to_end(_appliance(appliance_type="WD")))


class DelayToSendTest(unittest.TestCase):
    def test_rounded_to_the_half_hour_as_the_app(self) -> None:
        # getRightDelayTime @2646628: truncated, at least 30, Math.round to 30.
        cases = (
            (570, 108.0, 690, False),  # 678 -> 690, the start 12 minutes late
            (570, 105.0, 690, False),  # 675: a half rounds up
            (570, 104.9, 660, False),  # 674 truncated, then down
            (10, 5.0, 30, False),  # below 30 -> 30
            (1200, 108.0, 1320, False),
            (1350, 108.0, 1410, True),  # 1470 above the schema's bound
        )
        for chosen, duration, expected, capped in cases:
            with self.subTest(chosen=chosen, duration=duration):
                self.assertEqual((expected, capped), delay_to_send(chosen, duration))


class StartedProgrammeDurationTest(unittest.TestCase):
    def _waiting(self, *history_rows, categories=None) -> types.SimpleNamespace:
        start = _start(HW80, 0)
        category = _category(HW80, start["programName"])
        command = types.SimpleNamespace(
            categories=categories if categories is not None else {"iot_wash_dark": category}
        )
        return _appliance(command_history=list(history_rows), commands={"startProgram": command})

    @staticmethod
    def _row(command_name="startProgram", **command) -> dict:
        start = _start(HW80, 0)
        body = {
            "commandName": command_name,
            "programName": start["programName"],
            "parameters": dict(start["parameters"]),
            "ancillaryParameters": dict(start["ancillaryParameters"]),
        }
        body.update(command)
        return {"command": body}

    def test_the_newest_start_with_the_shadows_programme(self) -> None:
        appliance = self._waiting(self._row(command_name="setParameters"), self._row())
        self.assertEqual(108.0, started_programme_duration(appliance, "116"))
        self.assertEqual(108.0, started_programme_duration(appliance, 116))

    def test_a_newest_start_of_another_programme_is_not_used(self) -> None:
        # A start from the panel never reaches /history: the newest row is older.
        appliance = self._waiting(self._row())
        self.assertIsNone(started_programme_duration(appliance, "115"))

    def test_no_start_in_the_history(self) -> None:
        self.assertIsNone(started_programme_duration(self._waiting(), "116"))
        appliance = self._waiting(self._row(command_name="stopProgram"))
        self.assertIsNone(started_programme_duration(appliance, "116"))

    def test_a_programme_missing_from_the_catalogue(self) -> None:
        appliance = self._waiting(self._row(), categories={})
        self.assertIsNone(started_programme_duration(appliance, "116"))


class StartDurationTest(unittest.TestCase):
    """Issue #138: the estimate of a start body, the one the cycle log keeps beside the
    start it sends: the category its `programName` names, as for `/history`."""

    HW90 = "HW90-B14387TU1-S"

    def _appliance(self, start, categories=None):
        category = _category(self.HW90, start["programName"])
        command = types.SimpleNamespace(
            categories=categories if categories is not None else {"iot_wash_bed_linen": category}
        )
        return _appliance(self.HW90, commands={"startProgram": command})

    def _bed_linen(self) -> dict:
        return next(start for start in MODELS[self.HW90]["starts"]
                    if start["programName"] == "PROGRAMS.WM_WD.IOT_WASH_BED_LINEN")

    def test_the_hw90_bed_linen_start_lasts_86_minutes(self) -> None:
        start = self._bed_linen()
        self.assertEqual(86.0, start["expected"])
        self.assertEqual(86.0, start_duration(self._appliance(start), start))

    def test_nothing_without_the_category_or_the_parameters(self) -> None:
        start = self._bed_linen()
        self.assertIsNone(start_duration(self._appliance(start, categories={}), start))
        self.assertIsNone(start_duration(_appliance(self.HW90, commands={}), start))
        self.assertIsNone(start_duration(self._appliance(start), {**start, "parameters": None}))
        self.assertIsNone(start_duration(self._appliance(start), None))
        # Ancillaries that are not a map count as none, as for a `/history` start.
        self.assertEqual(
            programme_duration(self._appliance(start), _category(self.HW90, start["programName"]),
                               start["parameters"], None),
            start_duration(self._appliance(start), {**start, "ancillaryParameters": "x"}),
        )


class StartEstimateTest(unittest.TestCase):
    """Issue #138: `HonAppliance.start_estimate`, which the transport asks for the cycle
    log beside a start it sends: whole minutes, half up, None rather than raising."""

    HW90 = StartDurationTest.HW90

    def _estimate(self, *args, appliance=None):
        from custom_components.addhon.client.engine.appliance import HonAppliance

        start = StartDurationTest._bed_linen(self)
        if appliance is None:
            appliance = StartDurationTest._appliance(self, start)
        return HonAppliance.start_estimate(appliance, *args) if args else (
            HonAppliance.start_estimate(
                appliance, "startProgram", start["programName"], start["parameters"],
                start["ancillaryParameters"],
            )
        )

    def test_the_hw90_bed_linen_start_is_estimated_at_86_minutes(self) -> None:
        self.assertEqual(86, self._estimate())
        self.assertIs(int, type(self._estimate()))

    def test_half_a_minute_rounds_up(self) -> None:
        from unittest import mock

        for minutes, whole in ((85.5, 86), (85.49, 85)):
            with self.subTest(minutes=minutes), mock.patch.object(
                hqd_duration, "programme_duration", return_value=minutes
            ):
                self.assertEqual(whole, self._estimate())

    def test_none_for_another_command_no_estimate_or_a_failure(self) -> None:
        from unittest import mock

        start = StartDurationTest._bed_linen(self)
        self.assertIsNone(self._estimate("settings", start["programName"],
                                         start["parameters"], start["ancillaryParameters"]))
        self.assertIsNone(self._estimate("startProgram", "PROGRAMS.WM_WD.UNKNOWN",
                                         start["parameters"], None))
        with mock.patch.object(hqd_duration, "programme_duration",
                               side_effect=RuntimeError("boom")):
            self.assertIsNone(self._estimate())
        with mock.patch.object(hqd_duration, "programme_duration",
                               return_value=float("nan")):
            self.assertIsNone(self._estimate())


if __name__ == "__main__":
    unittest.main()
