"""The on-site alarm: a siren on the laptop or mini PC speaker, and optionally
a USB relay that switches a real outdoor siren and strobe.

The alarm never depends on the internet.
"""

from __future__ import annotations

import logging
import platform
import shutil
import subprocess
import threading
import time
import wave
from pathlib import Path

import numpy as np

from predatoralert.config import AlarmConfig

log = logging.getLogger(__name__)


def make_siren_wav(path: Path, seconds: float = 4.0, rate: int = 22050) -> Path:
    """Write a rising-and-falling siren tone, so no sound file has to be shipped."""
    t = np.linspace(0, seconds, int(seconds * rate), endpoint=False)
    sweep = 700 + 500 * (0.5 + 0.5 * np.sin(2 * np.pi * 0.5 * t))  # 700..1200 Hz, 2 s cycle
    phase = 2 * np.pi * np.cumsum(sweep) / rate
    samples = (0.8 * 32767 * np.sin(phase)).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())
    return path


class Relay:
    """USB serial relay (for example the common LCUS-1 boards sold in India)."""

    def __init__(self, port: str, on_cmd: str, off_cmd: str):
        import serial  # pyserial, only needed when a relay is configured

        self.serial = serial.Serial(port, 9600, timeout=1)
        self.on_bytes = bytes.fromhex(on_cmd)
        self.off_bytes = bytes.fromhex(off_cmd)

    def set(self, on: bool) -> None:
        self.serial.write(self.on_bytes if on else self.off_bytes)


class Alarm:
    def __init__(self, cfg: AlarmConfig, data_dir: Path):
        self.cfg = cfg
        self.sound = Path(cfg.sound_file) if cfg.sound_file else make_siren_wav(data_dir / "siren.wav")
        self.relay: Relay | None = None
        if cfg.enabled and cfg.relay_serial_port:
            try:
                self.relay = Relay(cfg.relay_serial_port, cfg.relay_on_command, cfg.relay_off_command)
            except Exception:  # keep the speaker alarm working even if the relay is unplugged
                log.exception("Relay on %s not available; using speaker only", cfg.relay_serial_port)
        self._until = 0.0
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.trigger_count = 0

    @property
    def active(self) -> bool:
        return time.time() < self._until

    def trigger(self, reason: str = "") -> None:
        """Start the alarm, or extend it if it is already sounding."""
        if not self.cfg.enabled:
            return
        self.trigger_count += 1
        log.warning("ALARM: %s", reason)
        with self._lock:
            self._until = time.time() + self.cfg.duration_seconds
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._run, name="alarm", daemon=True)
                self._thread.start()

    def silence(self) -> None:
        """Acknowledge: stop now."""
        with self._lock:
            self._until = 0.0
        self._stop.set()

    def _run(self) -> None:
        if self.relay:
            self._safe(self.relay.set, True)
        try:
            while not self._stop.is_set() and time.time() < self._until:
                self._play_once()
        finally:
            if self.relay:
                self._safe(self.relay.set, False)

    def _play_once(self) -> None:
        system = platform.system()
        if system == "Windows":
            import winsound

            winsound.PlaySound(str(self.sound), winsound.SND_FILENAME)
        elif system == "Darwin" and shutil.which("afplay"):
            subprocess.run(["afplay", str(self.sound)], check=False)
        elif shutil.which("aplay"):
            subprocess.run(["aplay", "-q", str(self.sound)], check=False)
        else:
            time.sleep(1)  # no audio player: the relay (if any) still sounds

    @staticmethod
    def _safe(fn, *args) -> None:
        try:
            fn(*args)
        except Exception:
            log.exception("Relay command failed")
