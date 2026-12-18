import pytest

from predatoralert.config import ConfigError, parse_config

BASE = {"cameras": [{"name": "Gate", "source": "rtsp://cam"}]}


def test_minimal_config():
    cfg = parse_config(BASE)
    assert cfg.cameras[0].name == "Gate" and cfg.process_fps == 3.0


def test_needs_a_camera():
    with pytest.raises(ConfigError):
        parse_config({})


def test_zone_must_be_fractions():
    with pytest.raises(ConfigError):
        parse_config({"cameras": [{"name": "A", "source": "x", "zone": [[0, 0], [640, 0], [640, 480]]}]})


def test_unknown_key_rejected():
    with pytest.raises(ConfigError):
        parse_config({**BASE, "alarm": {"volume": 11}})


def test_env_password_expanded(monkeypatch):
    monkeypatch.setenv("CAM_PASS", "s3cret")
    cfg = parse_config({"cameras": [{"name": "A", "source": "rtsp://admin:${CAM_PASS}@10.0.0.2/"}]})
    assert "s3cret" in cfg.cameras[0].source


def test_unset_token_is_empty(monkeypatch):
    monkeypatch.delenv("PREDATORALERT_TELEGRAM_TOKEN", raising=False)
    cfg = parse_config({**BASE, "telegram": {"enabled": True, "bot_token": "${PREDATORALERT_TELEGRAM_TOKEN}"}})
    assert cfg.telegram.bot_token == ""


def test_duplicate_camera_names():
    with pytest.raises(ConfigError):
        parse_config({"cameras": [{"name": "A", "source": "1"}, {"name": "A", "source": "2"}]})
