"""Train the PredatorAlert detector with Ultralytics YOLO and export it.

    python training/train.py --data datasets/predatoralert/data.yaml --epochs 60

On a free Google Colab T4 GPU, YOLO11n at 640 px on ~10,000 images takes
roughly 1-2 hours for 60 epochs. On a laptop CPU it is far slower; use Colab.

The best weights are copied to models/predatoralert-v0.pt, and an OpenVINO
export is written next to them for fast inference on Intel mini PCs.
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--data", required=True)
    p.add_argument("--model", default="yolo11n.pt", help="starting weights (yolo11n.pt or yolo11s.pt)")
    p.add_argument("--epochs", type=int, default=60)
    p.add_argument("--imgsz", type=int, default=640)
    p.add_argument("--batch", type=int, default=16)
    p.add_argument("--device", default=None, help="'0' for GPU, 'cpu' for CPU; default picks automatically")
    p.add_argument("--name", default="predatoralert")
    p.add_argument("--out", default="models/predatoralert-v0.pt")
    p.add_argument("--export", default="openvino", help="openvino, onnx, or none")
    args = p.parse_args(argv)

    from ultralytics import YOLO

    model = YOLO(args.model)
    results = model.train(
        data=args.data,
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=args.device,
        name=args.name,
        patience=15,
        # Night CCTV is often greyscale IR: train with some colour removed so the
        # model does not depend on the orange of a tiger.
        hsv_s=0.7,
        hsv_v=0.5,
        degrees=0.0,
        fliplr=0.5,
        mosaic=1.0,
        close_mosaic=10,
    )
    best = Path(results.save_dir) / "weights" / "best.pt"
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(best, out)
    print(f"Best weights copied to {out}")

    metrics = YOLO(out).val(data=args.data, imgsz=args.imgsz, device=args.device)
    names = metrics.names
    print("\nPer-class mAP50 on the validation split:")
    for i, ap in enumerate(metrics.box.ap50):
        cls = metrics.box.ap_class_index[i]
        print(f"  {names[int(cls)]:<10} {ap:.3f}")

    if args.export != "none":
        try:
            exported = YOLO(out).export(format=args.export, imgsz=args.imgsz)
            print(f"Exported {args.export} model: {exported}")
        except Exception as exc:  # the .pt weights are already saved; export can be retried
            print(f"Export to {args.export} failed ({exc}). Weights are still at {out}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
