# AGENTS.md: set this read-only car scanner up for your human

You are an AI coding agent (Claude Code, Codex, Gemini CLI, Cursor, or any other) and your human
wants to scan their car the way the video did. This file is the whole job. Work through it top to
bottom from the repo root and run every check. Do everything yourself except the parts marked
**HUMAN**; for those, ask, wait for the answer, and go on.

**Done means:**
1. The tests pass, the three simulated runs in step 3 print what step 3 says, and the app comes
   up on the simulator for the generic car and the Fit (step 3b). No car needed.
2. At the car, with the human's go: `uv run scan.py check` reported where the car answers, and
   `uv run scan.py scan` printed a scorecard from the real car (steps 4 to 9).
3. You told the human what it found in plain words, including what it does not prove (step 11),
   and the key is off.

Step 4 asks whether the human has the cable and is at the car. If not, stop there with done 1 and
tell them what the rest needs (step 4 says what to say).

## What this is

`scan.py` talks to an ELM327-compatible USB OBD-II cable and **only reads**. Its core needs
nothing about the car: it finds where the car answers (11-bit or 29-bit CAN, learned from the
replies, never assumed), then reads the standard data every OBD-II car has (SAE J1979 services
01, 03, 06, 07, 09 and 0A) and scores seven scanner jobs. A **car profile** (`profiles/<id>.toml`,
data only) adds the make-specific parts: the other computers' addresses, where live values hide,
the tire-light computer, a signal file. Without one, those rows say "needs a car profile".
Every byte goes through `car_scanner/guard.py`, which refuses anything that writes to the car.

Commands: `ports`, `profiles`, `check`, `scan`, `scorecard`, and `app`: the same read-only scan
on screens in the browser (Connect, Listen, Rev, Computers, Self-tests, Live data, Scorecard),
served on 127.0.0.1 only. Add `--simulate generic11`, `generic29` or `fit` to `check`, `scan` or
`app` for a simulated car (no cable needed).

## Rules you must keep

- **Read only. Never weaken, bypass or edit the guard** (`car_scanner/guard.py`, the one write
  path `ElmLink._write`, the airbag rule in `car_scanner/profiles.py`), never talk to the serial
  port yourself (no serial terminal, no `screen`, no pyserial snippets, no raw `AT` or hex
  commands), and never add a request outside the read services. If the guard refuses something,
  that is it doing its job: report it, do not loosen it.
- **Nothing that commands the car.** No output tests, actuator tests, resets, relearns,
  calibrations, coding, programming or security access, even if asked. Nothing that defeats
  emissions controls (disabling monitors, deleting EGR or DPF, tuning): refuse that outright.
- **Clearing codes stays locked.** Never on your own initiative and never as a fix. Only when the
  car's owner asks for it in their own words, and only after you told them what it erases (the
  scan prints the list: codes, freeze frame, readiness monitors; the car can fail an inspection
  until it has been driven enough; clearing does not fix the cause). Then the **human** runs
  `uv run scan.py scan --offer-clear` in **their own terminal** and types `CLEAR` themselves.
  Never type it for them, never pipe or script the input, never fake a terminal. On a car that
  answers on 29-bit (the Fit is one) the clear is refused by design; do not try to change that.
- **The car never moves while anything runs.** Parked, in P (or neutral with the parking brake
  on), parking brake on. Never run a command with the car moving, and never ask the driver to
  read the laptop while driving.
- **Engine running only with good airflow**: outdoors or a wide-open space, never in a closed
  garage (exhaust gas kills). Ask where the car is before any step with the engine on.
- **Every step that sends to the car needs the human's go at the car.** Before each `check` or
  `scan` against the real car, tell them in one line what it will do and how long it takes, and
  wait for "go". Simulated runs (`--simulate`) need no go.
- **The VIN stays private.** Never pass `--show-vin` unless the human asks to see it on their
  screen; never paste a VIN into the chat, an issue or a commit. Never commit or share `runs/`
  (gitignored; keep it so).
