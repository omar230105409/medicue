"""Download the public datasets listed in sources.yaml into <work>/raw/<name>/.

    python -m computer_vision.training.download                    # every source with use: true
    python -m computer_vision.training.download --only rf100vl_pill medical_pills

Roboflow sources need a free Roboflow account: put the API key in the ROBOFLOW_API_KEY environment
variable (Colab: the "Secrets" panel). Never write the key into a file or notebook cell. Without a key the
Roboflow sources are skipped. Each source folder gets a source.json that merge.py reads.

Without a key, export the version as YOLO on Roboflow Universe (or with the Roboflow connector), download the
zip, and pass it: --zip blister_pack_aug2023=/path/to/export.zip
"""

import argparse
import os
import shutil
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import yaml

from computer_vision.training.common import DEFAULT_WORK, load_sources, write_manifest

SPLIT_NAMES = {"train": "train", "valid": "val", "val": "val", "test": "test"}


def download_huggingface(source: dict[str, Any], folder: Path) -> dict[str, Any]:
    """RF100-VL from the Hugging Face mirror: one tar with COCO json per split."""
    from huggingface_hub import hf_hub_download

    spec = source["download"]
    archive = Path(
        hf_hub_download(
            repo_id=spec["repo_id"], filename=spec["filename"], repo_type="dataset", local_dir=folder
        )
    )
    with tarfile.open(archive) as tar:
        tar.extractall(folder / "extracted", filter="data")
    splits = {}
    for annotations in sorted((folder / "extracted").rglob("_annotations.coco.json")):
        split = SPLIT_NAMES.get(annotations.parent.name)
        if split:
            splits[split] = {"images": annotations.parent, "annotations": annotations}
    if not splits:
        raise SystemExit(f"{archive.name}: no _annotations.coco.json found")
    return {"format": "coco", "splits": splits}


def download_ultralytics(source: dict[str, Any], folder: Path) -> dict[str, Any]:
    """An Ultralytics dataset yaml (e.g. medical-pills.yaml), downloaded into Ultralytics' datasets dir."""
    from ultralytics.data.utils import check_det_dataset

    info = check_det_dataset(source["download"]["yaml"], autodownload=True)
    splits = {}
    for split in ("train", "val", "test"):
        images = info.get(split)
        if images:
            images = Path(images)
            splits[split] = {"images": images, "labels": Path(str(images).replace("images", "labels"))}
    return {"format": "yolo", "names": {int(k): v for k, v in info["names"].items()}, "splits": splits}


def download_roboflow(source: dict[str, Any], folder: Path, api_key: str) -> dict[str, Any]:
    """A Roboflow Universe project version exported as YOLO txt (polygons for segmentation projects)."""
    from roboflow import Roboflow

    spec = source["download"]
    project = Roboflow(api_key=api_key).workspace(spec["workspace"]).project(spec["project"])
    dataset = project.version(int(spec["version"])).download(
        spec["format"], location=str(folder), overwrite=True
    )
    return roboflow_manifest(Path(dataset.location))


def unpack_roboflow_zip(archive: Path, folder: Path) -> dict[str, Any]:
    """A Roboflow export zip downloaded by hand (or by the Roboflow connector): no API key needed."""
    target = folder / "export"
    if target.exists():
        shutil.rmtree(target)
    with zipfile.ZipFile(archive) as zf:
        for member in zf.namelist():  # refuse paths that would land outside the folder
            if member.startswith(("/", "\\")) or ".." in Path(member).parts:
                raise SystemExit(f"{archive.name}: unsafe path {member!r}")
        zf.extractall(target)
    data_yaml = next(target.rglob("data.yaml"), None)
    if data_yaml is None:
        raise SystemExit(f"{archive.name}: no data.yaml (export it as YOLO)")
    return roboflow_manifest(data_yaml.parent)


def roboflow_manifest(root: Path) -> dict[str, Any]:
    names = yaml.safe_load((root / "data.yaml").read_text(encoding="utf-8"))["names"]
    if isinstance(names, list):
        names = dict(enumerate(names))
    splits = {}
    for folder_name, split in SPLIT_NAMES.items():
        if (root / folder_name / "images").is_dir():
            splits[split] = {"images": root / folder_name / "images", "labels": root / folder_name / "labels"}
    return {"format": "yolo", "names": {int(k): v for k, v in names.items()}, "splits": splits}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download the training datasets listed in sources.yaml.")
    parser.add_argument(
        "--work", type=Path, default=DEFAULT_WORK, help="working folder (default %(default)s)"
    )
    parser.add_argument("--only", nargs="*", help="source names to download (default: all with use: true)")
    parser.add_argument(
        "--zip",
        nargs="*",
        default=[],
        metavar="NAME=PATH",
        help="use a Roboflow export zip for that source instead of downloading it with an API key",
    )
    args = parser.parse_args(argv)

    zips = dict(item.split("=", 1) for item in args.zip)
    api_key = os.environ.get("ROBOFLOW_API_KEY", "").strip()
    for source in load_sources(only=args.only):
        folder = args.work / "raw" / source["name"]
        folder.mkdir(parents=True, exist_ok=True)
        kind = source["download"]["kind"]
        print(f"== {source['name']} ({kind}, {source['licence']})")
        if source["name"] in zips:
            manifest = unpack_roboflow_zip(Path(zips.pop(source["name"])), folder)
        elif kind == "huggingface":
            manifest = download_huggingface(source, folder)
        elif kind == "ultralytics":
            manifest = download_ultralytics(source, folder)
        elif kind == "roboflow":
            if not api_key:
                print("   skipped: set ROBOFLOW_API_KEY to download Roboflow Universe datasets")
                continue
            manifest = download_roboflow(source, folder, api_key)
        else:
            raise SystemExit(f"unknown download kind {kind!r}")
        manifest["name"] = source["name"]
        write_manifest(folder, manifest)
        print(f"   ok: splits {sorted(manifest['splits'])}")
    if zips:
        raise SystemExit(f"--zip names not in sources.yaml (or not selected): {sorted(zips)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
