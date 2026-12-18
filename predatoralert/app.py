"""Main loop: read cameras -> detect -> confirm -> siren + phone alert + log."""

from __future__ import annotations

import argparse
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from predatoralert import __version__
from predatoralert.alarm import Alarm
from predatoralert.cloud import CloudSync
from predatoralert.config import AppConfig, CameraConfig, load_config
from predatoralert.dashboard import Dashboard
from predatoralert.confirm import ConfirmedAlert, Confirmer
from predatoralert.detector import Detector, build_detector
from predatoralert.notify import Notifier, TelegramSender
from predatoralert.storage import Storage
from predatoralert.stream import CameraReader

log = logging.getLogger("predatoralert")

SPECIES_LABEL = {"tiger": "TIGER", "leopard": "LEOPARD", "sloth_bear": "SLOTH BEAR", "elephant": "ELEPHANT", "person": "PERSON"}


def alert_text(site: str, alert: ConfirmedAlert) -> str:
    name = SPECIES_LABEL.get(alert.species, alert.species.upper())
    when = datetime.fromtimestamp(alert.timestamp).strftime("%d %b %Y, %I:%M:%S %p")
    return (
        f"\u26a0\ufe0f {name} detected\n"
        f"Site: {site}\nCamera: {alert.camera}\nTime: {when}\nConfidence: {alert.confidence:.0%}\n"
        f"Keep guests indoors and check the camera."
    )


class HealthMonitor:
    """Camera offline / back online messages and a daily 'all OK' heartbeat."""

    def __init__(self, cfg: AppConfig, notifier: Notifier):
        self.cfg = cfg
        self.notifier = notifier
        self.offline: set[str] = set()
        self.started = time.time()
        self.last_heartbeat_day: str | None = None

    def check(self, readers: dict[str, CameraReader], now: float) -> None:
        limit = self.cfg.health.camera_offline_seconds
        for name, r in readers.items():
            if r.finished:
                continue
            last = r.last_frame_time or self.started
            if now - last > limit and name not in self.offline:
                self.offline.add(name)
                self.notifier.queue("health", f"\U0001f4f7 Camera OFFLINE: {name} ({self.cfg.site_name}). No video for {int((now - last) // 60)} min.")
            elif now - last <= limit and name in self.offline:
                self.offline.discard(name)
                self.notifier.queue("health", f"\u2705 Camera back online: {name} ({self.cfg.site_name}).")
        hour = self.cfg.health.heartbeat_hour
        today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        if hour >= 0 and datetime.fromtimestamp(now).hour == hour and self.last_heartbeat_day != today:
            self.last_heartbeat_day = today
            ok = len(readers) - len(self.offline)
            self.notifier.queue("health", f"\u2705 PredatorAlert running at {self.cfg.site_name}: {ok}/{len(readers)} cameras online.")


