import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from computer_vision.runtime import layouts
from computer_vision.runtime.layouts import LayoutError, Marker, SlotRect, available_layouts, load_layout


@pytest.fixture
def layout_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """An empty layouts folder (the real one is restored afterwards)."""
    monkeypatch.setattr(layouts, "LAYOUTS_DIR", tmp_path)
    load_layout.cache_clear()
    yield tmp_path
    load_layout.cache_clear()


def good_layout() -> dict:
    return json.loads(
        (Path(layouts.__file__).parent / "layouts" / "drawer-v1.json").read_text(encoding="utf-8")
    )


def write(folder: Path, name: str, data: dict) -> None:
    (folder / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")


def test_drawer_v1_layout() -> None:
    layout = load_layout("drawer-v1")
    assert (layout.width, layout.height) == (1000, 640)
    assert layout.aruco_dictionary == "DICT_4X4_50"
    assert sorted(m.id for m in layout.markers) == [0, 1, 2, 3]
    assert [s.slot_number for s in layout.slots] == [1, 2, 3, 4]
    assert layout.min_markers == 3
    assert layout.marker(2) is not None and layout.marker(9) is None
    assert "drawer-v1" in available_layouts()
    assert load_layout("drawer-v1") is layout  # cached


def test_slots_do_not_overlap_markers_or_each_other() -> None:
    layout = load_layout("drawer-v1")
    rects = [
        *layout.slots,
        *(SlotRect(0, int(m.x), int(m.y), int(m.size), int(m.size)) for m in layout.markers),
    ]
    for i, a in enumerate(rects):
        for b in rects[i + 1 :]:
            assert a.x + a.w <= b.x or b.x + b.w <= a.x or a.y + a.h <= b.y or b.y + b.h <= a.y


def test_marker_corners_are_in_aruco_order() -> None:
    assert Marker(id=0, x=10, y=20, size=5).corners() == [(10, 20), (15, 20), (15, 25), (10, 25)]


def test_slot_contains_is_half_open() -> None:
    slot = SlotRect(1, 10, 10, 5, 5)
    assert slot.contains(10, 10) and slot.contains(14.9, 14.9)
    assert not slot.contains(15, 12) and not slot.contains(9.9, 12)


@pytest.mark.parametrize("version", ["drawer-v9", "DRAWER-V1", "../drawer-v1", "drawer v1", "", None, 1])
def test_unknown_or_invalid_hardware_version_raises(version) -> None:
    with pytest.raises(LayoutError):
        load_layout(version)


def test_unknown_version_lists_known_ones() -> None:
    with pytest.raises(LayoutError, match="known: .*drawer-v1"):
        load_layout("drawer-v0")


def test_missing_key_is_reported(layout_dir: Path) -> None:
    data = good_layout()
    del data["slots"]
    write(layout_dir, "drawer-v1", data)
    with pytest.raises(LayoutError, match="broken layout file drawer-v1.json"):
        load_layout("drawer-v1")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d.update(hardware_version="other"), "does not match the file name"),
        (lambda d: d.update(aruco_dictionary="DICT_NOPE"), "unknown ArUco dictionary"),
        (lambda d: d["markers"][1].update(id=0), "duplicate marker ids"),
        (lambda d: d.update(min_markers=2), "min_markers"),
        (lambda d: d.update(min_markers=5), "min_markers"),
        (lambda d: d["slots"][0].update(slot_number=7), "slot numbers"),
        (lambda d: d.update(slots=[]), "slot numbers"),
        (lambda d: d["slots"][3].update(w=400), "outside the canonical image"),
        (lambda d: d["markers"][0].update(x=-5), "outside the canonical image"),
        (lambda d: d["slots"][0].update(h=0), "outside the canonical image"),
    ],
)
def test_layout_mistakes_are_caught(layout_dir: Path, change, message: str) -> None:
    data = good_layout()
    change(data)
    write(layout_dir, "drawer-v1", data)
    with pytest.raises(LayoutError, match=message):
        load_layout("drawer-v1")
