# PredatorAlert (pilot)

Turns a resort's CCTV into an early warning for **tigers, leopards and sloth bears**.
When an animal is confirmed on a camera it:

1. sounds a siren on the PC speaker (and an outdoor siren through an optional USB relay),
2. sends a Telegram message with a photo to the night staff,
3. saves a snapshot, a 20-second clip and a log entry.

Everything that keeps people safe runs on the local PC. If the internet is down, the
siren and recording still work and phone alerts are sent when the link returns.

## How it decides to alarm

| Step | Rule | Why |
| --- | --- | --- |
| Detect | The model looks at ~3 frames per second per camera | Animals walk; 3 fps is enough and keeps a laptop cool |
| Threshold | Each species has its own minimum confidence (`confirm.thresholds`) | Tune per site |
| Zone | Optional polygon per camera; only animals whose feet are inside count | Ignore the forest edge, watch the path |
| Confirm | Species seen in 3 of the last 5 analysed frames | One wrong frame never sounds the siren |
| Cooldown | One alert per camera and species every 2 minutes | One leopard = one alert, not twenty |

## Setup on Windows

1. Install **Python 3.11 or 3.12** from python.org (tick "Add Python to PATH").
2. Open PowerShell in this folder and run:

   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   copy config.example.yaml config.yaml
   ```

   Or just double-click `setup.bat`.
3. Edit `config.yaml`: site name, cameras, and the model path (see "The model" below).
4. Check the siren and Telegram: `python -m predatoralert --test-alert`
5. Run: `python -m predatoralert` (or double-click `run.bat`). Stop with Ctrl+C.
6. See recent events: `python -m predatoralert --events 20`

Photos and clips are under `data/events/<date>/`; the log is `data/predatoralert.db`.

## Dashboard

While PredatorAlert runs, open **http://localhost:8765** in a browser. It shows:

* a red banner with a **Silence alarm** button while the siren is sounding,
* today's tiger, leopard and sloth bear counts, cameras online, and alerts still to check,
* the live view of every camera, with its alert zone shaded,
* every alert with its photo and clip, searchable by date, animal, camera and checked/not,
* **Real** / **False alarm** buttons on each alert. Guards' answers are stored and are
  the training data that makes the next model better,
* a **Test siren** button.

To look through past alerts without running the cameras:
`python -m predatoralert --dashboard-only`

To demo with a video file or a **folder of photos** instead of a camera, set the camera
`source` to the file or folder and run `python -m predatoralert --loop-video` so it keeps
replaying. Each photo is shown for 4 seconds (`--image-seconds 6` to change). For slide
shows, lower `confirm.cooldown_seconds` (e.g. 10) so each photo can raise its own alert.

## Testing the model on photos and videos

```powershell
python -m predatoralert --check C:\path\to\photos C:\path\to\video.mp4
```

This runs the model on every photo and video (folders are searched), applies the same
alarm rules, and opens a report page in the browser showing what was found in each,
with boxes drawn: green = passes the alarm threshold, grey = seen but too weak. Videos
show the time the siren would have sounded. Nothing is alarmed or sent. Reports are
kept in `data/checks/`.

Free test footage you may use (also commercially): Pexels and Pixabay videos and photos
(search tiger, leopard, sloth bear), Wikimedia Commons, and LILA BC camera-trap images.
Do not use YouTube downloads: its terms forbid downloading and the footage is copyrighted.

To open the dashboard from phones on the resort Wi-Fi, set `dashboard.host: "0.0.0.0"`,
set a password (`setx PREDATORALERT_DASHBOARD_PASSWORD "..."`), allow Python through the
Windows firewall, and open `http://<this-PC's-IP>:8765` on the phone.

### Finding a camera's RTSP address

Use the **sub-stream** (smaller, faster). Typical addresses:

| Brand | RTSP URL |
| --- | --- |
| CP Plus / Dahua | `rtsp://admin:PASSWORD@192.168.1.64:554/cam/realmonitor?channel=1&subtype=1` |
| Hikvision | `rtsp://admin:PASSWORD@192.168.1.64:554/Streaming/Channels/102` |
| Through an NVR/DVR | same pattern with the NVR's IP and `channel=N` |

Test the address in VLC (Media > Open Network Stream) before putting it in the config.
Keep passwords out of the file with `${CAM_PASS}` and set it in Windows:
`setx CAM_PASS "yourpassword"`.

### Telegram alerts