class Engine:
    def __init__(
        self,
        cfg: AppConfig,
        detector: Detector,
        readers: dict[str, CameraReader] | None = None,
        loop_video: bool = False,
        image_seconds: float = 4.0,
    ):
        self.cfg = cfg
        self.detector = detector
        self.storage = Storage(cfg.storage.data_dir)
        self.alarm = Alarm(cfg.alarm, Path(cfg.storage.data_dir))
        sender = TelegramSender(cfg.telegram) if cfg.telegram.enabled and cfg.telegram.bot_token else None
        if cfg.telegram.enabled and sender is None:
            log.warning("Telegram enabled but no bot token set; phone alerts are queued but not sent.")
        self.notifier = Notifier(self.storage, sender)
        self.confirmer = Confirmer(cfg.confirm)
        self.health = HealthMonitor(cfg, self.notifier)
        self.cloud: CloudSync | None = CloudSync(cfg.cloud, self.storage) if cfg.cloud.enabled else None
        clip_span = cfg.storage.clip_seconds_before + cfg.storage.clip_seconds_after + 5
        self.cameras: dict[str, CameraConfig] = {c.name: c for c in cfg.cameras if c.enabled}
        self.readers = readers or {
            c.name: CameraReader(
                c.name, c.source, clip_seconds=clip_span, loop_files=loop_video, image_seconds=image_seconds
            )
            for c in self.cameras.values()
        }
        self._last_index: dict[str, int] = {}
        self._last_processed: dict[str, float] = {}
        self._stop = threading.Event()
        self._clip_threads: list[threading.Thread] = []
        self.alerts: list[ConfirmedAlert] = []
        self.frames_processed = 0
        self.detect_seconds = 0.0
        self.started_at: float | None = None
        self.dashboard: Dashboard | None = Dashboard(cfg, self.storage, self) if cfg.dashboard.enabled else None

    def stop(self) -> None:
        self._stop.set()

    def handle_alert(self, alert: ConfirmedAlert, image) -> None:
        cam = self.cameras[alert.camera]
        event_id, snapshot = self.storage.save_event(alert, image, cam.zone)
        self.alerts.append(alert)
        self.alarm.trigger(f"{alert.species} on {alert.camera} ({alert.confidence:.0%})")
        self.notifier.queue("alert", alert_text(self.cfg.site_name, alert), snapshot)
        if self.cloud:
            self.cloud.queue_event(event_id, alert, snapshot)
        log.warning("Event %d saved: %s", event_id, snapshot)

        before = self.cfg.storage.clip_seconds_before
        after = self.cfg.storage.clip_seconds_after
        reader = self.readers[alert.camera]

        def save_clip() -> None:
            self._stop.wait(after)
            frames = reader.clip_buffer.snapshot(since=alert.timestamp - before)
            self.storage.attach_clip(event_id, frames, alert.timestamp, snapshot.stem)

        t = threading.Thread(target=save_clip, name=f"clip-{event_id}", daemon=True)
        t.start()
        self._clip_threads.append(t)

    def step(self, now: float | None = None) -> None:
        """Process at most one new frame per camera, respecting process_fps."""
        now = now or time.time()
        interval = 1.0 / self.cfg.process_fps
        for name, reader in self.readers.items():
            if now - self._last_processed.get(name, 0.0) < interval:
                continue
            frame = reader.latest()
            if frame is None or frame.index == self._last_index.get(name):
                continue
            self._last_index[name] = frame.index
            self._last_processed[name] = now
            h, w = frame.image.shape[:2]
            t0 = time.perf_counter()
            detections = self.detector.detect(frame.image)
            self.detect_seconds += time.perf_counter() - t0
            self.frames_processed += 1
            for alert in self.confirmer.update(name, detections, w, h, self.cameras[name].zone, frame.timestamp):
                self.handle_alert(alert, frame.image)

    def run(self, max_seconds: float | None = None) -> None:
        for r in self.readers.values():
            if not r.is_alive():
                r.start()
        self.notifier.start()
        if self.cloud:
            self.cloud.start()
        self.started_at = time.time()
        if self.dashboard:
            try:
                url = self.dashboard.start()
                print(f"\n  Dashboard: {url}  (open in a browser)\n", flush=True)
            except OSError as exc:  # e.g. port already in use: detection must still run
                log.error("Dashboard could not start on port %s: %s", self.cfg.dashboard.port, exc)
                self.dashboard = None
        self.notifier.queue("health", f"\u25b6\ufe0f PredatorAlert {__version__} started at {self.cfg.site_name} with {len(self.readers)} camera(s).")
        started = time.time()
        last_health = 0.0
        last_purge = 0.0
        try:
            while not self._stop.is_set():
                now = time.time()
                self.step(now)
                if now - last_health > 30:
                    self.health.check(self.readers, now)
                    if self.cloud:
                        self.cloud.maybe_heartbeat(
                            self.cfg.site_name, {n: n not in self.health.offline for n in self.readers}, now
                        )
                    last_health = now
                if now - last_purge > 6 * 3600:
                    self.storage.purge_older_than(self.cfg.storage.retention_days)
                    last_purge = now
                if all(r.finished for r in self.readers.values()):
                    log.info("All video files finished.")
                    break
                if max_seconds is not None and now - started > max_seconds:
                    break
                time.sleep(0.01)
        except KeyboardInterrupt:
            log.info("Stopping (Ctrl+C)")
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        self._stop.set()  # also lets clip threads save immediately
        if self.dashboard:
            self.dashboard.stop()
        for r in self.readers.values():
            r.stop()
        for t in self._clip_threads:
            t.join(timeout=30)
        self.notifier.drain_once()
        self.notifier.stop()
        if self.cloud:
            self.cloud.stop()
            try:
                self.cloud.drain_once()
            except Exception:
                log.debug("Final cloud upload skipped", exc_info=True)
        self.alarm.silence()
        if self.frames_processed:
            log.info(
                "Processed %d frames, %.0f ms per detection on average, %d alert(s).",
                self.frames_processed,
                1000 * self.detect_seconds / self.frames_processed,
                len(self.alerts),
            )
        self.storage.close()


