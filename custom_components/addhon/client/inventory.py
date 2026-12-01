# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The account's appliance inventory, reduced to what a change of it means.

The setup builds its appliances from the cloud's list (`NativeHon.setup`) once; a
device added to or removed from the account, or one whose firmware or series changes,
shows up only at the next reload. The signature below is read from the RAW list, on
both sides of the comparison, so the entries the setup drops on purpose (an empty MAC,
the virtual wine cellar, an inventory-only row) are in the baseline as in every later
read and never look new. Owner's decisions of 2026-11-27
(apk2/analysis/repo-esterni-2026-11-27/G-robustezza.md B).
"""
from __future__ import annotations

from typing import Any

# The list entry's keys the catalog cache already guards on
# (transport/command_catalog_contract.py).
_VERSION_KEYS = ("firmwareId", "fwVersion", "series", "seriesVersion")

Signature = dict[str, tuple[str, ...]]


def inventory_signature(entries: Any) -> Signature:
    """MAC -> (firmwareId, fwVersion, series, seriesVersion) of every list entry
    that names a MAC. Anything else in the list is ignored."""
    signature: Signature = {}
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, dict):
            continue
        mac = entry.get("macAddress")
        if isinstance(mac, str) and mac:
            signature[mac] = tuple(str(entry.get(key) or "") for key in _VERSION_KEYS)
    return signature


def inventory_changes(baseline: Signature, current: Signature) -> dict[str, int]:
    """How many appliances were added, removed or changed firmware or series."""
    return {
        "added": len(current.keys() - baseline.keys()),
        "removed": len(baseline.keys() - current.keys()),
        "updated": sum(
            1 for mac in baseline.keys() & current.keys() if baseline[mac] != current[mac]
        ),
    }


class InventoryWatch:
    """Confirms a change over two reads in a row before it is reported."""

    def __init__(self, baseline: Signature) -> None:
        self._baseline = baseline
        self._candidate: Signature | None = None
        self._removed: frozenset[str] = frozenset()

    @property
    def removed(self) -> frozenset[str]:
        """The baseline's MACs missing from the last CONFIRMED list (C2-3): empty
        before any change was confirmed and once the list is back to the baseline.
        An unconfirmed read leaves it as it was."""
        return self._removed

    def observe(self, current: Signature) -> dict[str, int] | None:
        """The changes to report after this read, {} when back to the baseline,
        None while unconfirmed (first read of a new inventory) or unchanged."""
        if current == self._baseline:
            self._candidate = None
            self._removed = frozenset()
            return {}
        if current != self._candidate:
            self._candidate = current
            return None
        self._removed = frozenset(self._baseline.keys() - current.keys())
        return inventory_changes(self._baseline, current)
