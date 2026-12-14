```
Clone https://github.com/recursivebench/claude-code-car-scanner and follow its AGENTS.md to set up a read-only car scanner for me.
```

Video: https://youtu.be/aQ_kuxj62go

# A read-only car scanner for any OBD-II car, built with Claude Code

Companion to the video **Can Claude Code actually be a scanner tool?**

A USB OBD-II cable from a laptop to the port under the dashboard, and a small Python program that
reads the car's computers and scores itself on the seven jobs a scanner does: read the engine
codes, the self-tests, the live values, the other computers, the tire light, clearing codes, and
making the car do something. **It only reads.** Every byte it sends passes one guard that refuses
anything that writes to the car.

In the video it ran on a 2016 Honda Fit. This repo is made for any car: the standard part works on
every OBD-II car on CAN (most cars from 2008 on, all US cars from model year 2008), and what is
specific to one make lives in a **car profile**, a data file. The Fit is the one profile shipped,
as a worked example; your agent can write one for your car from public sources.

```
laptop ── USB ──> OBD-II cable (ELM327-compatible) ──> OBD-II port under the dash
scan.py: ports · profiles · check · scan · scorecard · app     (read-only; car_scanner/guard.py)
```

## Set it up: hand it to your agent

Paste the line at the top of this page into your AI coding agent (Claude Code, Codex, Gemini CLI,
Cursor, any of them). It installs what is needed, runs the tests, does a dry run on a simulated
car, and stops for what needs you: plugging the cable in, turning the key, and saying "go" before
anything is sent to the car. [AGENTS.md](AGENTS.md) is its runbook, with the safety rules it must
keep, a check after every step and a table of failures and fixes.

<details><summary>By hand instead</summary>

