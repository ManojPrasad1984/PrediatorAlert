import time

import cv2
import numpy as np

from predatoralert.check import run_check
from predatoralert.config import parse_config
from predatoralert.detector import Detection, MockDetector
from predatoralert.stream import CameraReader, image_files


def make_images(folder, n=2):
    folder.mkdir()
    for i in range(n):
        cv2.imwrite(str(folder / f"img{i}.jpg"), np.full((120, 160, 3), 60 * i, np.uint8))
    (folder / "notes.txt").write_text("ignored")


def test_image_folder_source(tmp_path):
    make_images(tmp_path / "pics")
    assert [p.name for p in image_files(str(tmp_path / "pics"))] == ["img0.jpg", "img1.jpg"]
    r = CameraReader("Photos", str(tmp_path / "pics"), image_seconds=0.3)
    r.start()
    r.join(timeout=5)
    assert r.finished and r.latest() is not None and r.current_file == "img1.jpg"


class EveryFrame(MockDetector):
    def detect(self, image):
        self.calls += 1
        return [Detection("leopard", 0.9, (10, 10, 60, 100))]


def test_check_report_images_and_video(tmp_path):
    make_images(tmp_path / "pics")
    video = tmp_path / "clip.mp4"
    w = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 10, (160, 120))
    for _ in range(30):
        w.write(np.zeros((120, 160, 3), np.uint8))
    w.release()
    cfg = parse_config({"cameras": [{"name": "x", "source": "0"}], "storage": {"data_dir": str(tmp_path / "data")}})
    report = run_check(cfg, EveryFrame(), [str(tmp_path / "pics"), str(video)], open_browser=False)
    page = report.read_text(encoding="utf-8")
    assert "3 file(s)" in page and "ALARM" in page and "would alert" in page
    assert len(list(report.parent.glob("*.jpg"))) == 3
