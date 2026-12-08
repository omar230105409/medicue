"""Write colab_train.ipynb: the whole training run on a free Colab GPU, in order.

    python -m computer_vision.training.make_colab_notebook

The notebook clones this (private) repo with a GitHub token kept in Colab's Secrets as GITHUB_TOKEN, so the
token never appears in a cell or in the output.
"""

import json
from datetime import date
from pathlib import Path

OUT = Path(__file__).with_name("colab_train.ipynb")
REPO = "omar230105409/medicue_backend"
BRANCH = "computer-vision"


def md(text: str) -> dict:
    return {"cell_type": "markdown", "metadata": {}, "source": text.strip("\n").splitlines(keepends=True)}


def code(text: str) -> dict:
    return {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": text.strip("\n").splitlines(keepends=True),
    }


def cells(version: str) -> list[dict]:
    return [
        md("""
# MediCue: train the blister-pocket detector (Colab GPU)

Runs the scripts in `computer_vision/training/` on a free GPU and produces `model.onnx` for the server.

Before running:
1. **Runtime → Change runtime type → T4 GPU**.
2. **Secrets** (key icon, left sidebar) → add `GITHUB_TOKEN` (a classic token with the `repo` scope, 7-day
   expiry) and turn on **Notebook access**. Never paste the token into a cell.

Then **Runtime → Run all**. Training takes about 30-60 minutes; the last cell saves the model to Google Drive
(`MyDrive/medicue-cv-export`) and downloads it.
"""),
        code("""
# 1. Check the GPU
!nvidia-smi -L
import torch
assert torch.cuda.is_available(), "No GPU: Runtime -> Change runtime type -> T4 GPU, then run again"
print("GPU:", torch.cuda.get_device_name(0))
"""),
        code("""
# 2. Packages (Colab already has torch, numpy, opencv, pandas, PyYAML, huggingface_hub)
%pip install -q ultralytics==8.4.221 ImageHash onnx onnxslim onnxruntime
"""),
        code(f"""
# 3. Get the code (private repo) with the token from Colab Secrets; the token is never printed or stored
import os, subprocess
from google.colab import userdata

REPO_DIR = "/content/medicue_backend"
if not os.path.exists(REPO_DIR):
    token = userdata.get("GITHUB_TOKEN")
    url = f"https://x-access-token:{{token}}@github.com/{REPO}.git"
    clone = ["git", "clone", "--depth", "1", "--branch", "{BRANCH}", url, REPO_DIR]
    result = subprocess.run(clone, capture_output=True, text=True)
    del token, url, clone
    if result.returncode != 0:
        raise SystemExit("git clone failed: is GITHUB_TOKEN set, with the repo scope, and not expired?")
    # Forget the token-bearing URL
    plain = "https://github.com/{REPO}.git"
    subprocess.run(["git", "-C", REPO_DIR, "remote", "set-url", "origin", plain], check=True)

os.chdir(REPO_DIR)
os.environ["MEDICUE_CV_WORK"] = "/content/medicue-cv"
!git log --oneline -1
"""),
        code("""
# 4. Download the public datasets (Roboflow ones are skipped without ROBOFLOW_API_KEY)
!python -m computer_vision.training.download
"""),
        code("""
# 5. Merge into our pocket classes, remove duplicates, split by source
!python -m computer_vision.training.merge
import json
with open("/content/medicue-cv/merged/merge_report.json") as fh:
    report = json.load(fh)
print(json.dumps(report, indent=2)[:3000])
"""),
        code("""
# 6. Add drawer-size copies (each strip shrunk into one slot); foil-side photos get 6 copies, others 2
!python -m computer_vision.training.slot_views --copies 2 --back-copies 6
"""),
        code("""
# 7. Train YOLO11n (about 2-3 hours on a T4). The last lines show mAP on the held-out test set.
!python -m computer_vision.training.train --epochs 150 --batch 32
"""),
        code(f"""
# 8. Export to ONNX (+ model card and a smoke test through the server's own read_photo)
!python -m computer_vision.training.export \\
    --weights /content/medicue-cv/runs/pockets/weights/best.pt \\
    --version {version} --metrics "see the test results printed by step 7"
"""),
        code("""
# 9. Save to Google Drive (survives the session) and download
import shutil
from google.colab import drive, files

drive.mount("/content/drive")
dest = "/content/drive/MyDrive/medicue-cv-export"
os.makedirs(dest, exist_ok=True)
for path in ["/content/medicue-cv/export/model.onnx", "/content/medicue-cv/export/model_card.md",
             "/content/medicue-cv/runs/pockets/weights/best.pt"]:
    shutil.copy(path, dest)
print("Saved to", dest)
files.download("/content/medicue-cv/export/model.onnx")
files.download("/content/medicue-cv/export/model_card.md")
"""),
    ]


def main() -> None:
    version = f"pockets-yolo11n-{date.today().isoformat()}"
    notebook = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "accelerator": "GPU",
            "colab": {"gpuType": "T4", "provenance": []},
            "kernelspec": {"display_name": "Python 3", "name": "python3"},
            "language_info": {"name": "python"},
        },
        "cells": cells(version),
    }
    OUT.write_text(json.dumps(notebook, indent=1), encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
