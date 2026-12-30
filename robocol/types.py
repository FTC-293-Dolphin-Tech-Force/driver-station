from enum import IntEnum


class RobotState(IntEnum):
    UNKNOWN = -1
    NOT_STARTED = 0
    INIT = 1
    RUNNING = 2
    STOPPED = 3
    EMERGENCY_STOP = 4

    @classmethod
    def _missing_(cls, value: object) -> "RobotState":
        return cls.UNKNOWN
