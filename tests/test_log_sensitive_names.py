# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Static guard: no logger call is handed a secret-looking value in clear.

Every module of the integration is parsed with `ast`. A call to a logger method
(debug/info/warning/error/exception/critical/log on a receiver named `*logger`, such
as `_LOGGER` or a local `logger`) fails the test when any of its arguments, at any
depth, references a name or attribute whose identifier contains `mac`, `serial`,
`email`, `token`, `password` or `mobile_id`. A reference inside a call to one of the
project's redactors (`redact_*`, `_redact_*`, `_redacted_*`, `_mask_*`, `_scrub_*`) is
the redacted form and is not inspected.

This is broader than test_log_identity_redaction.py, which keeps its per-file lists
of exact identity names: here every file is covered by substring, so a new log line
that reaches for `serial_number`, `self._email` or `new_token` fails without anyone
having to list it first.

What the rule flags but is not a secret is listed in `_ALLOWED`, one entry per
(file, enclosing function, identifier), each with its reason. Widening the rule to
make one of them pass is not the fix: add a reasoned entry instead, and an entry that
no longer matches anything fails the test so the list cannot rot.
"""
from __future__ import annotations

import ast
import re
import unittest
from collections.abc import Iterator
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "addhon"

_LOG_METHODS = frozenset(
    {"debug", "info", "warning", "error", "exception", "critical", "log"}
)
_SENSITIVE = ("mac", "serial", "email", "token", "password", "mobile_id")
# The redactors already in use: redact_id/_redact_email/_redacted_body/_mask_favourites/
# _scrub_cloud_text and their siblings.
_REDACTOR = re.compile(r"^_?(redact|mask|scrub)")

# (path relative to the component, enclosing function, identifier) -> reason.
_ALLOWED: dict[tuple[str, str, str], str] = {
    ("select.py", "current_option", "token"): (
        "`token` is the program code or label read off the program select "
        "(str of programName/prCode), not a credential"
    ),
}


def _is_logger_call(node: ast.AST) -> bool:
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _LOG_METHODS
    ):
        return False
    receiver = node.func.value
    if isinstance(receiver, ast.Name):
        name = receiver.id
    elif isinstance(receiver, ast.Attribute):
        name = receiver.attr
    else:
        return False
    return name.lower().endswith("logger")


def _is_redactor_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        name = func.id
    elif isinstance(func, ast.Attribute):
        name = func.attr
    else:
        return False
    return bool(_REDACTOR.match(name))


def _sensitive_refs(node: ast.AST) -> Iterator[str]:
    """Identifiers under `node` that look like a secret, redactor calls excluded."""
    if _is_redactor_call(node):
        return
    ident = None
    if isinstance(node, ast.Name):
        ident = node.id
    elif isinstance(node, ast.Attribute):
        ident = node.attr
    if ident is not None and any(word in ident.lower() for word in _SENSITIVE):
        yield ident
    for child in ast.iter_child_nodes(node):
        yield from _sensitive_refs(child)


def _offenders(tree: ast.AST) -> Iterator[tuple[int, str, str]]:
    """(line, enclosing function, identifier) for every flagged logger argument."""

    def visit(node: ast.AST, function: str) -> Iterator[tuple[int, str, str]]:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if _is_logger_call(node):
            arguments = list(node.args) + [kw.value for kw in node.keywords]
            for argument in arguments:
                for ident in _sensitive_refs(argument):
                    yield node.lineno, function, ident
        for child in ast.iter_child_nodes(node):
            yield from visit(child, function)

    yield from visit(tree, "<module>")


def _scan(source: str) -> list[tuple[int, str, str]]:
    return list(_offenders(ast.parse(source)))


class ScannerSelfTest(unittest.TestCase):
    """The rule itself, on small snippets."""

    def test_bare_and_nested_references_are_flagged(self) -> None:
        cases = {
            "_LOGGER.debug('%s', mac)": "mac",
            "_LOGGER.info('%s', self._serial_number)": "_serial_number",
            "_LOGGER.warning('%s', str(email))": "email",
            "_LOGGER.error(f'token={access_token}')": "access_token",
            "_LOGGER.debug('%s' % password)": "password",
            "_LOGGER.log(10, '%s', entry.mobile_id)": "mobile_id",
            "logger.warning('%s', {'m': device.macAddress})": "macAddress",
            "self._logger.info('%s', new_refresh_token)": "new_refresh_token",
            "_LOGGER.debug('x', extra={'e': user_email})": "user_email",
        }
        for source, ident in cases.items():
            with self.subTest(source=source):
                self.assertEqual([ident], [hit[2] for hit in _scan(source)])

    def test_redacted_references_are_not_flagged(self) -> None:
        for source in (
            "_LOGGER.debug('%s', redact_id(mac))",
            "_LOGGER.debug('%s', redact_mac(self._mac))",
            "_LOGGER.debug('%s', _redact_email(data.get('email')))",
            "_LOGGER.debug('%s', _redact_email(email))",
            "_LOGGER.info('%s', _redacted_body(token_payload))",
            "_LOGGER.debug('%s', _scrub_cloud_text(serial))",
            "_LOGGER.debug('%s', debug_utils.redact_identity(serial_number))",
        ):
            with self.subTest(source=source):
                self.assertEqual([], _scan(source))

    def test_non_logger_calls_and_string_keys_are_not_flagged(self) -> None:
        for source in (
            "print(mac)",
            "result.append(token)",
            "_LOGGER.debug('%s', data.get('email') is None)",
            "_LOGGER.debug('has %s', 'token')",
        ):
            with self.subTest(source=source):
                self.assertEqual([], _scan(source))

    def test_enclosing_function_is_reported(self) -> None:
        source = "def outer():\n    def inner():\n        _LOGGER.debug('%s', mac)\n"
        self.assertEqual([(3, "inner", "mac")], _scan(source))


class LogSensitiveNamesTest(unittest.TestCase):
    """Every module of the integration."""

    def _all_hits(self) -> list[tuple[str, int, str, str]]:
        hits = []
        files = sorted(COMPONENT.rglob("*.py"))
        self.assertGreater(len(files), 50, "component sources not found")
        for path in files:
            rel = path.relative_to(COMPONENT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for line, function, ident in _offenders(tree):
                hits.append((rel, line, function, ident))
        return hits

    def test_no_logger_call_passes_a_secret_looking_name(self) -> None:
        offenders = [
            f"{rel}:{line} in {function}(): {ident}"
            for rel, line, function, ident in self._all_hits()
            if (rel, function, ident) not in _ALLOWED
        ]
        self.assertEqual(
            [],
            offenders,
            "logger call with a value named like a MAC, serial, email, token, password "
            "or mobile_id: wrap it in a redactor (debug_utils.redact_*), or, if it is "
            "not a secret, add a reasoned entry to _ALLOWED",
        )

    def test_every_allowed_entry_still_matches(self) -> None:
        seen = {(rel, function, ident) for rel, _line, function, ident in self._all_hits()}
        stale = sorted(key for key in _ALLOWED if key not in seen)
        self.assertEqual([], stale, "stale _ALLOWED entries: remove them")


if __name__ == "__main__":
    unittest.main()
