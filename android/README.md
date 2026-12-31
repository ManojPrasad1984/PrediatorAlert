# WatchDog for Android

Turns an Android phone on a charger into the site detector, in place of a PC. It reads a
CCTV recorder or IP cameras over the local network (or uses the phone's own camera), looks
for animals and people on the phone, and contacts the server only for an alert and a heartbeat.

* `core/`: detection, movement check, alert rules, recorder login, sending. Plain Kotlin, so
  it is tested on any computer against the Python version.
* `app/`: the Android app. Android 8.0 or newer, 64-bit and 32-bit ARM.

It uses the same models at full precision and the same rules as `predatoralert/`:
`watchdog-v0` for tigers, leopards and bears, `yolo11n` for people.

## Build

1. The models are not in this public repository. Export them on a PC with Ultralytics:

   ```
   python -m predatoralert.export_onnx models/watchdog-v0.pt --out android/app/src/main/assets/watchdog-v0.onnx
   python -m predatoralert.export_onnx yolo11n.pt --out android/app/src/main/assets/yolo11n.onnx
   ```
2. Install JDK 21, Gradle 8.14 and the Android SDK (platform 36), and set `ANDROID_HOME`.
3. `cd android && gradle :app:assembleRelease`. The APK is in `app/build/outputs/apk/release/`.
   It is signed with the build computer's debug key: fine for tests, not for clients.

## Test

`gradle -PcoreOnly=1 :core:test` needs no Android SDK. Two tests do more when told to:

* `WATCHDOG_PARITY_DIR`: a folder with both `.onnx` files, `photos/` and `ref.json` (what the
  PC version found: `{"watchdog-v0": {"a.jpg": [["tiger", 0.83, x1, y1, x2, y2]]}, "yolo11n": {}}`).
* `WATCHDOG_SERVER_TEST`: `url|key|siteId` of a running test server. Leave `siteId` empty for
  the alert server. It raises an alert there, so never use a live one.

## Good to know

* **Recorder password:** checked once before each connection. A refused password is never
  tried again until it is changed, because recorders lock the account.
* **Every phone needs its own site ID and key,** or a silent phone hides behind a working one.
* **Azure hub:** heartbeats go out when the hour strikes, so many phones wake the free hub only
  once an hour.
* **Many cameras:** with 3 or more, the recorder's light stream is used. The app shows how
  often each camera is checked. "Start the 10-camera test" measures the worst case.
* **After a phone restart** Android does not let an app use the phone's own camera until someone
  opens it. The app says so and tells the server. CCTV cameras carry on by themselves.
* **Limits:** no video clips (the recorder has them), no zones yet, no "camera was turned" check.

The photo in the self-test is by にほ, CC BY 2.0,
https://www.flickr.com/photos/nihongi/6101890071
