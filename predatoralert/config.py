"""Load and validate the YAML configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class CameraConfig:
    name: str
    source: str  # RTSP URL, video file path, or webcam index such as "0"
    zone: list[tuple[float, float]] | None = None  # polygon in 0..1 image coords
    enabled: bool = True


@dataclass
class DetectorConfig:
    backend: str = "ultralytics"  # "ultralytics" (PyTorch), "onnx" (onnxruntime, small memory) or "mock"
    weights: str = "yolo11n.pt"
    device: str = "cpu"
    imgsz: int = 640
    min_confidence: float = 0.25  # model-level floor; per-class thresholds below decide alerts
    # Map model class names to our alert species. Anything not mapped is ignored.
    class_map: dict[str, str] = field(default_factory=dict)
    # Open-vocabulary models (YOLO-World / YOLOE) only: the prompts to set.
    prompts: list[str] = field(default_factory=list)
    threads: int = 0  # onnx only: CPU threads, 0 = all cores


@dataclass
class ConfirmConfig:
    frames_window: int = 5  # look at the last N processed frames
    frames_needed: int = 3  # species must appear in at least this many of them
    cooldown_seconds: int = 120  # one alert per camera and species in this period
    thresholds: dict[str, float] = field(
        default_factory=lambda: {"tiger": 0.45, "leopard": 0.45, "sloth_bear": 0.45, "person": 0.6}
    )
    alert_species: list[str] = field(default_factory=lambda: ["tiger", "leopard", "sloth_bear"])


@dataclass
class AlarmConfig:
    enabled: bool = True
    sound_file: str = ""  # empty = built-in siren tone
    duration_seconds: int = 20
    relay_serial_port: str = ""  # e.g. "COM3" for a USB relay; empty = laptop speaker only
    relay_on_command: str = "A0 01 01 A2"  # hex bytes, common LCUS-1 USB relay
    relay_off_command: str = "A0 01 00 A1"


@dataclass
class TelegramConfig:
    enabled: bool = False
    bot_token: str = ""  # or set env PREDATORALERT_TELEGRAM_TOKEN
    chat_ids: list[str] = field(default_factory=list)


@dataclass
class StorageConfig:
    data_dir: str = "data"
    clip_seconds_before: int = 10
    clip_seconds_after: int = 10
    retention_days: int = 90


@dataclass
class HealthConfig:
    camera_offline_seconds: int = 600
    heartbeat_hour: int = 9  # local hour for the daily "all OK" message; -1 disables


@dataclass
class DashboardConfig:
    enabled: bool = True
    host: str = "127.0.0.1"  # "0.0.0.0" lets phones on the resort Wi-Fi open it
    port: int = 8765
    username: str = "admin"
    password: str = ""  # required when host is not 127.0.0.1; or env PREDATORALERT_DASHBOARD_PASSWORD


@dataclass
class CloudConfig:
    """Optional upload of events and heartbeats to a central hub (python -m predatoralert.hub).

    Detection, the siren and Telegram never depend on this: uploads wait in a
    local queue and go out when the internet is back.
    """

    enabled: bool = False
    url: str = ""  # hub address, e.g. https://predatoralert-hub.<id>.centralindia.azurecontainerapps.io
    site_id: str = ""  # short id for this resort, e.g. "moharli-1"; must match a key on the hub
    api_key: str = ""  # or env PREDATORALERT_CLOUD_KEY
    send_snapshots: bool = True  # small JPEG with each event; clips always stay on site
    snapshot_max_width: int = 640
    heartbeat_minutes: int = 60  # status ping; less often = fewer cloud wake-ups (free-tier hours)


@dataclass
class AppConfig:
    site_name: str
    cameras: list[CameraConfig]
    process_fps: float = 3.0
    detector: DetectorConfig = field(default_factory=DetectorConfig)
    confirm: ConfirmConfig = field(default_factory=ConfirmConfig)
    alarm: AlarmConfig = field(default_factory=AlarmConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    health: HealthConfig = field(default_factory=HealthConfig)
    dashboard: DashboardConfig = field(default_factory=DashboardConfig)
    cloud: CloudConfig = field(default_factory=CloudConfig)


class ConfigError(ValueError):
    pass


def _build(cls, data: dict[str, Any] | None):
    data = dict(data or {})
    known = set(cls.__dataclass_fields__)
    unknown = set(data) - known
    if unknown:
        raise ConfigError(f"Unknown keys for {cls.__name__}: {sorted(unknown)}")
    return cls(**data)


def _expand_env(value: str) -> str:
    """Allow ${VAR} in strings so passwords can stay out of the file."""
    if not isinstance(value, str):
        return value
    expanded = os.path.expandvars(value)
    if expanded == value and value.startswith("${") and value.endswith("}"):
        return ""  # the variable is not set
    return expanded


def _env_bool(value) -> bool:
    """true/false, or a string like "${PREDATORALERT_CLOUD_ENABLED}" read from the environment."""
    if isinstance(value, bool):
        return value
    return _expand_env(str(value)).strip().lower() in ("1", "true", "yes", "on")


def parse_config(raw: dict[str, Any]) -> AppConfig:
    if not raw.get("cameras"):
        raise ConfigError("At least one camera is required under 'cameras'.")
    cameras = []
    for i, cam in enumerate(raw["cameras"]):
        if "name" not in cam or "source" not in cam:
            raise ConfigError(f"Camera #{i + 1} needs 'name' and 'source'.")
        zone = cam.get("zone")
        if zone is not None:
            if len(zone) < 3:
                raise ConfigError(f"Camera '{cam['name']}': zone needs at least 3 points.")
            zone = [(float(x), float(y)) for x, y in zone]
            for x, y in zone:
                if not (0 <= x <= 1 and 0 <= y <= 1):
                    raise ConfigError(f"Camera '{cam['name']}': zone points must be between 0 and 1.")
        cameras.append(
            CameraConfig(
                name=str(cam["name"]),
                source=_expand_env(str(cam["source"])),
                zone=zone,
                enabled=bool(cam.get("enabled", True)),
            )
        )
    names = [c.name for c in cameras]
    if len(names) != len(set(names)):
        raise ConfigError("Camera names must be unique.")

    telegram = _build(TelegramConfig, raw.get("telegram"))
    telegram.bot_token = _expand_env(telegram.bot_token) or os.environ.get("PREDATORALERT_TELEGRAM_TOKEN", "")
    telegram.enabled = _env_bool(telegram.enabled)
    if isinstance(telegram.chat_ids, str):  # "${PREDATORALERT_TELEGRAM_CHAT_IDS}" or "123,456"
        telegram.chat_ids = [c.strip() for c in _expand_env(telegram.chat_ids).split(",") if c.strip()]
    telegram.chat_ids = [str(c) for c in telegram.chat_ids]

    confirm = _build(ConfirmConfig, raw.get("confirm"))
    if not 1 <= confirm.frames_needed <= confirm.frames_window:
        raise ConfigError("confirm.frames_needed must be between 1 and confirm.frames_window.")

    dashboard = _build(DashboardConfig, raw.get("dashboard"))
    dashboard.password = _expand_env(dashboard.password) or os.environ.get("PREDATORALERT_DASHBOARD_PASSWORD", "")
    if dashboard.enabled and dashboard.host not in ("127.0.0.1", "localhost") and not dashboard.password:
        raise ConfigError(
            "dashboard.password is required when the dashboard is open to the network (host is not 127.0.0.1)."
        )

    cloud = _build(CloudConfig, raw.get("cloud"))
    cloud.enabled = _env_bool(cloud.enabled)
    cloud.url = _expand_env(cloud.url).rstrip("/")
    cloud.site_id = _expand_env(cloud.site_id)
    cloud.api_key = _expand_env(cloud.api_key) or os.environ.get("PREDATORALERT_CLOUD_KEY", "")
    if cloud.enabled:
        if not cloud.url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
            raise ConfigError("cloud.url must start with https:// (plain http only for localhost tests).")
        if not cloud.site_id or not cloud.api_key:
            raise ConfigError("cloud.site_id and cloud.api_key (or env PREDATORALERT_CLOUD_KEY) are required.")

    cfg = AppConfig(
        site_name=str(raw.get("site_name", "Resort")),
        cameras=cameras,
        process_fps=float(raw.get("process_fps", 3.0)),
        detector=_build(DetectorConfig, raw.get("detector")),
        confirm=confirm,
        alarm=_build(AlarmConfig, raw.get("alarm")),
        telegram=telegram,
        storage=_build(StorageConfig, raw.get("storage")),
        health=_build(HealthConfig, raw.get("health")),
        dashboard=dashboard,
        cloud=cloud,
    )
    if cfg.process_fps <= 0:
        raise ConfigError("process_fps must be above 0.")
    return cfg


def load_config(path: str | Path) -> AppConfig:
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return parse_config(raw)
