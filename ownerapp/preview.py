"""python -m ownerapp.preview out.html   one file with the demo in it, to share without a server"""

import base64
import json
import sys
from pathlib import Path

WEB = Path(__file__).parent / "web"
TYPES = {".jpg": "image/jpeg", ".svg": "image/svg+xml", ".woff2": "font/woff2"}


def data(name: str) -> str:
    p = WEB / name
    return f"data:{TYPES[p.suffix]};base64,{base64.b64encode(p.read_bytes()).decode()}"


def build() -> str:
    css, app, demo = ((WEB / n).read_text("utf-8") for n in ("app.css", "app.js", "demo.js"))
    for font in ("anek.woff2", "anek-ext.woff2"):
        css = css.replace(f"/{font}", data(font))
    images = {n: data(f"demo-{n}.jpg") for n in ("tiger", "fence", "pond", "trail")} | {"icon": data("icon.svg")}
    about = (
        "The WatchDog owner app with made-up data. A resort or house owner sees each camera, answers a wildlife alert, switches cameras on "
        "and off, chooses who is called and picks a plan. Dark green and orange, works on phone and desktop. A security camera alert app demo."
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>WatchDog owner app</title>'
        f'<meta name="claude:search" content="{about}"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
        f'<style>{css}</style></head><body><div id="app"></div><dialog id="sheet" aria-labelledby="sheet-title"></dialog>'
        '<dialog id="alarm" aria-labelledby="alarm-title"></dialog><div id="toast" role="status" aria-live="polite"></div>'
        f"<script>window.DEMO_IMG={json.dumps(images)}</script><script>{demo}</script><script>{app}</script></body></html>"
    )


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(build(), "utf-8")
