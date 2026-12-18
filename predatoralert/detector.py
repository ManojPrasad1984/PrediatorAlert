"""Detection backends.

Every backend returns a list of Detection in *our* species names
(tiger, leopard, sloth_bear, person, ...), using detector.class_map from the
config to translate the model's own class names. Classes not in the map are
dropped, so a COCO model's "car" or "chair" never reaches the alarm logic.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from predatoralert.config import DetectorConfig

log = logging.getLogger(__name__)


@dataclass
class Detection:
    species: str
    confidence: float
    box: tuple[float, float, float, float]  # x1, y1, x2, y2 in pixels

    def bottom_centre(self, width: int, height: int) -> tuple[float, float]:
        """Where the animal stands, in 0..1 image coordinates (used for zones)."""
        x1, _, x2, y2 = self.box
        return ((x1 + x2) / 2 / width, y2 / height)


class Detector(Protocol):
    def detect(self, image: np.ndarray) -> list[Detection]: ...


def normalise_name(name: str) -> str:
    return name.strip().lower().replace(" ", "_").replace("-", "_")


class UltralyticsDetector:
    """Any Ultralytics model: a custom-trained YOLO .pt/.onnx, COCO YOLO, or YOLO-World/YOLOE prompts."""

    def __init__(self, cfg: DetectorConfig):
        from ultralytics import YOLO  # imported here so tests run without it

        self.cfg = cfg
        self.model = YOLO(cfg.weights)
        if cfg.prompts:
            if not hasattr(self.model, "set_classes"):
                raise ValueError(f"{cfg.weights} does not accept text prompts; remove detector.prompts.")
            self.model.set_classes(cfg.prompts)
        self.class_map = {normalise_name(k): normalise_name(v) for k, v in cfg.class_map.items()}
        model_names = [normalise_name(n) for n in self.model.names.values()]
        missing = [k for k in self.class_map if k not in model_names]
        if missing:
            log.warning("class_map entries not in the model and will never fire: %s", missing)
        if not any(k in model_names for k in self.class_map):
            raise ValueError(
                f"None of detector.class_map's names are classes of {cfg.weights}. "
                f"Model classes include: {model_names[:20]}"
            )

    def detect(self, image: np.ndarray) -> list[Detection]:
        result = self.model.predict(
            image, imgsz=self.cfg.imgsz, conf=self.cfg.min_confidence, device=self.cfg.device, verbose=False
        )[0]
        out: list[Detection] = []
        if result.boxes is None:
            return out
        for cls, conf, xyxy in zip(result.boxes.cls.tolist(), result.boxes.conf.tolist(), result.boxes.xyxy.tolist()):
            species = self.class_map.get(normalise_name(result.names[int(cls)]))
            if species:
                out.append(Detection(species, float(conf), tuple(float(v) for v in xyxy)))
        return out


class MockDetector:
    """For tests and dry runs: returns a scripted list of detections per call."""

    def __init__(self, script: list[list[Detection]] | None = None):
        self.script = list(script or [])
        self.calls = 0

    def detect(self, image: np.ndarray) -> list[Detection]:
        self.calls += 1
        return self.script.pop(0) if self.script else []


def build_detector(cfg: DetectorConfig) -> Detector:
    if cfg.backend == "ultralytics":
        return UltralyticsDetector(cfg)
    if cfg.backend == "mock":
        return MockDetector()
    raise ValueError(f"Unknown detector backend: {cfg.backend}")
