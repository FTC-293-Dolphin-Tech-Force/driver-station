"""The launcher in the project folder."""

import shutil
import subprocess
import sys
from pathlib import Path

LAUNCHER = Path(__file__).parent.parent / "main.py"


def test_options_are_passed_on(tmp_path):
    result = subprocess.run([sys.executable, LAUNCHER, "--help"], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0 and "--sim" in result.stdout


def test_missing_libraries_are_explained(tmp_path):
    launcher = shutil.copy(LAUNCHER, tmp_path)
    # -S hides the installed libraries.
    result = subprocess.run([sys.executable, "-S", launcher], capture_output=True, text=True)
    assert result.returncode == 1 and "pip install" in result.stderr
