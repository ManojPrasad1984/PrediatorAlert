"""python -m ownerapp            start the server (port from PORT, default 8080)
With WATCHDOG_WAKE_URL set it only wakes a sleeping server, so that it notices silent site phones."""

import logging
import os
import urllib.request


def main() -> int:
    if wake := os.environ.get("WATCHDOG_WAKE_URL"):
        for left in (2, 1, 0):
            try:
                urllib.request.urlopen(wake.rstrip("/") + "/healthz", timeout=60).close()
                return 0
            except OSError as exc:
                print("Not reached:", exc, "- trying again" if left else "")
        return 1
    import uvicorn

    from ownerapp.service import Service
    from ownerapp.settings import Settings
    from ownerapp.web import create_app

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("azure").setLevel(logging.WARNING)
    svc = Service(Settings.from_env())
    live = ", ".join(n for n, c in svc.channels.items() if c.live) or "none, all in test mode"
    logging.info("Store: %s. Real messages: %s", svc.cfg.store, live)
    # No access log: the links in messages are secret.
    uvicorn.run(create_app(service=svc), host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "8080")), access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
