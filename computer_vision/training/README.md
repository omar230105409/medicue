# Training the pocket detector (Google Colab or Kaggle)

This folder turns free public blister-pack datasets into `model.onnx` for the server. It runs on a free
GPU notebook (Colab T4 or Kaggle P100/T4), never in CI, and the server never imports it.

| File | What it does |
|---|---|
| `sources.yaml` | every dataset: URL, licence, download, class mapping to our 4 classes, attribution |
| `download.py` | downloads the datasets into `<work>/raw/` |
| `merge.py` | remaps classes, keeps copies of one photo in one split, removes near-duplicates, writes `<work>/merged/` |
| `slot_views.py` | adds drawer-size copies of train/val photos (strip shrunk into one slot); foil-side photos get more |
| `train.py` | trains YOLO11n (640 px, strong augmentation), then scores the held-out test set |
| `export.py` | ONNX export + `medicue_version` metadata + `model_card.md` + a smoke test with the server code |
| `evaluate.py` | count accuracy per slot on real bottle photos, through `read_photo` (the server's code) |
| `requirements-training.txt` | packages for the notebook only |

`<work>` is `~/medicue-cv` by default (outside the git checkout); change it with `--work` or the
`MEDICUE_CV_WORK` environment variable.

## Step by step (Colab)

1. **Runtime -> Change runtime type -> T4 GPU.**
2. Get the code and the packages:

   ```python
   !git clone https://github.com/omar230105409/medicue_backend.git /content/gradProject  # private repo? clone with a GitHub token
   %cd /content/gradProject
   !git checkout computer-vision  # or main once merged
   !pip install -q -r computer_vision/training/requirements-training.txt
   ```

3. Roboflow key (free account at roboflow.com -> Settings -> API keys). In Colab open the key icon
   ("Secrets"), add `ROBOFLOW_API_KEY`, allow notebook access, then:

   ```python
   import os
   from google.colab import userdata
   os.environ["ROBOFLOW_API_KEY"] = userdata.get("ROBOFLOW_API_KEY")
   ```

   Never paste the key into a cell or commit it. Without a key the Roboflow datasets are skipped.

   No key? Export each Roboflow version as YOLO (on its Universe page, or with the Roboflow connector),
   download the zips and pass them: `python -m computer_vision.training.download --zip
   phms_pill_11_08=phms.zip can_handling=can.zip`.

   Before switching a new dataset on, draw its labels on a few photos. Several Universe sets label only
   defective pockets (their full pills would be learned as background), or show strips both ways up with
   classes that don't say which side; `sources.yaml` lists the ones checked and why they are off.
4. Keep the data on Google Drive so a disconnect doesn't lose it (optional):

   ```python
   from google.colab import drive
   drive.mount("/content/drive")
   os.environ["MEDICUE_CV_WORK"] = "/content/drive/MyDrive/medicue-cv"
   ```

5. Download, merge, look at the report:

   ```python
   !python -m computer_vision.training.download
   !python -m computer_vision.training.merge
   ```

   `merge_report.json` lists images and boxes per split and class, duplicates removed and unmapped
   classes. Open a few images per source (and check the medical-pills note in `sources.yaml`).
   RF100-VL was shot in one fixed camera box, so a perceptual hash finds its different strips "alike":
   `group_by: roboflow_source` tells the merge to use the file names instead (copies of one photo share a
   name), and its photos are not hash-compared with each other.
6. Add drawer-size copies, then train (about 2-3 h on a T4 for 150 epochs; `--epochs 30` for a first try):

   ```python
   !python -m computer_vision.training.slot_views --copies 2 --back-copies 6
   !python -m computer_vision.training.train --epochs 150 --batch 32
   ```

   The last lines print mAP on the held-out test set (a dataset the model never saw).

   To improve a model you already have (new data, same 4 classes), fine-tune it instead: about 1 h on a T4.
   `--cache disk` keeps the decoded images, so Colab's 2 CPUs don't slow every epoch down:

   ```python
   !python -m computer_vision.training.train --weights best.pt --epochs 60 --cache disk
   ```

   Free Colab can take the GPU back in the middle of a run. Keep copies of `runs/pockets/weights/last.pt`
   and `best.pt` (and `results.csv`) as it trains (or work on Drive, step 4). On a new runtime, rebuild
   the dataset at the same path (steps 5-6 give the same files), put the three files back in
   `runs/pockets/`, then carry on from the last epoch:

   ```python
   !python -m computer_vision.training.train --resume $MEDICUE_CV_WORK/runs/pockets/weights/last.pt
   ```
7. Export and smoke-test:

   ```python
   !python -m computer_vision.training.export \
       --weights $MEDICUE_CV_WORK/runs/pockets/weights/best.pt \
       --version pockets-yolo11n-2026-12-01 --metrics "test mAP50 0.xx, mAP50-95 0.xx"
   ```

   Download `export/model.onnx` and `export/model_card.md`.
8. Measure what matters, the count per slot, on real drawer photos (see below), then deploy
   (computer_vision/README.md, "Deploying a model").

Kaggle works the same: add the Roboflow key under **Add-ons -> Secrets** and read it with
`kaggle_secrets.UserSecretsClient().get_secret("ROBOFLOW_API_KEY")`; use `/kaggle/working/medicue-cv` as work.

## Classes and the upside-down rule

The detector has 4 classes: `full_front`, `empty_front`, `full_back`, `empty_back` (`*_back` = the strip
lies foil-up). The server adds `full_front + full_back` for pills_left, so flipping a strip never changes
the count. Only RF100-VL has foil-side labels, so it keeps its own split and always stays in training.
The other datasets are assumed to show strips bubbles-up (`side: front` in `sources.yaml`).

## How the split works

- `split: test` sources (now: Blister Pills Segmentation) are only used for the test score.
- `split: keep` sources (RF100-VL) keep their own train/valid/test.
- `split: train` sources give 15 % of their images to val (`--val-share`).
- Near-identical images (perceptual hash distance <= 4) are removed; the test copy is the one kept.

## Measuring count accuracy (evaluate.py)

Take photos with the real bottle (drawer shut, 4 slots, mix of full/empty/foil-up strips) and write
`truth.csv`:

```
photo,slot_number,pills_left
drawer_001.jpg,1,8
drawer_001.jpg,2,0
```

```
python -m computer_vision.training.evaluate --photos bottle_photos/ --truth truth.csv --counter onnx --model model.onnx
```

It prints photos aligned, slots readable (confidence >= 0.80, like the backend), accuracy and mean error
on readable slots, and "confident_but_wrong" (the number that must stay near 0). Without `--truth` it
uses synthetic photos made by `python -m computer_vision.tools.synthetic --out samples/`.

## Licences

See `sources.yaml` and computer_vision/README.md. In short: RF100-VL is MIT; the Roboflow Universe sets
are CC BY 4.0 (attribution required in the report and model card; `export.py` copies it into the card);
Ultralytics, yolo11n.pt and medical-pills are AGPL-3.0.
