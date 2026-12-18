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


def letterbox(image: np.ndarray, size: int) -> tuple[np.ndarray, float, tuple[int, int]]:
    """Resize keeping aspect ratio and pad to size x size (grey 114), as YOLO expects."""
    import cv2

    h, w = image.shape[:2]
    scale = min(size / h, size / w)
    nh, nw = round(h * scale), round(w * scale)
    resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
    top, left = (size - nh) // 2, (size - nw) // 2
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    canvas[top : top + nh, left : left + nw] = resized
    return canvas, scale, (left, top)


def nms(boxes: np.ndarray, scores: np.ndarray, iou: float) -> list[int]:
    """Plain non-maximum suppression; boxes are x1, y1, x2, y2."""
    order = scores.argsort()[::-1]
    keep: list[int] = []
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    while order.size:
        i = int(order[0])
        keep.append(i)
        rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        union = areas[i] + areas[rest] - inter
        order = rest[inter / np.maximum(union, 1e-9) <= iou]
    return keep


class OnnxDetector:
    """A YOLO model exported to ONNX, run with onnxruntime.

    Needs about a quarter of the memory of the PyTorch backend and no
    Ultralytics install, so it fits small cloud containers and cheap edge
    boxes. Export on a PC that has Ultralytics:
        python -m predatoralert.export_onnx models/predatoralert-v0.pt
    """

    def __init__(self, cfg: DetectorConfig, iou: float = 0.45):
        import onnxruntime as ort

        self.cfg = cfg
        self.iou = iou
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = cfg.threads or 0
        self.session = ort.InferenceSession(cfg.weights, sess_options=opts, providers=["CPUExecutionProvider"])
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        shape = inp.shape  # [1, 3, H, W]; H may be symbolic when exported dynamic
        self.size = shape[2] if isinstance(shape[2], int) else cfg.imgsz
        meta = self.session.get_modelmeta().custom_metadata_map
        names = {}
        if "names" in meta:
            import ast

            names = ast.literal_eval(meta["names"])
        if not names:
            raise ValueError(f"{cfg.weights} has no class names in its metadata; export it with Ultralytics.")
        self.names = {int(k): normalise_name(v) for k, v in names.items()}
        self.class_map = {normalise_name(k): normalise_name(v) for k, v in cfg.class_map.items()}
        model_names = list(self.names.values())
        missing = [k for k in self.class_map if k not in model_names]
        if missing:
            log.warning("class_map entries not in the model and will never fire: %s", missing)
        # Classes we report; a box whose best class is anything else is dropped.
        self.wanted = np.array([i for i, n in self.names.items() if n in self.class_map], dtype=int)
        if not self.wanted.size:
            raise ValueError(
                f"None of detector.class_map's names are classes of {cfg.weights}. "
                f"Model classes include: {model_names[:20]}"
            )

    def detect(self, image: np.ndarray) -> list[Detection]:
        padded, scale, (left, top) = letterbox(image, self.size)
        blob = padded[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0  # BGR->RGB, NCHW
        pred = self.session.run(None, {self.input_name: np.ascontiguousarray(blob)})[0][0]  # (4+nc, N)
        scores = pred[4:]  # (num_classes, N)
        cls_idx = scores.argmax(axis=0)  # best class over ALL classes, as Ultralytics does
        conf = scores.max(axis=0)
        keep = (conf >= self.cfg.min_confidence) & np.isin(cls_idx, self.wanted)
        if not keep.any():
            return []
        cx, cy, w, h = pred[:4, keep]
        boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1)
        conf, cls_idx = conf[keep], cls_idx[keep]
        ih, iw = image.shape[:2]
        out: list[Detection] = []
        for c in np.unique(cls_idx):  # NMS per class, like Ultralytics
            sel = np.where(cls_idx == c)[0]
            for j in nms(boxes[sel], conf[sel], self.iou):
                x1, y1, x2, y2 = boxes[sel[j]]
                x1, x2 = [float(np.clip((v - left) / scale, 0, iw)) for v in (x1, x2)]
                y1, y2 = [float(np.clip((v - top) / scale, 0, ih)) for v in (y1, y2)]
                species = self.class_map[self.names[int(c)]]
                out.append(Detection(species, float(conf[sel[j]]), (x1, y1, x2, y2)))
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
    if cfg.backend == "onnx":
        return OnnxDetector(cfg)
    if cfg.backend == "mock":
        return MockDetector()
    raise ValueError(f"Unknown detector backend: {cfg.backend} (use ultralytics, onnx or mock)")
