"""Format report numbers without changing calculation or model precision."""

import json
import math
import re


# Consume JSON strings whole so digits in IDs, dates and messages stay intact.
JSON_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)')


def format_number(value):
    if not math.isfinite(value):
        raise ValueError("Report number must be finite")
    if value == 0:
        return "0.00"
    return format(value, ".2f" if abs(value) >= 1 else "#.2g")


def report_json(data, indent=None):
    """Keep JSON types and integer counters while formatting float tokens."""
    text = json.dumps(data, ensure_ascii=False, indent=indent, allow_nan=False)

    def replace(match):
        number = match.group(1)
        if number is not None and any(c in number for c in ".eE"):
            return format_number(float(number))
        return match.group(0)

    return JSON_TOKEN.sub(replace, text)
