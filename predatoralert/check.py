"""Run the model on photos and videos and write a report page.

    python -m predatoralert --check path\\to\\photos path\\to\\video.mp4

For each photo: what was found, with boxes drawn. For each video: whether and
when the full alarm rules (thresholds, 3-of-5 frames) would have sounded the
siren, plus the best frame for each species. Nothing is alarmed or sent.

The report shows *all* mapped detections above detector.min_confidence, and
marks which ones pass the alarm threshold, so you can see near misses too.
"""

from __future__ import annotations

import html
import logging
import time
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from predatoralert.config import AppConfig
from predatoralert.confirm import Confirmer
from predatoralert.detector import Detection, Detector
from predatoralert.stream import IMAGE_EXTS

log = logging.getLogger(__name__)

VIDEO_EXTS = {".mp4", ".avi", ".mov", ".mkv", ".m4v", ".webm", ".wmv"}
COLOURS = {"tiger": (0, 140, 255), "leopard": (0, 215, 255), "sloth_bear": (255, 124, 176), "person": (255, 168, 78)}


@dataclass
class Result:
    name: str
    kind: str  # "image" or "video"
    thumb: str = ""  # relative path of the annotated image in the report folder
    detections: list[Detection] = field(default_factory=list)
    alerts: list[tuple[float, str, float]] = field(default_factory=list)  # (second, species, conf) for videos
    frames: int = 0
    seconds: float = 0.0
    ms_per_frame: float = 0.0
    error: str = ""


def collect(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            files += sorted(f for f in p.rglob("*") if f.suffix.lower() in IMAGE_EXTS | VIDEO_EXTS)
        elif p.is_file():
            files.append(p)
        else:
            log.warning("Not found: %s", raw)
    return files


def draw(image: np.ndarray, detections: list[Detection], thresholds: dict[str, float]) -> np.ndarray:
    out = image.copy()
    scale = max(1.0, out.shape[1] / 1000)
    for d in detections:
        x1, y1, x2, y2 = (int(v) for v in d.box)
        colour = COLOURS.get(d.species, (200, 200, 200))
        passes = d.confidence >= thresholds.get(d.species, 0.5)
        cv2.rectangle(out, (x1, y1), (x2, y2), colour, int(3 * scale) if passes else 1)
        label = f"{d.species} {d.confidence:.0%}" + ("" if passes else " (below threshold)")
        cv2.putText(out, label, (x1, max(20, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.7 * scale, colour, int(2 * scale))
    return out


def save_thumb(image: np.ndarray, path: Path, width: int = 900) -> None:
    h, w = image.shape[:2]
    if w > width:
        image = cv2.resize(image, (width, int(h * width / w)))
    cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 85])


def check_image(path: Path, detector: Detector, cfg: AppConfig, out: Path, n: int) -> Result:
    r = Result(path.name, "image")
    image = cv2.imread(str(path))
    if image is None:
        r.error = "cannot read image"
        return r
    t0 = time.perf_counter()
    r.detections = detector.detect(image)
    r.ms_per_frame = 1000 * (time.perf_counter() - t0)
    r.frames = 1
    r.thumb = f"{n:04d}.jpg"
    save_thumb(draw(image, r.detections, cfg.confirm.thresholds), out / r.thumb)
    return r


def check_video(path: Path, detector: Detector, cfg: AppConfig, out: Path, n: int) -> Result:
    r = Result(path.name, "video")
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        r.error = "cannot open video"
        return r
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, round(fps / cfg.process_fps))
    confirmer = Confirmer(cfg.confirm)
    best: dict[str, tuple[Detection, np.ndarray]] = {}
    frame_no = 0
    detect_time = 0.0
    while True:
        ok = cap.grab()
        if not ok:
            break
        if frame_no % step == 0:
            ok, image = cap.retrieve()
            if not ok:
                break
            t0 = time.perf_counter()
            dets = detector.detect(image)
            detect_time += time.perf_counter() - t0
            r.frames += 1
            second = frame_no / fps
            h, w = image.shape[:2]
            for d in dets:
                if d.species not in best or d.confidence > best[d.species][0].confidence:
                    best[d.species] = (d, image)
            for a in confirmer.update("check", dets, w, h, None, second):
                r.alerts.append((second, a.species, a.confidence))
        frame_no += 1
    cap.release()
    r.seconds = frame_no / fps
    r.ms_per_frame = 1000 * detect_time / r.frames if r.frames else 0
    r.detections = [d for d, _ in best.values()]
    if best:
        d, image = max(best.values(), key=lambda x: x[0].confidence)
        annotated = draw(image, [d], cfg.confirm.thresholds)
    else:
        cap = cv2.VideoCapture(str(path))
        cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, frame_no // 2))
        ok, annotated = cap.read()
        cap.release()
        if not ok:
            annotated = np.zeros((360, 640, 3), np.uint8)
    r.thumb = f"{n:04d}.jpg"
    save_thumb(annotated, out / r.thumb)
    return r


