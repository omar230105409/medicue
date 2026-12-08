"""Merge the downloaded datasets into one YOLO dataset with our 4 pocket classes.

    python -m computer_vision.training.merge                # reads <work>/raw, writes <work>/merged

What it does:
1. reads every source's labels (COCO json or YOLO txt; segmentation polygons become boxes);
2. renames classes with the mapping in sources.yaml and drops classes mapped to null; images left with
   no box are dropped (their pockets would otherwise be learned as background);
3. keeps every copy of one original photo in one split ("group_by: roboflow_source": Roboflow exports name
   augmented copies <photo>_jpg.rf.<hash>.jpg and may put copies of one photo in different splits): the
   group goes to its earliest split (test, then val, then train); train keeps all copies, val and test one;
4. removes near-identical images of DIFFERENT originals with a perceptual hash (also across sources),
   keeping the copy in the test set so no test photo leaks into training. Two photos of one grouped source
   are not compared: its file names already say which are copies, and a fixed camera box makes different
   strips hash alike (RF100-VL: 721 of its photos were wrongly dropped);
5. splits by source: "test" sources become the held-out test set, "keep" sources keep their own split,
   "train" sources give --val-share of their images to val;
6. writes images/, labels/, data.yaml and merge_report.json.
"""

import argparse
import hashlib
import json
import re
import shutil
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import imagehash
import numpy as np
from PIL import Image

from computer_vision.training.common import CLASSES, DEFAULT_WORK, IMAGE_SUFFIXES, load_sources, read_manifest

# near-duplicates of different photos: the copy in the earliest split is kept
SPLIT_ORDER = {"test": 0, "val": 1, "train": 2}
# copies of one photo: train wins, so the scarce foil-side data is kept
GROUP_ORDER = {"train": 0, "val": 1, "test": 2}
# a copy the dataset's author made: <photo>_<n>_<augmentation>, e.g. _3_V_and_H_flip, _13_change_brightness_1
AUTHOR_COPY = re.compile(r"_\d+_[A-Za-z][A-Za-z_]*?(_\d+)?$")


@dataclass
class Sample:
    source: str
    split: str
    image: Path
    boxes: list[tuple[int, float, float, float, float]]  # class index, cx, cy, w, h (0..1)
    group: str = ""  # the original photo this image was made from (all its copies share it)
    grouped: bool = False  # the source names its copies (group_by), so the hash check skips its own photos


def read_coco(split: dict[str, Any]) -> Iterator[tuple[Path, list[tuple[str, float, float, float, float]]]]:
    """(image, [(class name, x1, y1, x2, y2) in 0..1]) for a COCO json split."""
    data = json.loads(Path(split["annotations"]).read_text(encoding="utf-8"))
    names = {c["id"]: c["name"] for c in data["categories"]}
    boxes: dict[int, list] = defaultdict(list)
    for ann in data["annotations"]:
        boxes[ann["image_id"]].append(ann)
    for image in data["images"]:
        w, h = float(image["width"]), float(image["height"])
        found = []
        for ann in boxes[image["id"]]:
            x, y, bw, bh = ann["bbox"]
            found.append((names[ann["category_id"]], x / w, y / h, (x + bw) / w, (y + bh) / h))
        yield Path(split["images"]) / image["file_name"], found


def read_yolo(
    split: dict[str, Any], names: dict[int, str]
) -> Iterator[tuple[Path, list[tuple[str, float, float, float, float]]]]:
    """(image, [(class name, x1, y1, x2, y2) in 0..1]) for a YOLO txt split (boxes or polygons)."""
    labels_dir = Path(split["labels"])
    for image in sorted(Path(split["images"]).iterdir()):
        if image.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        label_file = labels_dir / f"{image.stem}.txt"
        found = []
        lines = label_file.read_text(encoding="utf-8").splitlines() if label_file.is_file() else []
        for line in lines:
            parts = line.split()
            if len(parts) < 5:
                continue
            cls, values = int(float(parts[0])), [float(v) for v in parts[1:]]
            if len(values) == 4:
                cx, cy, bw, bh = values
                found.append((names[cls], cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2))
            else:  # polygon x1 y1 x2 y2 ...
                xs, ys = values[0::2], values[1::2]
                found.append((names[cls], min(xs), min(ys), max(xs), max(ys)))
        yield image, found


def load_source(source: dict[str, Any], raw: Path, val_share: float, stats: Counter) -> list[Sample]:
    """All samples of one source with our class indices and final split."""
    manifest = read_manifest(raw / source["name"])
    mapping = {str(k).lower(): v for k, v in source["classes"].items()}
    samples = []
    for split_name, split in manifest["splits"].items():
        if manifest["format"] == "coco":
            items = read_coco(split)
        else:
            items = read_yolo(split, {int(k): v for k, v in manifest["names"].items()})
        for image, found in items:
            boxes = []
            for name, x1, y1, x2, y2 in found:
                target = mapping.get(name.lower(), "unknown")
                if target == "unknown":
                    stats[f"{source['name']}: unmapped class {name!r}"] += 1
                if target not in CLASSES:
                    continue
                x1, y1, x2, y2 = (min(1.0, max(0.0, v)) for v in (x1, y1, x2, y2))
                if x2 - x1 < 0.002 or y2 - y1 < 0.002:
                    continue
                boxes.append((CLASSES.index(target), (x1 + x2) / 2, (y1 + y2) / 2, x2 - x1, y2 - y1))
            if not boxes:
                stats[f"{source['name']}: images without usable boxes"] += 1
                continue
            split = _final_split(source, split_name, image, val_share)
            grouped = bool(source.get("group_by"))
            samples.append(Sample(source["name"], split, image, boxes, group_key(source, image), grouped))
    return samples