- **Commands return on their own**, except `app`, which serves its page until Ctrl-C. `check`
  takes about 15 s, `scan` about a minute (about three with a profile: the sweep for live values
  is 120 s, `--sweep-seconds` changes it). Ctrl-C stops any of them cleanly. A key at ON with the
  engine off drains the battery: keep sessions short.
- **The app stays on this computer.** It binds 127.0.0.1 and has no option to do otherwise; never
  expose it (no tunnel, no port forwarding, no proxy). It never clears codes: that stays in the
  human's terminal (step 10).
- If a check fails, read the output and use the table at the end before changing anything.
- **Where the repo lives.** Clone it into the human's home folder (`~/claude-code-car-scanner`;
  on Windows `$HOME\claude-code-car-scanner`), not a temporary folder: they may run commands from
  it at the car. Whenever you hand the human a command, start it with `cd` to that folder.

## Steps

Commands work in a macOS or Linux shell and in Windows PowerShell unless marked.

1. **Where you are, then tools.** If you cloned this repo into a temporary folder, clone it again
   into the human's home folder (see "Where the repo lives" above) and work there.
   `git --version` and `uv --version` must both print a version. Install uv if
   missing: macOS/Linux `curl -LsSf https://astral.sh/uv/install.sh | sh` (then a new shell, or
   `export PATH="$HOME/.local/bin:$PATH"`); Windows PowerShell
   `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"` (then a
   new PowerShell window). uv brings its own Python 3.11 or newer.
2. **Tests.** `uv run pytest -q` must end with `92 passed`. The first run downloads python-obd,
   pyserial, pytest and ruff. No car or cable is involved (one test opens a local socket on
   127.0.0.1).
3. **Dry run on the simulator.** Each takes a few seconds; every value is invented.
   - `uv run scan.py scan --simulate generic11`: first lines `SIMULATED car: a generic car
     answering on 11-bit CAN ...` and `Car profile: none (the generic scan)`, a line
     `2 computers answered the standard broadcast; the engine computer replies from 7E8 (unit 0).`,
     the scorecard, and
     the line `Result: 2 yes, 1 partly, 1 no, 1 not tested, 2 need a car profile (of 7).`
   - `uv run scan.py scan --simulate fit --profile honda_fit_2015_2020`: `The car answers
     standard questions on 18DB33F1 (functional 29-bit) ...`, `the engine computer replies from
     18DAF10E (unit 0E)`, and `Result: 2 yes, 3 partly, 1 no, 1 not tested (of 7).` (the video's
     result on the real Fit).
   - `uv run scan.py check --simulate generic11 --sim-plug loose`: the **first** line is
     `PLUG: The plug is probably not fully seated: push it in firmly and try again.` and the
     command exits with code 2. That is the message the human will see if it happens at the car.
   Each run leaves a folder under `runs/simulated/`; harmless and gitignored. The simulator's
   clock is virtual, so "120 s in all" for the Fit's sweep passes in about a second. In the Fit's
   scorecard, row 4 counts the profile's five other computers; the progress line before it counts
   only the one computer that answered the standard broadcast.

   **3b. The app on the simulator.** `uv run scan.py app --simulate generic11` prints
   `Car scanner app: http://127.0.0.1:8765/` and opens it in the browser (another free port from
   8765 up if that one is busy; `--no-browser` skips opening it). The simulated car runs at a real
   car's speed, so the screens move. On the page: **Start the scan** (or Space); the Listen screen
   fills with tiles; the Rev step waits with **Continue** and **Skip** (the simulated engine then
   revs three times and the dial follows); the run ends on the Scorecard with
   `Result: 2 yes, 1 partly, 1 no, 1 not tested, 2 need a car profile (of 7)`, about 25 s after
   Start. Ctrl-C in the terminal stops it. Then the same with
   `uv run scan.py app --simulate fit --profile honda_fit_2015_2020`: the Listen tiles carry the
   profile's message names, the Computers screen shows six computers (the brakes one holds
   C0077-78), and the Scorecard ends `2 yes, 3 partly, 1 no, 1 not tested (of 7)` after about a
   minute (its sweep is 30 s when simulated). With `--sim-plug half` the Connect screen shows the
   loose-plug message first. If you cannot look at a browser yourself, drive it from the terminal
   (`curl -X POST http://127.0.0.1:8765/api/start`, `curl -X POST http://127.0.0.1:8765/api/advance`
   at the Rev step, `curl http://127.0.0.1:8765/api/state` for what the page shows) and ask the
   human to look at it.
