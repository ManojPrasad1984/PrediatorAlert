"""Turn noisy per-frame detections into confirmed alerts.

Rules, per camera and species:
1. Ignore a detection below that species' confidence threshold.
2. Ignore it if the camera has a zone and the animal's feet are outside it.
3. Confirm only when the species is seen in at least `frames_needed` of the
   last `frames_window` processed frames (a single wrong frame never alarms).
4. After an alert, stay quiet for `cooldown_seconds` for that camera and
   species, so one leopard walking past raises one alert, not twenty.
"""

from __future__ import annotations

import collections
from dataclasses import dataclass

from predatoralert.config import ConfirmConfig
from predatoralert.detector import Detection


def point_in_polygon(x: float, y: float, polygon: list[tuple[float, float]]) -> bool:
    """Ray casting. Points exactly on an edge may go either way, which is fine here."""
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y):
            x_cross = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < x_cross:
                inside = not inside
        j = i
    return inside


@dataclass
class ConfirmedAlert:
    camera: str
    species: str
    confidence: float  # best confidence among the confirming frames
    detection: Detection  # the detection from the current frame
    timestamp: float


class Confirmer:
    def __init__(self, cfg: ConfirmConfig):
        self.cfg = cfg
        self.alert_species = set(cfg.alert_species)
        # (camera, species) -> recent frames: best confidence or None if absent
        self._history: dict[tuple[str, str], collections.deque[float | None]] = {}
        self._last_alert: dict[tuple[str, str], float] = {}

    def filter(
        self, detections: list[Detection], width: int, height: int, zone: list[tuple[float, float]] | None
    ) -> list[Detection]:
        kept = []
        for d in detections:
            threshold = self.cfg.thresholds.get(d.species, 0.5)
            if d.confidence < threshold:
                continue
            if zone is not None:
                x, y = d.bottom_centre(width, height)
                if not point_in_polygon(x, y, zone):
                    continue
            kept.append(d)
        return kept

    def update(
        self,
        camera: str,
        detections: list[Detection],
        width: int,
        height: int,
        zone: list[tuple[float, float]] | None,
        now: float,
    ) -> list[ConfirmedAlert]:
        """Feed one processed frame. Returns alerts that should fire now."""
        kept = self.filter(detections, width, height, zone)
        best: dict[str, Detection] = {}
        for d in kept:
            if d.species not in best or d.confidence > best[d.species].confidence:
                best[d.species] = d

        alerts = []
        for species in self.alert_species:
            key = (camera, species)
            hist = self._history.setdefault(key, collections.deque(maxlen=self.cfg.frames_window))
            hist.append(best[species].confidence if species in best else None)
            seen = [c for c in hist if c is not None]
            if species not in best or len(seen) < self.cfg.frames_needed:
                continue
            last = self._last_alert.get(key)
            if last is not None and now - last < self.cfg.cooldown_seconds:
                continue
            self._last_alert[key] = now
            alerts.append(
                ConfirmedAlert(
                    camera=camera, species=species, confidence=max(seen), detection=best[species], timestamp=now
                )
            )
        return alerts
