"""Starts the FTC driver station.

    python3 main.py          connect to the robot
    python3 main.py --sim    try it with a simulated robot
    python3 main.py --help   show every option
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
VENV_PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
REQUIRED = ("dash", "plotly", "pygame")


def use_project_python() -> None:
    """If this Python lacks the libraries, start again with the one in .venv, which has them."""
    if all(importlib.util.find_spec(name) for name in REQUIRED):
        return
    if not VENV_PYTHON.exists() or Path(sys.prefix).resolve() == VENV.resolve():
        python = Path(sys.executable).name
        sys.exit(
            "The driver station's libraries are not installed. Run these two commands once, then try again:\n\n"
            f'  {python} -m venv "{VENV}"\n'
            f'  "{VENV_PYTHON}" -m pip install -e "{ROOT}"\n'
        )
    command = [str(VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]]
    if os.name != "nt":
        os.execv(command[0], command)
    # Windows cannot replace a running program, so wait for the new one. It handles Ctrl+C itself.
    process = subprocess.Popen(command)
    while True:
        try:
            sys.exit(process.wait())
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    use_project_python()

    from driver_station.__main__ import main

    main()