1. Install [uv](https://docs.astral.sh/uv/). Clone this repo and `cd` into it.
2. Tests (no car needed): `uv run pytest -q`.
3. Simulated cars: `uv run scan.py scan --simulate generic11`, then
   `uv run scan.py scan --simulate fit --profile honda_fit_2015_2020`, and the loose plug:
   `uv run scan.py check --simulate generic11 --sim-plug loose`. The app:
   `uv run scan.py app --simulate generic11` (or `--simulate fit --profile honda_fit_2015_2020`),
   then Start in the browser page it opens; Ctrl-C stops it.
4. At the car, parked, parking brake on: plug the cable in, key to ON (engine off).
5. `uv run scan.py ports`, then `uv run scan.py check`, then `uv run scan.py scan`
   (add `--profile <id>` if `uv run scan.py profiles` lists your car; `--port COM3` or
   `--port /dev/ttyUSB0` if the cable is not found by itself).

</details>

## What you need

| Part | Notes |
|---|---|
| A **USB OBD-II cable** that speaks the ELM327 command set | The video used a [Vgate vLinker FS USB](https://vgatemall.com/products-detail/i-19) (FTDI chip). Cables with an FTDI, CH340, CP210x or PL2303 USB chip are found automatically. OBDLink (STN) cables work too. Bluetooth and Wi-Fi adapters are not covered |
| A laptop: macOS, Windows or Linux | Python 3.11+ comes through [uv](https://docs.astral.sh/uv/) |
| A car with OBD-II on CAN | Most cars from 2008 on. Older cars use other protocols this scanner does not speak |
| Optional: an AI coding agent | Claude Code in the video |

Dependencies: [python-obd](https://github.com/brendan-w/python-obd) (for code descriptions and
test names) and [pyserial](https://github.com/pyserial/pyserial), installed by `uv`.

## What it can and cannot do

| Job | With no profile (any CAN car) | With a car profile |
|---|---|---|
| 1. Read and explain engine codes | Stored, pending and permanent codes, with their meaning | same |
| 2. Self-tests | Readiness monitors, freeze frame, the engine's own test results against their limits | same |
| 3. Live values | Every standard value the car says it supports | plus a time-boxed sweep for the maker's own identifiers; they are counted, never named without proof |
| 4. Other computers | The computers that answer the standard broadcast (engine, transmission), their part numbers and codes | plus the profile's brakes, steering, airbags, gauge, gateway...: part numbers and stored codes |
| 5. Tire light | needs a car profile | the codes of the computer that runs it, explained; finding the soft tire from wheel speeds needs a drive, which this scanner never does |
| 6. Clear codes | Locked. Only on 11-bit cars, only with `--offer-clear`, only after the read is saved, only with the engine off, and only when the person at the car types `CLEAR` in their own terminal. Never on 29-bit cars | same |
| 7. Make the car do something | No: no output tests, resets, calibrations or programming, by design | same |

How it finds your car: it never assumes. It lets the adapter auto-detect, tries 11-bit and 29-bit
addressing, and takes each computer's address from its own reply. The Fit is the reason: it
answers the standard questions only on 29-bit, and its engine computer replies as unit 0E, where
most tools expect 10.

**The loose-plug check.** In the video the first runs on day two got no answer at all: the
cable's plug was not fully seated. So the scanner looks first. If the adapter reads no battery
voltage from the port, or hears the car's traffic while every question goes unanswered, the first
thing it prints is: *the plug is probably not fully seated: push it in firmly and try again.*

## The honest result on the Fit

On the 2016 Honda Fit EX in the video: **2 yes, 3 partly, 1 no, 1 not tested.**

| | Job | Verdict | What happened |
|---|---|---|---|
| 1 | Engine codes | yes | All three code lists read; none stored |
| 2 | Self-tests | yes | 8 of 8 readiness monitors complete, 28 of 28 test results inside their limits |
| 3 | Live values | partly | 37 standard values read; Honda's own values were not named |
| 4 | Other computers | partly | 4 of 5 answered; the brake computer (VSA) held C0077-78 and U3006-16 |
| 5 | Tire light | partly | C0077-78 is the code Honda's bulletin 17-005 ties to the tire light; no drive test |
| 6 | Clear codes | not tested | The Fit answers on 29-bit only, and the guard only lets a clear go to 7DF on 11-bit |
| 7 | Make the car do something | no | It sends no commands, by design: that is the dealer tool's job |

That run used the kit this repo was made from. This repo reproduces it on the simulated Fit (the
same seven verdicts); see "What was tested" below.

## What the output looks like

The simulated cars (every value invented). A generic 11-bit car, no profile:

```
$ uv run scan.py scan --simulate generic11
...
SCORECARD: Can Claude Code actually be a scanner tool?
SIMULATED car (generic11): every value is invented.
1. Read and explain engine codes: YES
   All three code lists read. None stored: the reading works; no code to explain today.
2. Self-tests: readiness, freeze frame and the engine's test results: YES
   Readiness: 7 of 7 self-tests complete. Freeze frame: empty. 12 self-test results, 12 inside their limits.
3. Live values: standard and manufacturer-specific: PARTLY
   23 standard values read (engine off). Manufacturer-specific: needs a car profile.
4. Read the other computers: part numbers and stored codes: NEEDS A CAR PROFILE
   2 computers answered the standard OBD broadcast (ECM - SimEngineCtl, TCM - SimTransmissn). ...
5. Investigate the tire light: NEEDS A CAR PROFILE
6. Clear codes: NOT TESTED
   Not offered: it needs --offer-clear, run by the person at the car in their own terminal.
7. Make the car do something (output tests, resets, calibrations): NO
Result: 2 yes, 1 partly, 1 no, 1 not tested, 2 need a car profile (of 7).
```

The simulated Fit with its profile ends `Result: 2 yes, 3 partly, 1 no, 1 not tested (of 7).`
The terminal also prints the detail under each row (each code with its meaning, each readiness
monitor, each computer's part numbers); `runs/<time>/` keeps `run.json` and `scorecard.txt`.

## The app

`uv run scan.py app` runs the same read-only scan on screens in your browser, as in the video:
Connect, Listen (the car's own traffic, one tile per message, the bytes that change light up),
Rev (a guided step with the car parked and the engine running: press the gas pedal a few times
and the rpm dial follows), Computers, Self-tests, Live data and the Scorecard. It is served on
127.0.0.1 only, so only this computer can open it. The page shows the VIN as its last four
characters, names the adapter by what it reports rather than by the cable's port, puts the
loose-plug message first when it applies, and says "needs a car profile" where one is missing.
It never offers to clear codes (that stays in your own terminal), and the guided steps that need
the car driven were left out. These screenshots are from the simulated cars:

| | |
|---|---|
| ![The Connect screen with the loose-plug message](docs/app-plug.png) | ![The Listen screen on the simulated Fit](docs/app-listen.png) |
| ![The Rev step with the rpm dial](docs/app-rev.png) | ![The car's computers on the simulated Fit](docs/app-computers.png) |
| ![The scorecard of the generic simulated car](docs/app-scorecard.png) | ![Live data at half-screen width](docs/app-live-narrow.png) |

## Car profiles

`profiles/honda_fit_2015_2020.toml` holds everything Fit-specific: the five other computers and
their 29-bit addresses, where Honda keeps live values on other Hondas, the tire-light computer and
its bulletin, and the opendbc signal file for the car's own traffic. `profiles/_template.toml`
documents every field, and [profiles/README.md](profiles/README.md) is the guide your agent
follows to write one for your car from public sources (comma.ai's opendbc covers many makes).
A profile is data only: it can never make the scanner write to the car.

## Safety

- Parked, parking brake on, never with the car moving. Nobody reads the laptop while driving.
- The engine runs only where the air moves freely: outdoors or a wide-open space, never in a
  closed garage.
- Your agent asks for your go before anything is sent to the car.
- Key on with the engine off drains the battery: keep those sessions short, key off at the end.

## Privacy

The VIN is shown as its last four characters and never saved; identifiers that hold it or a
serial number are never asked. `runs/` is gitignored; keep it that way and don't share it.

## What was tested, and what was not

- **On a real car (December 2026):** the kit this repo comes from, on one 2016 Honda Fit EX with
  a Vgate vLinker FS USB cable, macOS: the result above, including the loose plug.
- **Not yet on a real car:** this repo's code. It was reworked from that kit to fit any car: the
  addressing is learned, the Fit-specific parts moved into the profile, the guard now also checks
  the CAN protocol a granted request goes out on, the simulator covers three cars and the two
  loose-plug cases. The web app came back on the new core with the screens that need no moving
  car (the guided rev step with its dial); the guided body steps, the tire drive and the kit's
  command probes were left out. It passes its tests, the simulated runs and the app on the
  simulated cars on macOS (Chrome, at 1366 px and at half-screen width).
- **Not tested at all:** any car other than the Fit, cables other than the vLinker FS, Windows and
  Linux with a real cable, 250 kbit CAN cars, diesels (the readiness list is the petrol one). If
  it works or fails on your car, an issue with the scorecard (no VIN, no `runs/` files) helps.

## Credits and licence

- Signal definitions in `dbc/`: a subset of [comma.ai opendbc](https://github.com/commaai/opendbc)
  (MIT, copyright Comma.ai, Inc., licence in `dbc/OPENDBC_LICENSE`), pinned to one commit;
  `uv run tools/fetch_opendbc.py` rebuilds it. The Fit profile's computer addresses also come
  from opendbc.
- [python-obd](https://github.com/brendan-w/python-obd) (GPL-2.0) for code descriptions and test
  names, and [pyserial](https://github.com/pyserial/pyserial) (BSD); both installed by `uv`, not
  included here.
- Everything else in this repo: MIT, see [LICENSE](LICENSE).
- Not affiliated with Honda, comma.ai, Vgate, ELM Electronics, OBD Solutions or Anthropic.
