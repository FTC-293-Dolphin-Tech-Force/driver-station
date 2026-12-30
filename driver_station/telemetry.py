"""Turns telemetry packets into display text and numeric time series."""

from __future__ import annotations

import math
import re
from collections import deque

from robocol import Telemetry

# "caption : value", which is what telemetry.addData() produces.
_NUMBER = re.compile(r"^(.*?) : (-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)$")

HISTORY_SECONDS = 300
_MAX_POINTS = 20_000


def _is_system_key(key: str) -> bool:
    return len(key) > 1 and key.startswith("$") and key.endswith("$")


def display_text(packet: Telemetry) -> str:
    """The telemetry as the official driver station shows it."""
    lines = [value for key, value in packet.data_strings.items() if not _is_system_key(key)]
    lines += [f"{key} : {value:.4f}" for key, value in packet.data_numbers.items()]
    return "\n".join(lines)


def numeric_values(packet: Telemetry) -> dict[str, float]:
    """Every number in the packet by caption, including several on one line ("x : 1 | y : 2")."""
    values: dict[str, float] = {}
    for key, text in packet.data_strings.items():
        if _is_system_key(key):
            continue
        for line in text.splitlines():
            for item in line.split(" | "):
                if match := _NUMBER.match(item.strip()):
                    values[match[1].strip()] = float(match[2])
    values.update(packet.data_numbers)
    return {key: value for key, value in values.items() if key and math.isfinite(value)}


class TelemetryHistory:
    """The last few minutes of every numeric telemetry value."""

    def __init__(self) -> None:
        self.start: float | None = None
        self._series: dict[str, deque[tuple[float, float]]] = {}

    def add(self, packet: Telemetry, now: float) -> None:
        values = numeric_values(packet)
        if values and self.start is None:
            self.start = now
        for key, value in values.items():
            self._series.setdefault(key, deque(maxlen=_MAX_POINTS)).append((now, value))
        for key, points in list(self._series.items()):
            while points and now - points[0][0] > HISTORY_SECONDS:
                points.popleft()
            if not points:
                del self._series[key]

    def clear(self) -> None:
        self._series.clear()
        self.start = None

    @property
    def keys(self) -> list[str]:
        return sorted(self._series, key=str.casefold)

    def points(self, key: str, since: float = 0.0) -> list[tuple[float, float]]:
        return [point for point in self._series.get(key, ()) if point[0] >= since]

    def latest(self, key: str) -> float | None:
        points = self._series.get(key)
        return points[-1][1] if points else None

    def rows(self) -> list[list[object]]:
        """All data as a table: a header, then one row per timestamp."""
        keys = self.keys
        by_time: dict[float, dict[str, float]] = {}
        for key in keys:
            for time, value in self._series[key]:
                by_time.setdefault(time, {})[key] = value
        start = self.start or 0.0
        rows: list[list[object]] = [["timestamp_ms", "t_s", *keys]]
        for time in sorted(by_time):
            row = by_time[time]
            rows.append([round(time * 1000), round(time - start, 3), *(row.get(key, "") for key in keys)])
        return rows
