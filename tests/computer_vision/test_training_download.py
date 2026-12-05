import zipfile
from pathlib import Path

import pytest

from computer_vision.training.download import main, unpack_roboflow_zip


def _export_zip(path: Path, extra: dict[str, str] | None = None) -> Path:
    files = {
        "data.yaml": "names: ['Good pill', 'Missing pill']\nnc: 2\n",
        "train/images/a.jpg": "jpg",
        "train/labels/a.txt": "0 0.5 0.5 0.1 0.1\n",
        "valid/images/b.jpg": "jpg",
        "valid/labels/b.txt": "1 0.5 0.5 0.1 0.1\n",
        **(extra or {}),
    }
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


def test_unpack_roboflow_zip_reads_names_and_splits(tmp_path: Path) -> None:
    manifest = unpack_roboflow_zip(_export_zip(tmp_path / "export.zip"), tmp_path / "raw")

    assert manifest["format"] == "yolo"
    assert manifest["names"] == {0: "Good pill", 1: "Missing pill"}
    assert sorted(manifest["splits"]) == ["train", "val"]
    assert (manifest["splits"]["train"]["labels"] / "a.txt").is_file()


def test_unpack_roboflow_zip_refuses_paths_outside_the_folder(tmp_path: Path) -> None:
    archive = _export_zip(tmp_path / "bad.zip", {"../escape.txt": "x"})

    with pytest.raises(SystemExit, match="unsafe path"):
        unpack_roboflow_zip(archive, tmp_path / "raw")
    assert not (tmp_path / "escape.txt").exists()


def test_unpack_roboflow_zip_needs_a_yolo_export(tmp_path: Path) -> None:
    archive = tmp_path / "coco.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("train/_annotations.coco.json", "{}")

    with pytest.raises(SystemExit, match="no data.yaml"):
        unpack_roboflow_zip(archive, tmp_path / "raw")


def test_download_rejects_a_zip_for_an_unknown_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ROBOFLOW_API_KEY", raising=False)  # the selected source is skipped, nothing downloads
    archive = _export_zip(tmp_path / "export.zip")

    with pytest.raises(SystemExit, match="not in sources.yaml"):
        main(["--work", str(tmp_path), "--only", "phms_pill_11_08", "--zip", f"no_such_source={archive}"])
