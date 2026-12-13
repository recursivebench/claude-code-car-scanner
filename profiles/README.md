# Car profiles: how to add one for your car

A profile is one TOML file, `profiles/<id>.toml`, with the parts of a scan that differ from make
to make. The scanner works without one; a profile fills in rows 3 to 5 of the scorecard (live
values from the maker's own identifiers, the other computers, the tire light). `_template.toml`
documents every field. `honda_fit_2015_2020.toml` is a complete worked example.

These steps are written for the agent that sets the scanner up. Work only from sources you can
name; a guessed address is worse than none, because the row then says "did not answer" instead of
"needs a car profile".

## 1. Know the car

Ask the human for make, model, generation if they know it, model year, market (US, EU, ...),
engine and transmission. Never ask for the VIN. Run the generic scan first
(`uv run scan.py scan`): its output says whether the car answers on 11-bit or 29-bit CAN and
which computers answered the standard broadcast. Most of a car's computers use the same kind
of address, but not always (the Fit's own traffic is on 11-bit while it answers OBD on 29-bit),
so take each address from the source; the scanner reads each computer on the kind its address is.

## 2. Find the other computers' addresses

- **comma.ai opendbc** (github.com/commaai/opendbc, MIT): `opendbc/car/<make>/fingerprints.py`
  lists, per car, firmware versions keyed by `(Ecu.<name>, <request address>, <sub-address>)`,
  e.g. `(Ecu.vsa, 0x18da28f1, None)` (29-bit) or `(Ecu.abs, 0x7b0, None)` (11-bit). Those request
  addresses are what the profile's `request` takes. `values.py` in the same folder often names
  more computers. Pin the commit you read in `sources`.
- **Reply addresses.** 29-bit: the reply to `18DAxxF1` is always `18DAF1xx` (the loader checks).
  11-bit: most makers reply on the request plus 8 (`7B0` -> `7B8`), but not all; use what the
  source says, and if it says nothing, write request plus 8 and say so in `notes`.
- Other public sources: the maker's service information if the human has it, well-documented
  open-source projects. Forum posts are weak; mark them as such in `sources`.
- `role` is one of: engine, transmission, brakes, steering, airbags, gauge, gateway, body,
  climate, other. The engine is always `request = "learned"`: the scanner takes its address from
  the car's own reply (the Fit's engine answers as unit 0E where opendbc lists 10).
- Never a broadcast address (7DF, 18DB33F1): the loader refuses it.

## 3. Live values (optional)

`sweep` ranges are identifiers (service 22, read-only) the scanner asks for, one at a time, within
its time budget. Add a range only with a source saying that maker uses it (the Fit's ranges are
from other Hondas, and say so). `F400-F4FF` (standard values under a second address, ISO 14229-1)
and `F100-F1FF` (identification) are safe generic choices for the engine. Never give the airbags
computer a range: the loader refuses it and the scanner never sweeps it. Keep `gap_s` at 0.05 s
or more (0.1 s for gateways) and the `sweep_share` values adding up to 1 or less.

## 4. The tire light (optional)

From the owner's manual: direct TPMS (a sensor in each wheel) or indirect (from the ABS wheel
speeds). Name the computer that runs it in `[tire_light] computer` (its role) and say how in
`how`. Under `[tire_light.codes]`, add a code only with its source: a service bulletin (NHTSA's
site lists manufacturer bulletins by vehicle), the maker's service information. The key is the
first five characters (`C0077` matches `C0077-78`).

## 5. Signals for the car's own traffic (optional)

opendbc's `opendbc/dbc/` has DBC files for many platforms. Copy only the messages you need into
`dbc/<make_model>_subset.dbc` with a header naming the source and commit, keep the licence file
next to it (`dbc/OPENDBC_LICENSE` is opendbc's), and point `[dbc] file` at it. The scanner only
listens (silent monitoring); the DBC lets it name what it heard.

## 6. Check it

1. `uv run scan.py profiles` lists the new id (a mistake prints the field and the rule).
2. `uv run pytest -q` still passes.
3. `uv run scan.py scan --simulate generic11 --profile <id>` runs to the end. The simulated car
   does not have your car's computers, so they show "no answer"; this only proves the file loads
   and nothing crashes.
4. At the car, with the human's go (AGENTS.md step 8): `uv run scan.py scan --profile <id>`.
   Every profile computer that shows `no answer` is either not fitted or has a wrong address.
5. Set `tested` to what actually happened ("on one 2019 <model>, US, with <cable>, <month year>")
   and write what you saw in `notes`.

A profile can never make the scanner write to the car: the guard (`car_scanner/guard.py`) does
not read profiles, and nothing in a profile can turn a refusal off.