def cmd_events(cfg: AppConfig, limit: int) -> int:
    storage = Storage(cfg.storage.data_dir)
    for e in storage.recent_events(limit):
        when = datetime.fromtimestamp(e["ts"]).strftime("%Y-%m-%d %H:%M:%S")
        print(f"#{e['id']:<5} {when}  {e['camera']:<15} {e['species']:<11} {e['confidence']:.0%}  {e['snapshot']}")
    storage.close()
    return 0


def cmd_test_alert(cfg: AppConfig) -> int:
    """Sound the siren for 5 s and send a test message, to check the installation."""
    storage = Storage(cfg.storage.data_dir)
    alarm = Alarm(cfg.alarm, Path(cfg.storage.data_dir))
    alarm.cfg.duration_seconds = 5
    alarm.trigger("test")
    if cfg.telegram.enabled and cfg.telegram.bot_token:
        ok = TelegramSender(cfg.telegram).send(f"\U0001f9ea PredatorAlert test message from {cfg.site_name}.", None)
        print("Telegram:", "sent" if ok else "FAILED (check bot token and chat ids)")
    else:
        print("Telegram: not configured")
    time.sleep(6)
    storage.close()
    return 0


def cmd_dashboard_only(cfg: AppConfig) -> int:
    storage = Storage(cfg.storage.data_dir)
    dash = Dashboard(cfg, storage)
    url = dash.start()
    print(f"\n  Dashboard (review mode, no cameras): {url}\n  Press Ctrl+C to stop.\n", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        dash.stop()
        storage.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="predatoralert", description="Tiger, leopard and sloth bear alarm for CCTV.")
    p.add_argument("--config", default="config.yaml", help="path to config.yaml")
    p.add_argument("--events", type=int, metavar="N", help="list the last N events and exit")
    p.add_argument("--test-alert", action="store_true", help="sound the siren and send a test message")
    p.add_argument("--max-seconds", type=float, help="stop after this many seconds (testing)")
    p.add_argument("--loop-video", action="store_true", help="replay video files / image folders forever (demos)")
    p.add_argument("--image-seconds", type=float, default=4.0, help="how long each image is shown (image folders)")
    p.add_argument("--check", nargs="+", metavar="PATH", help="run the model on photos/videos/folders and write a report")
    p.add_argument("--no-open", action="store_true", help="with --check: do not open the report in a browser")
    p.add_argument(
        "--dashboard-only", action="store_true", help="open the dashboard to review past alerts, without cameras"
    )
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    cfg = load_config(args.config)
    Path(cfg.storage.data_dir).mkdir(parents=True, exist_ok=True)
    if args.events:
        return cmd_events(cfg, args.events)
    if args.test_alert:
        return cmd_test_alert(cfg)
    if args.dashboard_only:
        return cmd_dashboard_only(cfg)

    log.info("Loading detector %s (%s)", cfg.detector.weights, cfg.detector.backend)
    detector = build_detector(cfg.detector)
    if args.check:
        from predatoralert.check import run_check

        return 0 if run_check(cfg, detector, args.check, open_browser=not args.no_open) else 1
    engine = Engine(cfg, detector, loop_video=args.loop_video, image_seconds=args.image_seconds)
    engine.run(max_seconds=args.max_seconds)
    return 0
