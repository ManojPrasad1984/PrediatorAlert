"""Export a YOLO .pt model to ONNX for the small-memory `onnx` detector backend.

Run on a PC that has Ultralytics installed (setup.bat installs it):
    python -m predatoralert.export_onnx yolo11n.pt
    python -m predatoralert.export_onnx models/predatoralert-v0.pt --imgsz 640
The .onnx file is written next to the .pt file. Then in config.yaml:
    detector:
      backend: onnx
      weights: "models/predatoralert-v0.onnx"
"""

from __future__ import annotations

import argparse


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("weights", help="path to a YOLO .pt file")
    p.add_argument("--imgsz", type=int, default=640)
    p.add_argument("--out", help="where to put the .onnx file (default: next to the .pt file)")
    args = p.parse_args(argv)
    from ultralytics import YOLO

    out = YOLO(args.weights).export(format="onnx", imgsz=args.imgsz, dynamic=False, simplify=True)
    if args.out:
        import shutil
        from pathlib import Path

        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        out = shutil.move(out, args.out)
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
