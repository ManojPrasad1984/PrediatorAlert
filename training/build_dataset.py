"""Build a YOLO-format training set for PredatorAlert from public data.

Sources (all allow commercial use with attribution; see ATTRIBUTION.csv written
next to the dataset):
  * Open Images V7 boxes  - annotations CC BY 4.0, images CC BY 2.0
  * LILA BC "WCS Camera Traps" - CDLA-Permissive-1.0. Real camera-trap
    photos, many at night / IR, which is what resort CCTV sees.
  * --extra DIR: your own labelled resort footage in YOLO format. This is the
    most valuable source; add it as soon as pilots produce it.

Besides the target species we also train "look-alike" classes (dog, cat,
cattle, deer, monkey, wild boar). The app ignores them, but teaching the model
that a dog is a dog is what stops dogs being called leopards at 2 am.

Sloth bear: no public box dataset has enough of them. "bear" is trained on
other bear species and mapped to sloth_bear in the app; pilot footage of real
sloth bears should replace this as soon as possible.

Usage:
    python training/build_dataset.py --out datasets/predatoralert --per-class 1500
    python training/build_dataset.py --out datasets/small --per-class 40   # quick check
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import random
import sys
import urllib.request
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CLASSES = ["tiger", "leopard", "bear", "person", "dog", "cat", "cattle", "deer", "monkey", "wild_boar"]
IDX = {c: i for i, c in enumerate(CLASSES)}

OI_BASE = "https://storage.googleapis.com/openimages"
OI_IMG = "https://s3.amazonaws.com/open-images-dataset/{split}/{image_id}.jpg"
OI_MIDS = {
    "/m/07dm6": "tiger",
    "/m/0c29q": "leopard",
    "/m/01dws": "bear",
    "/m/01dxs": "bear",  # brown bear
    "/m/01g317": "person",
    "/m/0bt9lr": "dog",
    "/m/01yrx": "cat",
    "/m/01xq0k1": "cattle",
    "/m/09kx5": "deer",
    "/m/08pbxl": "monkey",
}
OI_BOXES = {
    "validation": f"{OI_BASE}/v5/validation-annotations-bbox.csv",
    "test": f"{OI_BASE}/v5/test-annotations-bbox.csv",
    "train": f"{OI_BASE}/v6/oidv6-train-annotations-bbox.csv",  # 2.3 GB, only with --oi-train
}

LILA = "https://storage.googleapis.com/public-datasets-lila"
WCS_META = f"{LILA}/wcs/wcs_20220205_bboxes_with_classes.zip"
WCS_IMG = f"{LILA}/wcs-unzipped/{{file_name}}"
WCS_SPECIES = {
    "panthera tigris": "tiger",
    "panthera pardus": "leopard",
    "helarctos malayanus": "bear",
    "ursus thibetanus": "bear",
    "canis familiaris": "dog",
    "bos taurus": "cattle",
    "rusa unicolor": "deer",
    "muntiacus muntjak": "deer",
    "macaca nemestrina": "monkey",
    "macaca fascicularis": "monkey",
    "sus scrofa": "wild_boar",
}


def download(url: str, dest: Path) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"  downloading {url}")
    with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as fh:
        while chunk := r.read(1 << 20):
            fh.write(chunk)
    tmp.replace(dest)
    return dest


# Each record: {"key", "url", "group", "source", "credit", "boxes": [(cls, cx, cy, w, h)]} (normalised)


def open_images_records(cache: Path, splits: list[str]) -> list[dict]:
    per_image: dict[str, dict] = {}
    skipped = Counter()
    for split in splits:
        path = download(OI_BOXES[split], cache / Path(OI_BOXES[split]).name)
        with open(path, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                cls = OI_MIDS.get(row["LabelName"])
                if cls is None:
                    continue
                image_id = row["ImageID"]
                rec = per_image.setdefault(
                    image_id,
                    {
                        "key": f"oi_{image_id}",
                        "url": OI_IMG.format(split=split, image_id=image_id),
                        "group": f"oi_{image_id}",
                        "source": "open_images",
                        "credit": f"Open Images V7 {split}/{image_id} (CC BY 2.0 image, CC BY 4.0 boxes)",
                        "boxes": [],
                        "bad": False,
                    },
                )
                if row["IsGroupOf"] == "1" or row["IsDepiction"] == "1":
                    rec["bad"] = True  # drawings, toys, crowds: not what a camera sees
                    continue
                x0, x1, y0, y1 = (float(row[k]) for k in ("XMin", "XMax", "YMin", "YMax"))
                rec["boxes"].append((cls, (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0))
    out = []
    for rec in per_image.values():
        if rec.pop("bad") or not rec["boxes"]:
            skipped["group_or_depiction"] += 1
            continue
        out.append(rec)
    print(f"Open Images: {len(out):,} usable images ({dict(skipped)})")
    return out


def wcs_records(cache: Path) -> list[dict]:
    z = download(WCS_META, cache / Path(WCS_META).name)
    with zipfile.ZipFile(z) as zf:
        coco = json.loads(zf.read(next(n for n in zf.namelist() if n.endswith(".json"))))
    cats = {c["id"]: c["name"] for c in coco["categories"]}
    images = {im["id"]: im for im in coco["images"] if not im.get("corrupt")}
    boxes = defaultdict(list)
    foreign = set()
    for a in coco["annotations"]:
        im = images.get(a["image_id"])
        if im is None or "bbox" not in a:
            continue
        cls = WCS_SPECIES.get(cats.get(a["category_id"], ""))
        if cls is None:
            if cats.get(a["category_id"]) not in ("empty",):
                foreign.add(a["image_id"])  # another animal we do not label: drop image
            continue
        x, y, w, h = a["bbox"]
        W, H = im["width"], im["height"]
        boxes[a["image_id"]].append((cls, (x + w / 2) / W, (y + h / 2) / H, w / W, h / H))
    out = []
    for image_id, bxs in boxes.items():
        im = images[image_id]
        if image_id in foreign or im["file_name"].startswith("humans/"):
            continue
        out.append(
            {
                "key": f"wcs_{image_id}",
                "url": WCS_IMG.format(file_name=im["file_name"]),
                "group": f"wcs_loc_{im.get('location', image_id)}",  # whole camera location in one split
                "source": "wcs",
                "credit": f"WCS Camera Traps via LILA BC (CDLA-Permissive-1.0): {im['file_name']}",
                "boxes": bxs,
            }
        )
    print(f"WCS camera traps: {len(out):,} usable images")
    return out


def extra_records(folder: Path) -> list[dict]:
    """Your own YOLO-format data: images/*.jpg + labels/*.txt + classes.txt."""
    names = (folder / "classes.txt").read_text(encoding="utf-8").split()
    out = []
    for img in sorted((folder / "images").glob("*.jpg")):
        label = folder / "labels" / (img.stem + ".txt")
        bxs = []
        if label.exists():
            for line in label.read_text().splitlines():
                parts = line.split()
                if len(parts) == 5 and names[int(parts[0])] in IDX:
                    bxs.append((names[int(parts[0])], *map(float, parts[1:])))
        out.append(
            {
                "key": f"own_{img.stem}",
                "url": img.resolve().as_uri(),
                "group": f"own_{img.stem.split('_')[0]}",  # name files <camera>_<time>.jpg to group by camera
                "source": "own",
                "credit": "own footage",
                "boxes": bxs,  # empty = background image, also useful
            }
        )
    print(f"Own footage: {len(out):,} images")
    return out


def select(records: list[dict], per_class: int, seed: int) -> list[dict]:
    """Class-balanced pick: rarest classes first, own footage always kept."""
    rng = random.Random(seed)
    rng.shuffle(records)
    chosen, count = [], Counter()
    for r in records:
        if r["source"] == "own":
            chosen.append(r)
            count.update({b[0] for b in r["boxes"]})
    by_class = defaultdict(list)
    for r in records:
        if r["source"] != "own":
            for c in {b[0] for b in r["boxes"]}:
                by_class[c].append(r)
    taken = {id(r) for r in chosen}
    for cls in sorted(by_class, key=lambda c: len(by_class[c])):
        # camera-trap images first for each class: closest to CCTV
        pool = sorted(by_class[cls], key=lambda r: r["source"] != "wcs")
        for r in pool:
            if count[cls] >= per_class:
                break
            if id(r) in taken:
                continue
            taken.add(id(r))
            chosen.append(r)
            count.update({b[0] for b in r["boxes"]})
    print("Selected images per class:", dict(sorted(count.items())))
    return chosen


def split_of(group: str, val_fraction: float) -> str:
    h = int(hashlib.md5(group.encode()).hexdigest(), 16) % 1000
    return "val" if h < val_fraction * 1000 else "train"


def fetch_and_write(rec: dict, out: Path, split: str, max_side: int) -> bool:
    from PIL import Image  # pillow ships with ultralytics

    img_path = out / "images" / split / f"{rec['key']}.jpg"
    lbl_path = out / "labels" / split / f"{rec['key']}.txt"
    if img_path.exists() and lbl_path.exists():
        return True
    try:
        with urllib.request.urlopen(rec["url"], timeout=60) as r:
            data = r.read()
        im = Image.open(io.BytesIO(data)).convert("RGB")
        im.thumbnail((max_side, max_side))
        im.save(img_path, quality=90)
    except Exception as exc:  # missing or private images are normal in public datasets
        print(f"  skip {rec['key']}: {exc}", file=sys.stderr)
        return False
    lines = []
    for cls, cx, cy, w, h in rec["boxes"]:
        cx, cy = min(max(cx, 0.0), 1.0), min(max(cy, 0.0), 1.0)
        w, h = min(w, 1.0), min(h, 1.0)
        if w > 0.002 and h > 0.002:
            lines.append(f"{IDX[cls]} {cx:.6f} {cy:.6f} {w:.6f} {h:.6f}")
    lbl_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return True


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, default=Path("datasets/predatoralert"))
    p.add_argument("--cache", type=Path, default=Path("datasets/_cache"))
    p.add_argument("--per-class", type=int, default=1500)
    p.add_argument("--val-fraction", type=float, default=0.15)
    p.add_argument("--max-side", type=int, default=1024, help="resize images so the long side is at most this")
    p.add_argument("--oi-train", action="store_true", help="also use the Open Images train split (2.3 GB CSV)")
    p.add_argument("--no-wcs", action="store_true")
    p.add_argument("--extra", type=Path, help="your own YOLO-format labelled footage")
    p.add_argument("--workers", type=int, default=16)
    p.add_argument("--seed", type=int, default=0)
    args = p.parse_args(argv)

    splits = ["validation", "test"] + (["train"] if args.oi_train else [])
    records = open_images_records(args.cache, splits)
    if not args.no_wcs:
        records += wcs_records(args.cache)
    if args.extra:
        records += extra_records(args.extra)
    chosen = select(records, args.per_class, args.seed)

    for split in ("train", "val"):
        (args.out / "images" / split).mkdir(parents=True, exist_ok=True)
        (args.out / "labels" / split).mkdir(parents=True, exist_ok=True)
    jobs = [(r, split_of(r["group"], args.val_fraction)) for r in chosen]
    with ThreadPoolExecutor(args.workers) as pool:
        ok = list(pool.map(lambda j: fetch_and_write(j[0], args.out, j[1], args.max_side), jobs))
    kept = [j for j, good in zip(jobs, ok) if good]

    with open(args.out / "ATTRIBUTION.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "split", "source", "credit"])
        for r, split in kept:
            w.writerow([f"{r['key']}.jpg", split, r["source"], r["credit"]])
    data_yaml = args.out / "data.yaml"
    data_yaml.write_text(
        f"path: {args.out.resolve().as_posix()}\ntrain: images/train\nval: images/val\n"
        + "names:\n"
        + "".join(f"  {i}: {c}\n" for i, c in enumerate(CLASSES)),
        encoding="utf-8",
    )
    n_val = sum(1 for _, s in kept if s == "val")
    print(f"Wrote {len(kept):,} images ({len(kept) - n_val:,} train / {n_val:,} val) to {args.out}")
    print(f"Next: python training/train.py --data {data_yaml}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
