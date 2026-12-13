"""Keep the VIN (and VIN-shaped text) out of everything the scanner shows or saves.

The VIN is read once, from the standard service 09 02, so the scanner can say "VIN ends in 4321"
and nothing more. Its full text never reaches the screen, run.json or scorecard.txt unless the
person asks for it on the screen with ``--show-vin``; it is never written to a file. Identifiers
that hold a VIN or a serial number (22 F190, 22 F18C) are not asked at all.
"""

from __future__ import annotations

import re
from typing import Any

# ISO 3779: 17 characters, digits and capital letters except I, O and Q.
VIN_RE = re.compile(r"[A-HJ-NPR-Z0-9]{17}")
PRIVATE_DIDS = (0xF190, 0xF18C)  # VIN, ECU serial number


def mask_vin(vin: str) -> str:
    """``*************4321`` for a 17-character VIN; stars only for anything too short."""
    vin = vin.strip()
    if len(vin) < 8:
        return "*" * len(vin)
    return "*" * (len(vin) - 4) + vin[-4:]


def scrub_text(text: str) -> str:
    """Mask every VIN-shaped run of 17 characters inside `text`."""
    return VIN_RE.sub(lambda m: mask_vin(m.group(0)), text)


def scrub_tree(value: Any) -> Any:
    """Every string inside a JSON-ready value, VIN-shaped runs masked."""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, list | tuple):
        return [scrub_tree(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub_tree(v) for k, v in value.items()}
    return value