def group_key(source: dict[str, Any], image: Path) -> str:
    """Which original photo an image comes from. Roboflow names augmented copies <photo>_jpg.rf.<hash>.jpg;
    some authors also made their own copies before uploading, e.g. test-15_8_random_scaling (RF100-VL)."""
    name = image.name
    if source.get("group_by") == "roboflow_source":
        for marker in ("_jpg.rf.", "_jpeg.rf.", "_png.rf."):
            if marker in name:
                name = name.split(marker)[0]
                break
        name = AUTHOR_COPY.sub("", name)
    return f"{source['name']}/{name}"


def keep_groups_together(samples: list[Sample], stats: Counter) -> list[Sample]:
    """Move every copy of an original photo into one split: train if any copy is there, else val, else test.
    Train keeps all copies (augmented views help training); val and test keep one copy per original, so scores
    aren't inflated by near-copies and no val or test photo has a copy in training."""
    groups: dict[str, list[Sample]] = defaultdict(list)
    for sample in samples:
        groups[sample.group].append(sample)
    kept = []
    for members in groups.values():
        split = min((m.split for m in members), key=GROUP_ORDER.__getitem__)
        moved = [m for m in members if m.split != split]
        if moved:
            stats[f"{members[0].source}: copies moved to {split} with their original"] += len(moved)
        for m in members:
            m.split = split
        if split == "train":
            kept.extend(members)
        else:
            kept.append(members[0])
            if len(members) > 1:
                stats[f"{members[0].source}: extra copies dropped from {split}"] += len(members) - 1
    return kept


def _final_split(source: dict[str, Any], split_name: str, image: Path, val_share: float) -> str:
    if source["split"] == "test":
        return "test"
    if source["split"] == "keep":
        return split_name
    # stable pseudo-random choice so re-running the merge gives the same split
    bucket = int(hashlib.sha1(f"{source['name']}/{image.name}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return "val" if bucket < val_share else "train"


def drop_duplicates(samples: list[Sample], max_distance: int, stats: Counter) -> list[Sample]:
    """Remove near-identical images of different originals (perceptual hash distance <= max_distance), test
    copies win. Copies of the same original (same group) are kept: keep_groups_together already placed them.
    Two photos of the same grouped source are never compared (see step 4 in the module docstring)."""
    kept: list[Sample] = []
    hashes: list[int] = []
    groups: list[str] = []
    sources: list[str] = []
    for sample in sorted(samples, key=lambda s: SPLIT_ORDER[s.split]):
        with Image.open(sample.image) as img:
            value = int(str(imagehash.phash(img)), 16)
        if hashes:
            distances = np.bitwise_count(np.array(hashes, dtype=np.uint64) ^ np.uint64(value))
            other = np.array(
                [
                    g != sample.group and not (sample.grouped and src == sample.source)
                    for g, src in zip(groups, sources, strict=True)
                ]
            )
            if bool(np.any((distances <= max_distance) & other)):
                stats[f"{sample.source}: duplicates removed"] += 1
                continue
        hashes.append(value)
        groups.append(sample.group)
        sources.append(sample.source)
        kept.append(sample)
    return kept


def write_dataset(samples: list[Sample], out: Path) -> None:
    if out.exists():
        shutil.rmtree(out)
    for sample in samples:
        stem = f"{sample.source}__{sample.image.stem}"
        image_dir, label_dir = out / "images" / sample.split, out / "labels" / sample.split
        image_dir.mkdir(parents=True, exist_ok=True)
        label_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sample.image, image_dir / f"{stem}{sample.image.suffix.lower()}")
        lines = [f"{c} {cx:.6f} {cy:.6f} {w:.6f} {h:.6f}" for c, cx, cy, w, h in sample.boxes]
        (label_dir / f"{stem}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    names = "\n".join(f"  {i}: {name}" for i, name in enumerate(CLASSES))
    (out / "data.yaml").write_text(
        f"path: {out.as_posix()}\ntrain: images/train\nval: images/val\ntest: images/test\nnames:\n{names}\n",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Merge the downloaded datasets into one YOLO dataset.")
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK)
    parser.add_argument("--only", nargs="*", help="source names to merge (default: all with use: true)")
    parser.add_argument("--val-share", type=float, default=0.15)
    parser.add_argument("--max-hash-distance", type=int, default=4, help="phash bits; 0 = exact copies only")
    args = parser.parse_args(argv)

    stats: Counter = Counter()
    samples: list[Sample] = []
    for source in load_sources(only=args.only):
        if not (args.work / "raw" / source["name"] / "source.json").is_file():
            print(f"skipping {source['name']}: not downloaded")
            continue
        samples.extend(load_source(source, args.work / "raw", args.val_share, stats))
    samples = keep_groups_together(samples, stats)
    samples = drop_duplicates(samples, args.max_hash_distance, stats)
    if not any(s.split == "test" for s in samples) or not any(s.split == "val" for s in samples):
        raise SystemExit("the merged dataset needs a val and a test split: check sources.yaml")

    out = args.work / "merged"
    write_dataset(samples, out)
    report: dict[str, Any] = {"notes": dict(stats), "splits": {}}
    for split in ("train", "val", "test"):
        part = [s for s in samples if s.split == split]
        boxes = Counter(CLASSES[b[0]] for s in part for b in s.boxes)
        report["splits"][split] = {
            "images": len(part),
            "boxes": dict(boxes),
            "sources": dict(Counter(s.source for s in part)),
        }
    (out / "merge_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"wrote {out / 'data.yaml'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
