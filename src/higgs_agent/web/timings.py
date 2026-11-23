"""How long the AI answer takes on this computer: the median of the last answers.

The web page shows it while the AI works ("usually about 35 s on this computer"), so the
hint follows real timings instead of a fixed guess. The times are kept in a small JSON
file in data/, so the hint survives a server restart.

Pipeline position: scrape -> catalog -> search -> agent -> [user interface].
"""

from __future__ import annotations

import json
import logging
import statistics
from pathlib import Path

from higgs_agent.config import AI_TIME_START_S, AI_TIMES_FILE, AI_TIMES_KEPT

log = logging.getLogger(__name__)


class PickTimes:
    """The durations of the last AI answers, in seconds, oldest first."""

    def __init__(
        self,
        path: Path | None = AI_TIMES_FILE,
        kept: int = AI_TIMES_KEPT,
        start: float = AI_TIME_START_S,
    ) -> None:
        """Args:
        path: the JSON file with the times (None: memory only, for tests).
        kept: how many recent answers count.
        start: the value shown before any answer was timed.
        Side effect: reads the file; a missing or broken file means "no times yet".
        """
        self.path, self.kept, self.start = path, kept, start
        self.times: list[float] = []
        if path is not None and path.exists():
            try:
                self.times = [float(t) for t in json.loads(path.read_text())][-kept:]
            except (ValueError, TypeError, OSError) as e:
                log.info("AI times file unreadable (%s); starting again", e)

    def median(self) -> float:
        """The median of the kept times, or the start value when there are none."""
        return statistics.median(self.times) if self.times else self.start

    def add(self, seconds: float) -> None:
        """Record one answer's duration; keep only the last `kept`.

        Side effect: rewrites the file (a failure is only logged: the hint is a nicety).
        """
        self.times = [*self.times, round(seconds, 1)][-self.kept :]
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.times))
        except OSError as e:
            log.info("AI times not saved: %s", e)
