# WatchDog for Android

Turns an Android phone on a charger into the site detector, in place of a PC. It reads a
CCTV recorder or IP cameras over the local network (or uses the phone's own camera), looks
for people, vehicles and animals on the phone, and contacts the server only for an alert and a heartbeat.

* `core/`: detection, movement check, alert rules, finding and reading cameras, linking, sending. Plain Kotlin, so
  it is tested on any computer against the Python version.
* `app/`: the Android app. Android 8.0 or newer, 64-bit and 32-bit ARM.

It looks for people and vehicles in two steps (see Theft rules), and with our own `watchdog-v0` for
tigers, leopards and bears, with the same rules as `predatoralert/`.

## Build

1. The models are not in this public repository. Export them on a PC with Ultralytics:

   ```
   python -m predatoralert.export_onnx models/watchdog-v0.pt --out android/app/src/main/assets/watchdog-v0.onnx
   ```
   Put `scout.onnx` and `judge.onnx` (see Theft rules) in the same folder. `python tools/half_weights.py in.onnx out.onnx`
   halves their size; the phone unpacks them while loading and computes as before.
2. Install JDK 21, Gradle 8.14 and the Android SDK (platform 36), and set `ANDROID_HOME`.
3. `cd android && gradle :app:assembleRelease`. The APK is in `app/build/outputs/apk/release/`.
   `-PwatchdogServer=https://...` builds in the owner's server, so clients only type a code.
   Set `WATCHDOG_KEYSTORE` and `WATCHDOG_KEYSTORE_PASSWORD` to sign with the shared test key, or
   an update does not install over an older version. The store version needs its own key.

## Test

`gradle -PcoreOnly=1 :core:test --rerun` needs no Android SDK. Some tests do more when told to:

* `WATCHDOG_PARITY_DIR`: a folder with both `.onnx` files, `photos/` and `ref.json` (what the
  PC version found: `{"watchdog-v0": {"a.jpg": [["tiger", 0.83, x1, y1, x2, y2]]}, "yolo11n": {}}`).
* `WATCHDOG_SERVER_TEST`: the link of a fresh code from a running test server (`ownerapp`),
  `http://127.0.0.1:8080/link?code=12345678`. It raises an alert there, so never use a live one.
* `WATCHDOG_BROWSER_LOGIN`: `public key|private key|locked login`, made with WebCrypto.
* `WATCHDOG_RTSP_TEST`: `rtsp://...|file.h264` saves 60 pictures of a camera to the file.
* `WATCHDOG_FIND_TEST`: `user|password` of a recorder on port 554 of this computer.

* `WATCHDOG_MODELS` (folder with `scout.onnx`, `judge.onnx`) and `WATCHDOG_CLIP_TEST` (folders with one picture a
  second and `zones.txt`, lines like `Diesel tank|STAY|30|.1,.2 .4,.2 .4,.6`) print the theft alerts of a real recording.

## Theft rules (in `core/`)

* `SecurityDetector`: YOLOX-Tiny (Apache 2.0) looks at every picture. Only if it suspects a person does RF-DETR Nano
  (Apache 2.0) look again. RF-DETR Atto, Femto and Pico are NOT free to use this way.
  Get `scout.onnx` from the YOLOX release 0.1.1rc0 (`yolox_tiny.onnx`) and `judge.onnx` with
  `pip install rfdetr onnx` and `RFDETRNano().export()`. Neither belongs in this public repository.
* `ZoneWatcher`: someone in a zone, someone staying at it, a parked vehicle that moves. Zones are corner points from
  0 to 1, so they fit every picture size.
* `ViewMonitor`: the camera was turned or moved, so its zones do not fit any more.

## Good to know

* **The phone is view-only.** The owner sets everything in the owner's app. On the phone are left: linking,
  what Android asks for on the phone itself, and how things are. While the link works nobody can link
  the phone to somebody else, and a phone that changes to another account starts empty.
* **Settings** come whole with the answer to a heartbeat, with a number (`rev`) that the phone reports back.
* **Recorder login:** the owner's browser locks it with this phone's public key. The address is inside it and
  must be on the site's own network. A refused password is never tried again until the owner says so,
  because recorders lock the account.
* **Locked phone:** hand a new or reset phone to the app and nobody can leave or remove it:
  `adb shell dpm set-device-owner app.watchdog.site/app.watchdog.AdminReceiver` before any account is added.
  A phone in normal use can't be locked this way: set a screen lock that only the owner knows.
  The app keeps its data where it can be read before the first unlock, so it goes on after a power cut.
* **Finding cameras:** asks the way the makers' own tools do (CP PLUS and Dahua, Hikvision,
  ONVIF) and looks which addresses offer video on port 554. It never logs in by itself.
* **Free server:** reports go out every ten minutes on the clock, so all phones wake it together, every five
  seconds while the owner sets up, and at once when something goes wrong (`Problems.kt`).
* **Own video reader:** ExoPlayer builds addresses that CP PLUS and Dahua recorders refuse.
* **No usage data:** ONNX Runtime's reporting to its maker is taken out of the app.
* **Many cameras:** with 3 or more, the recorder's light stream is used. The app shows how
  often each camera is checked. The 10-camera test from the owner's app measures the worst case.
* **After a phone restart** Android does not let an app use the phone's own camera until someone
  opens it. The app says so and tells the owner. CCTV cameras carry on by themselves.
* **Limits:** no video clips (the recorder has them), zones and the "camera was turned" check are not connected to the app yet.

The photo in the self-test is by にほ, CC BY 2.0,
https://www.flickr.com/photos/nihongi/6101890071
