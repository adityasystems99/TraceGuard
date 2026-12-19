"""Alert policy: turn a per-window risk score into one alert per incident.

A raw threshold flickers: the score can cross it, dip, and cross again within one failure,
which would page the on-call engineer several times. The policy adds:
  * hysteresis: open when risk >= 1.0 x threshold, but only count a window as "clear" when
    risk < off_ratio x threshold;
  * hold-down: close only after `clear_windows` clear windows in a row;
  * dedup: while an incident is open, further crossings are part of the same incident.
Each incident gets one id; the policy emits exactly one "opened" and one "closed" event for it.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class AlertPolicy:
    off_ratio: float = 0.5
    clear_windows: int = 3
    incident_id: str | None = None
    opened_at: int | None = None
    peak_ratio: float = 0.0
    _clear: int = field(default=0, repr=False)

    def restore(self, incident_id: str | None, opened_at: int | None = None,
                peak_ratio: float = 0.0, clear: int = 0) -> None:
        """Continue an incident another replica (or an earlier run) opened, so a restart
        neither opens a duplicate incident nor forgets to close the open one."""
        self.incident_id = incident_id
        self.opened_at = opened_at if incident_id else None
        self.peak_ratio = peak_ratio if incident_id else 0.0
        self._clear = clear if incident_id else 0

    def update(self, window_start: int, risk_ratio: float, context: dict | None = None
               ) -> list[dict]:
        """Feed one window's risk (score / threshold). Returns the events it caused (0 or 1)."""
        context = context or {}
        if self.incident_id is None:
            if risk_ratio >= 1.0:
                self.incident_id = f"inc-{window_start}"
                self.opened_at, self.peak_ratio, self._clear = window_start, risk_ratio, 0
                return [{"type": "incident_opened", "incident_id": self.incident_id,
                         "window_start": window_start, "risk_ratio": risk_ratio, **context}]
            return []
        self.peak_ratio = max(self.peak_ratio, risk_ratio)
        self._clear = self._clear + 1 if risk_ratio < self.off_ratio else 0
        if self._clear >= self.clear_windows:
            event = {"type": "incident_closed", "incident_id": self.incident_id,
                     "window_start": window_start, "opened_at": self.opened_at,
                     "peak_risk_ratio": self.peak_ratio, **context}
            self.incident_id = self.opened_at = None
            self.peak_ratio, self._clear = 0.0, 0
            return [event]
        return []
