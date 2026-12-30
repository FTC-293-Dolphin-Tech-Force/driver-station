"""The practice match timer: 30 s autonomous, 8 s transition, 2 min TeleOp."""

from __future__ import annotations

import math
from enum import Enum

AUTONOMOUS = "AUTONOMOUS"
TELEOP = "TELEOP"


class Phase(Enum):
    AUTONOMOUS = 30
    TRANSITION = 8
    TELEOP = 120


class MatchTimer:
    """Tracks time only. The station decides what to do when a phase ends."""

    def __init__(self) -> None:
        self.use_for_autonomous = False
        self.use_for_teleop = False
        self.run_teleop_after_autonomous = False
        self.phase: Phase | None = None
        self._ends_at = 0.0

    def reset(self) -> None:
        self.phase = None

    def begin(self, phase: Phase, now: float) -> None:
        self.phase = phase
        self._ends_at = now + phase.value

    def op_mode_started(self, flavor: str, now: float) -> None:
        if flavor == AUTONOMOUS and self.use_for_autonomous:
            self.begin(Phase.AUTONOMOUS, now)
        elif flavor == TELEOP and self.use_for_teleop:
            self.begin(Phase.TELEOP, now)
        else:
            self.reset()

    def expired(self, now: float) -> Phase | None:
        """Return the phase that just ended, once, and clear it."""
        if self.phase is None or now < self._ends_at:
            return None
        phase, self.phase = self.phase, None
        return phase

    def seconds(self, now: float, selected_flavor: str | None, teleop_queued: bool) -> int:
        """Whole seconds to display: the time left, or the full duration before the start."""
        if self.phase is not None:
            seconds = max(0.0, self._ends_at - now)
        elif selected_flavor == AUTONOMOUS and self.use_for_autonomous:
            seconds = Phase.AUTONOMOUS.value
        elif selected_flavor == TELEOP and self.use_for_teleop:
            seconds = Phase.TELEOP.value
        else:
            seconds = 0
        if teleop_queued and self.use_for_teleop:
            seconds += Phase.TELEOP.value
        return math.ceil(seconds)


def format_time(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"