1. In Telegram, message **@BotFather**, send `/newbot`, and copy the token.
2. Each guard opens the bot and presses Start (or add the bot to a staff group).
3. Get the chat id: open `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser after
   sending the bot a message; copy `chat.id`.
4. `setx PREDATORALERT_TELEGRAM_TOKEN "<TOKEN>"`, put the chat ids in `config.yaml`,
   set `telegram.enabled: true`, then run `--test-alert`.

### Outdoor siren (optional)

A USB relay board (e.g. LCUS-1, about ₹500) can switch a 12 V siren and strobe. Set
`alarm.relay_serial_port` to its COM port (see Device Manager) and `pip install pyserial`.

## The model

The detector is pluggable (`detector.weights` + `detector.class_map`).

* **For a quick pipeline test** use the stock COCO model `yolo11n.pt` (downloads
  automatically). It knows `bear` and `person` but **not tigers or leopards**.
* **For pilots** train the PredatorAlert model on public camera-trap and photo data:
  see [training/README.md](training/README.md). It learns tiger, leopard, bear and
  person, plus look-alikes (dog, cat, cattle, deer, monkey, wild boar) so dogs are not
  called leopards.
* **Then** add labelled footage from the pilot resorts' own cameras, day and night, and
  retrain. That is what makes it reliable.

### Small-memory detector (ONNX)

`detector.backend: onnx` runs an exported model with onnxruntime instead of PyTorch:
about 200 MB of memory instead of over 1 GB, and no Ultralytics needed on the box.

```powershell
python -m predatoralert.export_onnx yolo11n.pt --out models/yolo11n.onnx
```

```yaml
detector:
  backend: onnx
  weights: "models/yolo11n.onnx"
  threads: 0          # 0 = all CPU cores
```

## Azure (always-free services only)

Everything runs on services Azure keeps free after the 12-month offers end. Detection
and the siren stay on the resort box; Azure only shows and stores.

| Part | Azure service | What it does |
|---|---|---|
| Demo | Container Apps, scale to zero | Sample photos through the ONNX detector; dashboard link for sales meetings |
| Hub | Container Apps, scale to zero | One page for all resorts; receives alerts and heartbeats from each box |
| Hub data | Cosmos DB free tier (or `sqlite`, lost on restart) | Events, small snapshots, site status |
| Image | GitHub Container Registry (free) | Built by `.github/workflows/container.yml` on every push to `main` |

Deploy from Azure Cloud Shell (Bash): `bash deploy/azure/deploy.sh`. Every choice is a
setting at the top of the script (`DEPLOY_DEMO`, `DEPLOY_HUB`, `HUB_STORE`, CPU and
memory, region, site ids). To connect a resort box to the hub, add to its `config.yaml`:

```yaml
cloud:
  enabled: true
  url: "https://predatoralert-hub.<id>.centralindia.azurecontainerapps.io"
  site_id: "moharli-1"
  api_key: "${PREDATORALERT_CLOUD_KEY}"   # the key deploy.sh printed for this site
  send_snapshots: true                    # one small JPEG per alert; video never leaves the site
  heartbeat_minutes: 60
```

Uploads wait in a local queue while the internet is down. The hub can be run anywhere
else too: `PREDATORALERT_MODE=hub python -m predatoralert` (settings in `predatoralert/hub.py`).

## Tests

```powershell
pip install pytest
python -m pytest
```

The tests cover the confirmation and zone logic, cooldowns, config validation, the
offline outbox, Telegram sending, camera-offline alerts, the dashboard API (filters,
feedback, password, no file-path leaks), and an end-to-end run on a generated video
with a scripted detector.

## Licence note (read before selling)

This pilot uses **Ultralytics YOLO**, which is **AGPL-3.0**. That is fine for
development and free pilots. Before selling the product as closed software, either buy
an Ultralytics commercial licence or move to a permissively licensed detector
(MegaDetector, RT-DETR, YOLOX). The detector is isolated in `predatoralert/detector.py`
so it can be swapped. Training data credits are written to `ATTRIBUTION.csv` by the
dataset builder.

## Project layout

```
predatoralert/
  app.py       main loop, health monitor, command line
  stream.py    camera readers with auto-reconnect and a rolling clip buffer
  detector.py  model backends (Ultralytics, ONNX; mock for tests)
  confirm.py   thresholds, zones, 3-of-5 confirmation, cooldown
  alarm.py     siren (speaker + optional USB relay)
  notify.py    Telegram sender and the offline outbox
  storage.py   SQLite events, snapshots, clips, retention
  dashboard.py local web dashboard (standard library only)
  cloud.py     optional upload of alerts and heartbeats to the hub
  hub.py       central hub for many resorts (sqlite or Cosmos DB)
  export_onnx.py  export a YOLO .pt to ONNX
  web/         the dashboard and hub pages
deploy/
  demo/        cloud demo config and sample photos (see media/ATTRIBUTION.txt)
  azure/       deploy.sh for Azure Container Apps + Cosmos DB free tier
Dockerfile     one image for the demo and the hub
training/      build the dataset from public data and train the model
tests/
```
