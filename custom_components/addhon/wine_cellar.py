# Copyright (C) 2026 tis24dev
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Wine cellar (WC) temperatures and programs, as the hOn app handles them.

The app shows and sets a wine cellar zone in WHOLE degrees: `convertReadWCTemp`
(apk2 decomp.txt:2086362) rounds the shadow value with `Math.round` for display, and
its temperature control steps by 1 within the programme's own bounds
(decomp.txt:2979476-2979560). The cellar's `settings` command declares 5..20 in
tenths, 151 values the app never offers; the HWS77GDAU1 of discussion #62 reports its
setpoints converted back from Fahrenheit (8 reads 7.8, 16 reads 16.1).
"""
from __future__ import annotations

import math


def whole_degrees(value) -> int | None:
    """`value` rounded to a whole degree as JavaScript's `Math.round` does, or None.

    `Math.round` rounds a half UP (7.5 -> 8, -7.5 -> -7), not to even as Python's
    `round` does (`round(8.5)` is 8), so the rounding is spelled out. None for a value
    that is missing or not a finite number.
    """
    if value is None:
        return None
    try:
        number = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return math.floor(number + 0.5)
