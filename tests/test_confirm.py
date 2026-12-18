from predatoralert.config import ConfirmConfig
from predatoralert.confirm import Confirmer, point_in_polygon
from predatoralert.detector import Detection

W, H = 1000, 1000
LOWER_HALF = [(0, 0.5), (1, 0.5), (1, 1), (0, 1)]


def det(species="leopard", conf=0.8, box=(400, 600, 600, 900)):
    return Detection(species, conf, box)


def feed(c, frames, zone=None, start=0.0, step=0.33, cam="cam1"):
    out = []
    for i, dets in enumerate(frames):
        out += c.update(cam, dets, W, H, zone, start + i * step)
    return out


def test_point_in_polygon():
    assert point_in_polygon(0.5, 0.75, LOWER_HALF)
    assert not point_in_polygon(0.5, 0.25, LOWER_HALF)


def test_needs_three_of_five_frames():
    c = Confirmer(ConfirmConfig())
    assert feed(c, [[det()], [det()]]) == []
    alerts = feed(Confirmer(ConfirmConfig()), [[det()], [], [det()], [], [det()]])
    assert len(alerts) == 1 and alerts[0].species == "leopard"


def test_single_frame_never_alarms():
    c = Confirmer(ConfirmConfig())
    assert feed(c, [[det()], [], [], [], [], [det()], [], [], []]) == []


def test_low_confidence_ignored():
    c = Confirmer(ConfirmConfig())
    assert feed(c, [[det(conf=0.3)]] * 6) == []


def test_zone_filters_by_feet_position():
    c = Confirmer(ConfirmConfig())
    above = det(box=(400, 100, 600, 300))  # feet at y=0.3, outside lower half
    assert feed(c, [[above]] * 5, zone=LOWER_HALF) == []
    assert len(feed(c, [[det()]] * 5, zone=LOWER_HALF, start=100)) == 1


def test_cooldown_one_alert_per_animal():
    c = Confirmer(ConfirmConfig(cooldown_seconds=120))
    alerts = feed(c, [[det()]] * 60)  # ~20 s of a leopard in view
    assert len(alerts) == 1
    later = feed(c, [[det()]] * 5, start=200)
    assert len(later) == 1


def test_cooldown_is_per_camera_and_species():
    c = Confirmer(ConfirmConfig())
    a = feed(c, [[det("leopard")]] * 3, cam="gate")
    b = feed(c, [[det("leopard")]] * 3, cam="kitchen")
    t = feed(c, [[det("tiger")]] * 3, cam="gate", start=10)
    assert len(a) == len(b) == len(t) == 1


def test_person_not_alerted_unless_listed():
    c = Confirmer(ConfirmConfig())
    assert feed(c, [[det("person", 0.9)]] * 5) == []
    c2 = Confirmer(ConfirmConfig(alert_species=["person"]))
    assert len(feed(c2, [[det("person", 0.9)]] * 5)) == 1
