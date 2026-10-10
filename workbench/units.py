"""SPICE-style engineering notation: parse "4.7k", "100nF", "1meg" and format back."""

from __future__ import annotations

import math
import re

# Order matters: "meg" and "mil" must be tried before the single-letter "m".
_SUFFIXES = {
    "t": 1e12,
    "g": 1e9,
    "meg": 1e6,
    "k": 1e3,
    "mil": 25.4e-6,
    "m": 1e-3,
    "u": 1e-6,
    "µ": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
}

_VALUE_RE = re.compile(
    r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)(meg|mil|[tgkmuµnpf])?[a-zΩ]*$",
    re.IGNORECASE,
)


def parse_value(text: str) -> float:
    """Parse a SPICE number. Trailing unit letters are ignored, as SPICE does ("10kOhm" -> 1e4)."""
    m = _VALUE_RE.match(text.strip())
    if not m:
        raise ValueError(f"not a SPICE number: {text!r}")
    number, suffix = m.groups()
    scale = _SUFFIXES[suffix.lower()] if suffix else 1.0
    return float(number) * scale


def try_parse_value(text: str) -> float | None:
    try:
        return parse_value(text)
    except ValueError:
        return None


_FORMAT_STEPS = [(1e12, "T"), (1e9, "G"), (1e6, "Meg"), (1e3, "k"), (1.0, ""),
                 (1e-3, "m"), (1e-6, "u"), (1e-9, "n"), (1e-12, "p"), (1e-15, "f")]


def format_value(value: float, digits: int = 4) -> str:
    """Format a number with an engineering suffix that SPICE can read back."""
    if value == 0 or not math.isfinite(value):
        return str(value)
    mag = abs(value)
    for scale, suffix in _FORMAT_STEPS:
        if mag >= scale * 0.9999999:
            return f"{value / scale:.{digits}g}{suffix}"
    return f"{value:.{digits}g}"
