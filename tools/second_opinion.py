"""Does a bigger online model improve the phone's answer? Measured on public pictures only.

  python tools/second_opinion.py cases.json gemini-3.1-flash-lite [--limit 20]

cases.json: [{"id", "group", "image" (path), "now" (the phone would alert), "suspects": [{"box": [x1,y1,x2,y2],
"score", "person" (truth)}]}]. Answers are kept in <cases>.<model>.json, so a stopped run goes on where it was.

The key goes in the header x-goog-api-key: from GEMINI_API_KEY, or added by the network when that is not set.
NEVER point this at a customer's pictures with a free key: Google may use those and people may read them.
"""
import argparse
import base64
import json
import os
import pathlib
import time
import urllib.error
import urllib.request

import cv2
import numpy as np

ASK = """Two pictures from a security camera, often dark. The first is the whole view with numbered boxes.
The second shows each box enlarged, as recorded above and brightened below, in the same order from left to right.
For each box: is a real person in it, also partly hidden or hard to see? Say "unsure" if you can't tell.
Then say in one short sentence what is happening, only what is visible, without guessing who someone is or what they intend."""
SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "boxes": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "number": {"type": "INTEGER"}, "person": {"type": "STRING", "enum": ["yes", "no", "unsure"]}}, "required": ["number", "person"]}},
        "text": {"type": "STRING"},
    },
    "required": ["boxes", "text"],
}


def pictures(case):
    im = cv2.imread(case["image"])
    h, w = im.shape[:2]
    crops = []
    for s in case["suspects"]:
        x1, y1, x2, y2 = s["box"]
        r = max(x2 - x1, y2 - y1) * 0.75
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        c = im[int(max(0, cy - r)):int(min(h, cy + r)) + 1, int(max(0, cx - r)):int(min(w, cx + r)) + 1]
        c = cv2.resize(c, (240, 240), interpolation=cv2.INTER_CUBIC)
        bright = np.clip(c * min(8.0, 130 / max(1.0, c.mean())), 0, 255).astype(np.uint8)
        crops.append(np.vstack([c, bright]))
    for i, s in enumerate(case["suspects"], 1):
        x1, y1, x2, y2 = map(int, s["box"])
        cv2.rectangle(im, (x1 - 2, y1 - 2), (x2 + 2, y2 + 2), (0, 255, 255), 1)
        cv2.putText(im, str(i), (x1, max(14, y1 - 4)), 0, 0.6, (0, 255, 255), 2)
    return [base64.b64encode(cv2.imencode(".jpg", p, [1, 88])[1]).decode() for p in (im, np.hstack(crops))]


def gemini(model, images):
    body = {
        "contents": [{"parts": [{"inline_data": {"mime_type": "image/jpeg", "data": d}} for d in images] + [{"text": ASK}]}],
        "generationConfig": {"responseMimeType": "application/json", "responseSchema": SCHEMA},
    }
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", json.dumps(body).encode(),
        {"Content-Type": "application/json", "x-goog-api-key": os.environ.get("GEMINI_API_KEY", "placeholder")})
    t = time.time()
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.load(r)
    answer = json.loads("".join(p.get("text", "") for p in out["candidates"][0]["content"]["parts"] if not p.get("thought")))
    u = out["usageMetadata"]
    return {"answer": answer, "seconds": time.time() - t, "in": u["promptTokenCount"],
            "out": u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)}


def report(cases, got):
    for group in sorted({c["group"] for c in cases}):
        cs = [c for c in cases if c["group"] == group and c["id"] in got]
        votes = [(s, next((b["person"] for b in got[c["id"]]["answer"]["boxes"] if b["number"] == i), "unsure"))
                 for c in cs for i, s in enumerate(c["suspects"], 1)]
        line = [f"{group}: {len(cs)} pictures"]
        for truth, name in ((True, "people"), (False, "not people")):
            v = [(s, a) for s, a in votes if s["person"] is truth]
            if v:
                line.append(f"{name} {len(v)}: phone says yes {sum(s['score'] >= .3 for s, _ in v)}, online yes "
                            f"{sum(a == 'yes' for _, a in v)}, no {sum(a == 'no' for _, a in v)}, unsure {sum(a == 'unsure' for _, a in v)}")
        print(" | ".join(line))
    g = list(got.values())
    if g:
        print(f"{np.mean([x['in'] for x in g]):.0f} tokens in, {np.mean([x['out'] for x in g]):.0f} out, {np.median([x['seconds'] for x in g]):.1f} s per picture")


def main():
    a = argparse.ArgumentParser()
    a.add_argument("cases", type=pathlib.Path)
    a.add_argument("model")
    a.add_argument("--limit", type=int, default=10**9)
    a.add_argument("--pause", type=float, default=5.0, help="seconds between questions; the free tier allows few a minute")
    a = a.parse_args()
    cases = json.loads(a.cases.read_text())
    store = a.cases.with_suffix(f".{a.model}.json")
    got = json.loads(store.read_text()) if store.exists() else {}
    for c in [c for c in cases if c["id"] not in got][:a.limit]:
        try:
            got[c["id"]] = gemini(a.model, pictures(c))
        except urllib.error.HTTPError as e:
            print(c["id"], e.code, flush=True)
            if e.code in (400, 401, 403, 404):
                print(e.read()[:300].decode(errors="replace"))
                break
            time.sleep(25)  # too many questions this minute, or the service is busy: this one stays open for the next run
        except (KeyError, ValueError, OSError) as e:  # an odd answer or a lost line: this one stays open
            print(c["id"], type(e).__name__)
        store.write_text(json.dumps(got))
        time.sleep(a.pause)
    report(cases, got)


if __name__ == "__main__":
    main()
