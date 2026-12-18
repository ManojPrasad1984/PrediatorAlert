# Training the PredatorAlert model

Two steps: build a dataset from public data, then train. Use a free **Google Colab**
GPU for the training step; a laptop CPU is far too slow for a useful model.

## 1. Build the dataset

```bash
pip install -r requirements.txt
python training/build_dataset.py --out datasets/predatoralert --per-class 1500
```

This downloads box annotations and images from:

| Source | What it adds | Licence |
| --- | --- | --- |
| Open Images V7 (validation + test splits) | tiger, leopard, bear, person, dog, cat, cattle, deer, monkey | Boxes CC BY 4.0, images CC BY 2.0 |
| WCS Camera Traps (LILA BC) | camera-trap tigers, leopards, bears, wild boar, deer, dogs, cattle, many at night/IR | CDLA-Permissive-1.0 |

Add `--oi-train` for many more Open Images photos (downloads a 2.3 GB CSV first).
Camera-trap images are picked first for each class because they look like CCTV.

Known gaps:

* **Sloth bear**: no public box dataset has enough. The model learns "bear" from other
  bears; the app maps it to `sloth_bear`. Replace with pilot footage as soon as possible.
* **Tigers and leopards on camera traps**: only a few hundred in WCS. Pilot footage matters.

### Adding your own footage

Label frames from resort cameras in YOLO format (free tools: Label Studio, CVAT,
Roboflow's free tier) using the class names in `build_dataset.py`. Put them in:

```
my_footage/
  classes.txt          one class name per line, in your label tool's order
  images/<camera>_<time>.jpg
  labels/<camera>_<time>.txt
```

Images with no label file are used as "nothing here" backgrounds, which also reduces
false alarms. Then: `python training/build_dataset.py --extra my_footage ...`.
Images are split by camera, so the validation score reflects a camera the model has
not seen.

## 2. Train

```bash
python training/train.py --data datasets/predatoralert/data.yaml --epochs 60 --device 0
```

On Colab: upload this repository (or `git clone` it), run the two commands above in a
notebook with Runtime > Change runtime type > T4 GPU, then download
`models/predatoralert-v0.pt` (and the `_openvino_model` folder for Intel mini PCs).

The script prints per-class mAP50 on the validation split. Before a pilot, check
recall on **your own night footage**, not just this number.

## Licence

Training starts from Ultralytics `yolo11n.pt`, so the resulting weights are AGPL-3.0.
See the main README's licence note before selling.