4. **HUMAN: the car and the cable.** Ask, one question at a time if needed:
   - Do they have a USB OBD-II cable and are they at the car with this laptop now? If not, stop
     here and tell them: the tests and the simulated cars work; the rest needs the cable in the
     car's OBD-II port and this laptop, about 10 minutes parked with the key at ON, and on
     Windows possibly a driver update (step 6). They can come back to you at the car.
   - The car's make, model, year and market (US, EU, ...). **Not the VIN.**
   - Which cable? USB, ELM327-compatible (the video: Vgate vLinker FS USB). Bluetooth and Wi-Fi
     adapters are not covered by this runbook.
   - Where is the car? It must be parked, parking brake on; for any engine-running step, outdoors
     or in a wide-open space.
5. **Pick a profile.** `uv run scan.py profiles` lists them. If one matches the car (make, model
   and years), use `--profile <id>` from here on. If none does, go on without one: the generic
   scan is the right first run on any car. Writing a profile comes after it works (see "Adding a
   car profile"); do not guess addresses.
6. **HUMAN: plug in, key on.** Ask them to plug the cable firmly into the OBD-II port (under the
   dashboard on the driver's side; the car's manual shows where) and the USB end into this
   laptop, then turn the key to ON with the engine off (push-button cars: press START without
   the brake pedal, once or twice until the dash lights up). Wait until they say it is done.
   Then `uv run scan.py ports`: one line should say `<- likely the OBD cable`. If not:
   - **Windows:** Device Manager (right-click Start). A warning icon or "error code 28" on the
     cable means no driver: **HUMAN** right-clicks it, Update driver, Search automatically. FTDI
     cables can need this twice (USB Serial Converter, then USB Serial Port). CH340 cables: if
     Windows Update finds nothing, the driver comes from the chip maker, WCH.
   - **Linux:** `ls /dev/ttyUSB*`. If opening it is denied: **HUMAN** runs
     `sudo usermod -aG dialout $USER`, then logs out and in.
   - **macOS:** `ls /dev/cu.*`. Nothing new: unplug and replug, try another USB port.
   - Several candidates: pass the right one with `--port` on every command below.
7. **The check, with the human's go.** Say: "I'm about to ask the car who answers: about 15
   seconds, nothing is changed. Go?" On go: `uv run scan.py check`. You want `Result: the car
   answers on ...; N computer(s) answered; engine computer replies from ...`.
   - First line `PLUG: ...`: tell the human exactly that line, ask them to push the plug in firmly
     (it should go in straight and stop solid), and run `check` again after their go. In the
     video it took two tries.
   - `NO ANSWER: ...`: the key is probably not at ON, or the car is not OBD-II on CAN. Ask about
     the dash lights, then again after their go.
   - `ERROR: ...`: the table below.
8. **The scan, with the human's go.** Say what it does (about a minute, or three with a profile;
   reads only) and wait for go. Then `uv run scan.py scan` (plus `--profile <id>` and `--port`
   as needed). It prints its progress, the scorecard with details under each row, and the run
   folder. Read the whole scorecard before you summarise it. If the human would rather watch it
   on screens, `uv run scan.py app` (same options) runs the same read in the browser; its Rev
   step needs the engine running (step 9's rules), and Skip is the answer when it is not.
9. **HUMAN, optional: engine running.** Live values mean more with the engine running. Only if
   the car is outdoors or in a wide-open space, parked, parking brake on. Ask whether they want
   to; on yes, wait until they say it is running, then (with their go) `scan` again. Then ask
   them to switch the engine off again.
10. **HUMAN, only if the owner asked for it: clear codes.** Follow the clear-codes rule above
    exactly. Engine off, key at ON. Tell them what will be erased, then hand them this to run in
    their own terminal: `cd <this folder>` and `uv run scan.py scan --offer-clear` (plus the same
    `--profile` and `--port`). It reads everything first, saves it, prints what a clear erases,
    and waits for them to type `CLEAR`. Afterwards read the new scorecard's row 6 with them.
11. **Tell the human what you found, then finish.** In plain words: the check-engine light and
    any codes with their meaning (a code names the circuit or system that failed a test, not the
    broken part); readiness (incomplete monitors are normal shortly after a clear or a battery
    change); self-test results outside their limits, if any; the battery voltage it read (about
    12.4 to 12.7 V for a rested battery; a key-on reading is not a battery test); the other
    computers and their codes; the tire-light row. Say what it does not prove: a scanner reads
    what the car reports; it does not diagnose. Then ask them to turn the key off and unplug the
    cable. Their run is in `runs/` and stays private.

## When it does not work

| What you see | Cause and fix |
|---|---|
| Tests fail on import | Run from the repo root with `uv run`. uv must be able to download packages; allow network access |
| `ERROR: No OBD cable found` | No USB serial port from a known chip: step 6. If `ports` lists the cable, pass `--port`. Another program (a phone-link app, a serial terminal, an earlier run) may hold the port: close it |
| `ERROR: More than one USB serial port` | Pass `--port` with the cable's one (unplug it and run `ports` again to see which disappears) |
| `ERROR: The plug is probably not fully seated ... No ELM327-compatible adapter answered` | The adapter is not getting power from the car: push the plug in. Also try `--baud 38400` or `--baud 115200` |
| `PLUG: ...` as the first line | Exactly what it says: step 7 |
| `NO ANSWER: the car did not answer any question` | Key not at ON, a car without OBD-II on CAN (most cars before 2008 in the US, earlier elsewhere), or the plug: step 7 |
| `WARNING: N questions in a row got no answer after the car had answered` | The plug worked loose during the scan, or the key went off. Fix it and run `scan` again |
| `ERROR: Refusing to send ...: Nothing was sent to the car.` | The guard did its job. Do not loosen it. If a plain read was refused, report it to the human as a bug with the line it names |
| Row 4 or 5 says `NEEDS A CAR PROFILE` | Expected without a profile. "Adding a car profile" below |
| Row 6 `Not sent: this car's engine computer listens on the 29-bit address` | By design: the clear only ever goes to 7DF on 11-bit CAN |
| A profile computer shows `no answer at ...` | Its address in the profile is wrong for this car, or the computer is not fitted. Fix the profile from a better source; never guess |
| `ERROR: no profile ...` or a profile error | The message names the field and the rule; fix the file |

## Adding a car profile

Only after the generic scan works on the car. Follow [profiles/README.md](profiles/README.md):
every address and range from a public source you can name (comma.ai's opendbc is the first place
to look), `tested` set honestly, airbags never swept (the scanner refuses it anyway), then
`uv run scan.py profiles`, `uv run pytest -q` and a scan with the new `--profile`. Profiles are
data: never change Python code to make a profile work.

## Map

- `scan.py`: the commands.
- `car_scanner/guard.py`: the read-only allow-list and its one locked exception (the clear).
- `car_scanner/elm.py`: the adapter link; `_write` is the only write path.
- `car_scanner/route.py`: learns where the car answers and each computer's address.
- `car_scanner/scanner.py`: the scan's phases; `scorecard.py`: the seven rows; `plug.py`: the
  loose-plug check; `live.py`: standard values; `privacy.py`: the VIN mask.
- `car_scanner/profiles.py` and `profiles/`: car profiles; `dbc/`: the Fit's signal file
  (opendbc, MIT).
- `car_scanner/app.py`, `events.py` and `static/`: the on-screen app (127.0.0.1 only; what the
  page gets is scrubbed: VIN last four, no device path).
- `car_scanner/simulator.py`: the simulated adapter and cars.
- `tests/`: no car, no network (one local socket on 127.0.0.1).