def _fmt_dets(r: Result, thresholds: dict[str, float]) -> str:
    if not r.detections:
        return '<span class="none">nothing found</span>'
    parts = []
    for d in sorted(r.detections, key=lambda d: -d.confidence):
        ok = d.confidence >= thresholds.get(d.species, 0.5)
        parts.append(
            f'<span class="det {"pass" if ok else "weak"}">{html.escape(d.species)} {d.confidence:.0%}</span>'
        )
    return " ".join(parts)


def write_report(results: list[Result], cfg: AppConfig, out: Path, weights: str) -> Path:
    th = cfg.confirm.thresholds
    alerting = set(cfg.confirm.alert_species)
    rows = []
    for r in results:
        if r.error:
            verdict = f'<span class="err">{html.escape(r.error)}</span>'
        elif r.kind == "video":
            if r.alerts:
                verdict = "<b>ALARM</b> at " + ", ".join(
                    f"{int(s // 60)}:{int(s % 60):02d} {html.escape(sp)} {c:.0%}" for s, sp, c in r.alerts
                )
            else:
                verdict = "no alarm"
        else:
            hit = [d for d in r.detections if d.species in alerting and d.confidence >= th.get(d.species, 0.5)]
            verdict = "<b>would alert</b> (if seen in 3 of 5 frames)" if hit else "no alert"
        info = (
            f"{r.seconds:.0f} s video, {r.frames} frames checked, {r.ms_per_frame:.0f} ms/frame"
            if r.kind == "video"
            else f"{r.ms_per_frame:.0f} ms"
        )
        img = f'<a href="{r.thumb}" target="_blank"><img src="{r.thumb}" loading="lazy"></a>' if r.thumb else ""
        rows.append(
            f'<div class="card">{img}<div class="body"><div class="name">{html.escape(r.name)}</div>'
            f'<div>{_fmt_dets(r, th)}</div><div class="verdict">{verdict}</div>'
            f'<div class="info">{html.escape(info)}</div></div></div>'
        )
    found = sum(1 for r in results if r.detections)
    alarms = sum(1 for r in results if r.alerts)
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>PredatorAlert check</title>
<style>
body{{margin:0;background:#0f1412;color:#e8efe9;font:15px/1.45 system-ui,"Segoe UI",sans-serif;padding:20px}}
h1{{font-size:20px;margin:0 0 4px}} .sub{{color:#93a39a;margin-bottom:18px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px}}
.card{{background:#171e1b;border:1px solid #2b3631;border-radius:12px;overflow:hidden}}
.card img{{width:100%;display:block;background:#000}} .body{{padding:10px 12px;display:grid;gap:4px}}
.name{{font-weight:600;word-break:break-all}} .info{{color:#93a39a;font-size:13px}}
.det{{display:inline-block;padding:1px 7px;border-radius:6px;font-size:13px;margin:1px 2px 1px 0}}
.pass{{background:#4cc38a;color:#062014;font-weight:600}} .weak{{border:1px solid #93a39a;color:#93a39a}}
.none{{color:#93a39a}} .err{{color:#ff7b7b}} .verdict b{{color:#ff8c1a}}
</style></head><body>
<h1>PredatorAlert check: {len(results)} file(s)</h1>
<div class="sub">Model {html.escape(weights)} &middot; {datetime.now():%d %b %Y %H:%M} &middot;
{found} with detections &middot; {alarms} video(s) would sound the alarm &middot;
green = passes the alarm threshold, grey = seen but below threshold</div>
<div class="grid">{"".join(rows)}</div></body></html>"""
    report = out / "index.html"
    report.write_text(page, encoding="utf-8")
    return report


def run_check(cfg: AppConfig, detector: Detector, paths: list[str], open_browser: bool = True) -> Path | None:
    files = collect(paths)
    if not files:
        print("No images or videos found.")
        return None
    out = Path(cfg.storage.data_dir) / "checks" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for n, f in enumerate(files, 1):
        kind = "video" if f.suffix.lower() in VIDEO_EXTS else "image"
        print(f"[{n}/{len(files)}] {f.name} ...", flush=True)
        try:
            fn = check_video if kind == "video" else check_image
            r = fn(f, detector, cfg, out, n)
        except Exception as exc:  # one bad file must not stop the report
            log.exception("Failed on %s", f)
            r = Result(f.name, kind, error=str(exc))
        found = ", ".join(f"{d.species} {d.confidence:.0%}" for d in r.detections) or "nothing"
        print(f"        {found}" + (f" | ALARM x{len(r.alerts)}" if r.alerts else ""))
        results.append(r)
    report = write_report(results, cfg, out, cfg.detector.weights)
    print(f"\n  Report: {report.resolve()}\n")
    if open_browser:
        webbrowser.open(report.resolve().as_uri())
    return report
