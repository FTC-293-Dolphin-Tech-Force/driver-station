# FTC Driver Station

<img src="driver_station/assets/team-logo.svg" alt="293 Dolphin Tech Force" width="300">

The driver station of FTC Team 293, Dolphin Tech Force, sponsored by Cape Henry Collegiate in Virginia Beach, VA.

A FIRST Tech Challenge driver station for PC, written in Python with [Plotly Dash](https://dash.plotly.com).
It connects to a robot over Wi-Fi and runs OpModes, much like the Driver Station app on a phone or Driver Hub.
It is modelled on Epiteugma's [FtcDriverStation](https://github.com/Epiteugma/FtcDriverStation), and its protocol layer is a
port of [librobocol](https://github.com/Epiteugma/librobocol).

> **For practice only.** Official matches require the official Driver Station app.
>
> So far this has been tested on Linux against its built-in simulator, **not on a real robot**. For the first run, put the
> robot on blocks with its wheels off the ground, and keep the power switch within reach.

## Install

Python 3.11 or newer.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

On Windows, write `python` for `python3` and `.venv\Scripts\python` for `.venv/bin/python`.

## Run

Try it without a robot:

```bash
python3 main.py --sim
```

With a robot:

1. Close every other driver station. The robot accepts only one.
2. Join the robot's Wi-Fi network.
3. Run `python3 main.py`.

`main.py` finds the libraries in `.venv` by itself, so there is nothing to activate. A browser window opens at
<http://127.0.0.1:8050>. Only this computer can open that page. Press Ctrl+C in the terminal to quit.

The robot is looked for at 192.168.43.1 (Control Hub) and 192.168.49.1 (phone). Use `--robot IP` for another address, and
`--help` for the other options.

### If it does not connect

| The status bar says | What to do |
|---|---|
| Looking for the robot… | Check the Wi-Fi network, and let Python receive UDP port 20884 through the firewall. |
| Another driver station is connected | Close the other one and wait a few seconds. |
| *The terminal says* Cannot use UDP port… | Another copy of this program is still running. Close it first. |
| Robot uses robocol N, not M | The robot has another SDK version. Start with `--robocol-version N`. |

## What it does

- **Robot control**: choose, initialize, start and stop OpModes; telemetry; errors with their stack trace; and a match timer
  that can go from autonomous to TeleOp by itself. Tick **Show graph** to plot telemetry values below the telemetry text.
- **Configuration**: edit, scan, activate, import, export and delete the robot's hardware configurations. Saving a
  configuration also activates it, which restarts the robot.
- **Keyboard**: choose which key stands for which gamepad input, separately for gamepads 1 and 2.
- **Graphing**: plot any number in the telemetry over time, and export it as CSV.
- **Field view**: show the robot on the field from the `x`, `y` and `heading` values in the telemetry.

Graphing and Field view can be open in windows of their own.

## Gamepads

Press **Start + A** on a controller to make it gamepad 1, or **Start + B** for gamepad 2 (Options + Cross or Circle on a
PlayStation controller). It buzzes to confirm.

The **Keyboard** buttons in the status bar make the keyboard act as a gamepad while a driver station window has the focus.
Both gamepads start with these keys:

| Keys | Gamepad | Keys | Gamepad |
|---|---|---|---|
| W A S D | left stick | Q, E | left, right bumper |
| Arrow keys | right stick | Z, C | left, right trigger |
| Space, B, X, Y | A, B, X, Y | Left Shift, Right Shift | left, right stick button |
| I J K L | D-pad | Enter, Backspace | Start, Back |

Change them on the **Keyboard** page: click a key, then press the one to use instead. Ctrl, Alt, Esc, Caps Lock and the Windows
or Command key cannot be used.

Both gamepads can be the keyboard at the same time once they share no keys. While they do share keys, switching one on
switches the other off, so that no key ever drives both.

The keys are saved in `~/.config/ftc-driver-station/keyboard.json` (Windows: `%APPDATA%\ftc-driver-station`, macOS:
`~/Library/Application Support/ftc-driver-station`). To try them out, run Mecanum Drive with `--sim`: its telemetry shows what
each gamepad is doing.

If a controller is reported to have no known button layout, set `SDL_GAMECONTROLLERCONFIG` to its line from
[SDL_GameControllerDB](https://github.com/mdqinc/SDL_GameControllerDB).

## When the robot stops by itself

- When every driver station window has been closed for 3 seconds.
- When you quit the program, or press Disconnect.
- When the robot hears nothing from the driver station for about 2 seconds. The robot does this itself, for instance when the
  Wi-Fi drops or this computer crashes.

These are a safety net. The Stop button is still the way to stop the robot.

## Colors and logo

| Color | Used for |
|---|---|
| Team red `#d7124d` | The logo, Stop and errors. Nothing else, so that Stop is easy to find. |
| Team blue `#446581`, darker `#2c4458` | Buttons, links and the menu. |
| Slate `#78919c` | The logo. |

They are set at the top of `driver_station/assets/style.css`.

The logo is traced from a 268 × 172 pixel picture supplied by the team, with its lettering set in the similar Open Sans. To use
the original artwork, save it as SVG over `driver_station/assets/team-logo.svg` (with the name) and `team-mark.svg` (without the name, for
the browser tab).

## Code

| | |
|---|---|
| `main.py` | Starts everything. |
| `robocol/` | Packet encoding and decoding only. No sockets, no dependencies. |
| `driver_station/link.py` | The UDP connection: discovery, heartbeats, command retries, sending gamepads. |
| `driver_station/station.py` | What the robot is doing, and what may be done next. |
| `driver_station/gamepads.py` | Controllers and the keyboard. |
| `driver_station/keymap.py` | Which key stands for which gamepad input. |
| `driver_station/simulator.py` | The simulated robot behind `--sim` and the tests. |
| `driver_station/ui/` | The browser pages. |

`robocol` can be used by itself:

```python
from robocol import Telemetry, deserialize

packet = deserialize(data)
if isinstance(packet, Telemetry):
    print(packet.data_strings)
```

Run the tests with `.venv/bin/python -m pytest`.

`Telemetry.serialize()` differs from librobocol on purpose. The original leaves out the last 4 bytes of the packet; this port
follows the FTC SDK. Only robots send telemetry, so a driver station is not affected either way.

## Licences

See [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) for the parts that come from other projects.
