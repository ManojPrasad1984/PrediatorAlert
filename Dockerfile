# One image, two jobs:
#   demo (default): plays deploy/demo/media through the detector, dashboard on port 8765
#   hub:            set PREDATORALERT_MODE=hub (see predatoralert/hub.py), page and API on port 8780
# Build needs models/yolo11n.onnx (python -m predatoralert.export_onnx yolo11n.pt);
# the GitHub workflow .github/workflows/container.yml does that for you.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENCV_LOG_LEVEL=OFF OPENCV_FFMPEG_LOGLEVEL=-8 \
    PREDATORALERT_DEMO_SOURCE=deploy/demo/media

WORKDIR /app
COPY requirements-cloud.txt .
RUN pip install --no-cache-dir -r requirements-cloud.txt

COPY predatoralert predatoralert
COPY deploy/demo deploy/demo
COPY models/*.onnx models/

RUN useradd --create-home --uid 10001 app && mkdir -p data hub-data && chown app data hub-data
USER app

EXPOSE 8765 8780
CMD ["python", "-m", "predatoralert", "--config", "deploy/demo/config.demo.yaml", "--loop-video", "--image-seconds", "6"]
