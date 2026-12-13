"""Rebuild dbc/honda_fit_gk_subset.dbc from comma.ai's opendbc at a pinned commit.

opendbc is MIT-licensed (copyright Comma.ai, Inc.); its licence is copied to
dbc/OPENDBC_LICENSE. This script downloads the Honda generator files the 2018-20 Fit's DBC
(``acura_ilx_2016_can_generated``, per opendbc/car/honda/values.py) is built from, keeps only
the messages listed in KEEP (what a 2016 Fit EX without Honda Sensing could plausibly send),
and writes them with a header naming the source and commit.

Usage (Mac or any machine with internet; the car laptop does not need to run it):
    uv run tools/fetch_opendbc.py            # rewrite the subset
    uv run tools/fetch_opendbc.py --check    # exit 1 if the committed subset differs
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.request
from pathlib import Path

COMMIT = "7ee5b97b6e8b6d456c2c257bf55ec481d99de42c"
COMMIT_DATE = "2026-12-05"
BASE = f"https://raw.githubusercontent.com/commaai/opendbc/{COMMIT}/opendbc/dbc/generator/honda/"
FILES = (
    "_honda_common.dbc",
    "_gearbox_common.dbc",
    "_steering_sensors_b.dbc",
    "_steering_control_a.dbc",
    "_nidec_common.dbc",
    "_nidec_scm_group_a.dbc",
    "_nidec_scm_group_b.dbc",
)
# Message IDs kept, decimal as in the DBC. Left out: ADAS/camera/radar messages (a 2016 Fit EX
# has no Honda Sensing), hybrid-only and electric-parking-brake messages.
KEEP = (
    145, 148, 304, 316, 342, 344, 380, 399, 401, 419, 420, 422, 427, 432, 464, 487, 490,
    597, 660, 662, 773, 777, 804, 806, 884, 891, 892, 1029, 1302,
)  # fmt: skip
OUT = Path(__file__).resolve().parent.parent / "dbc" / "honda_fit_gk_subset.dbc"

HEADER = f"""\
CM_ "Honda Fit (GK) subset of comma.ai opendbc, MIT licence, see dbc/OPENDBC_LICENSE";
CM_ "Source: https://github.com/commaai/opendbc/tree/{COMMIT}/opendbc/dbc/generator/honda";
CM_ "Commit {COMMIT} ({COMMIT_DATE}); files: {", ".join(FILES)}";
CM_ "opendbc builds the 2018-20 Fit DBC (acura_ilx_2016_can_generated) from these files.";
CM_ "Regenerate with: uv run tools/fetch_opendbc.py. Unverified on a 2016 Fit.";
"""


def _fetch(name: str) -> str:
    with urllib.request.urlopen(BASE + name, timeout=30) as resp:  # noqa: S310 - fixed host
        return resp.read().decode("utf-8")


def build_subset(texts: list[str], keep: tuple[int, ...] = KEEP) -> str:
    """Select message blocks, comments and value tables for the kept IDs.

    Args:
        texts: DBC file contents, in FILES order.
        keep: Message IDs to keep.

    Returns:
        The subset DBC text (without header). The first definition of an ID wins.
    """
    blocks: dict[int, list[str]] = {}
    extras: list[str] = []
    for text in texts:
        current: int | None = None
        for line in text.splitlines():
            m = re.match(r"^BO_\s+(\d+)\s", line)
            if m:
                cid = int(m.group(1))
                current = cid if cid in keep and cid not in blocks else None
                if current is not None:
                    blocks[current] = [line]
                continue
            if line.startswith(" SG_") and current is not None:
                blocks[current].append(line)
                continue
            if not line.strip():
                current = None
                continue
            m = re.match(r"^(?:CM_ SG_|VAL_)\s+(\d+)\s", line)
            if m and int(m.group(1)) in keep:
                extras.append(line)
    body = "\n\n".join("\n".join(blocks[cid]) for cid in sorted(blocks))
    return body + "\n\n" + "\n".join(dict.fromkeys(extras)) + "\n"


def main() -> None:
    """Download, build and write (or check) the subset."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true", help="compare instead of writing")
    args = parser.parse_args()
    try:
        texts = [_fetch(name) for name in FILES]
    except OSError as exc:
        print(f"ERROR: could not download opendbc files: {exc}", file=sys.stderr)
        sys.exit(1)
    subset = HEADER + "\n" + build_subset(texts)
    if args.check:
        same = OUT.exists() and OUT.read_text(encoding="utf-8") == subset
        print("subset matches opendbc" if same else "subset DIFFERS from opendbc")
        sys.exit(0 if same else 1)
    OUT.write_text(subset, encoding="utf-8")
    print(f"Wrote {OUT} ({subset.count('BO_ ')} messages)")


if __name__ == "__main__":
    main()
