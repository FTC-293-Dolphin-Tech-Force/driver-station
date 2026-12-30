"""Rumble effects sent by the robot (`gamepad1.rumble(...)` and friends)."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

CONTINUOUS = -1


@dataclass(frozen=True)
class RumbleStep:
    large: int  # 0 to 255, the strong left motor
    small: int  # 0 to 255, the weak right motor
    duration_ms: int  # CONTINUOUS holds the step until the next effect


@dataclass(frozen=True)
class RumbleEffect:
    user: int
    steps: tuple[RumbleStep, ...]


def parse_rumble_effect(text: str) -> RumbleEffect | None:
    """Parse the SDK's JSON: {"user":1,"steps":[{"large":255,"small":0,"duration":250}]}."""
    try:
        data = json.loads(text)
        user = int(data["user"])
        steps = tuple(
            RumbleStep(_level(step["large"]), _level(step["small"]), max(CONTINUOUS, int(step["duration"])))
            for step in data["steps"]
        )
    except (ValueError, KeyError, TypeError, OverflowError):
        return None
    return RumbleEffect(user, steps) if user in (1, 2) else None


def _level(value: float) -> int:
    return max(0, min(255, round(value)))


class RumblePlayer:
    """Answers "how strongly should this driver's gamepad rumble right now?"."""

    def __init__(self) -> None:
        self._effects: dict[int, tuple[RumbleEffect, float]] = {}

    def play(self, effect: RumbleEffect, now: float) -> None:
        """Start an effect, replacing the one that user has running."""
        self._effects[effect.user] = (effect, now)

    def stop_all(self) -> None:
        self._effects.clear()

    def level(self, user: int, now: float) -> tuple[int, int]:
        """The current (large, small) motor levels."""
        if user not in self._effects:
            return 0, 0
        effect, started = self._effects[user]
        ends = started
        for step in effect.steps:
            ends += math.inf if step.duration_ms == CONTINUOUS else step.duration_ms / 1000
            if now < ends:
                return step.large, step.small
        del self._effects[user]
        return 0, 0
