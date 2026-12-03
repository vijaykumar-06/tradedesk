"""Kill switch: blocks all new plans and approvals while on.

It is on if it was switched on through the API or if the STOP_TRADING file
exists in the data folder (so it works even if the API is not reachable).
"""

from __future__ import annotations

from pathlib import Path

from tradedesk.core.events import EventBus


class KillSwitch:
    def __init__(self, file_path: Path, bus: EventBus) -> None:
        self._file = file_path
        self._bus = bus
        self._on = False
        self._reason = ""

    @property
    def is_on(self) -> bool:
        return self._on or self._file.exists()

    @property
    def reason(self) -> str:
        if self._file.exists():
            return f"file {self._file.name} present"
        return self._reason

    def turn_on(self, reason: str) -> None:
        self._on = True
        self._reason = reason or "manual"
        self._bus.publish("KillSwitchOn", reason=self._reason)

    def turn_off(self) -> None:
        """Only clears the API switch. Delete the STOP_TRADING file by hand."""
        self._on = False
        self._reason = ""
        self._bus.publish("KillSwitchOff", file_present=self._file.exists())
