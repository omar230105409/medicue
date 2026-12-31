"""Print the drawer's alignment markers: writes an A4 PNG sheet with the layout's 4 ArUco markers.

    python -m computer_vision.tools.make_markers --out markers.png
    python -m computer_vision.tools.make_markers --out markers.png --hardware-version drawer-v1 --dpi 600

Print at 100 % ("actual size", no "fit to page"); the PNG carries its DPI so the black squares come out
exactly marker_size_mm wide (from the layout file). Check one with a ruler, then glue each marker in the
drawer corner written under it, upright, with its white border intact. For drawer-v2 the sheet has the two
guard markers instead: glue them on the body's flat shelf beside the drawer, never on the drawer. The output
is not committed: generate it when you need it.
"""

import argparse
import struct
import zlib
from collections.abc import Sequence
from pathlib import Path

import cv2
import numpy as np

from computer_vision.runtime.layouts import DrawerLayout, load_layout

A4_MM = (210.0, 297.0)
MM_PER_INCH = 25.4


def marker_sheet(layout: DrawerLayout, dpi: int = 300) -> np.ndarray:
    """A white A4 page (grayscale) with every marker of the layout, its id and its corner."""
    px_per_mm = dpi / MM_PER_INCH
    page = np.full((round(A4_MM[1] * px_per_mm), round(A4_MM[0] * px_per_mm)), 255, dtype=np.uint8)
    dictionary = cv2.aruco.getPredefinedDictionary(layout.aruco_dictionary_id())
    size = round(layout.marker_size_mm * px_per_mm)
    cell = round(max(layout.marker_size_mm * 2.5, 40.0) * px_per_mm)  # room for the quiet zone and text
    margin = round(20 * px_per_mm)
    font_scale, thickness = dpi / 300, max(1, dpi // 150)
    corners = _corner_names(layout)

    for index, marker_id in enumerate([*(m.id for m in layout.markers), *layout.guard_markers]):
        column, row = index % 2, index // 2
        x = margin + column * (cell + margin) + (cell - size) // 2
        y = margin + row * (cell + margin) + (cell - size) // 2
        page[y : y + size, x : x + size] = cv2.aruco.generateImageMarker(dictionary, marker_id, size)
        # dashed cut line around the marker, leaving a white border of a quarter of its size
        # (guard markers: a sixth, one square of the pattern, because the shelf is only 12 mm wide)
        pad = size // 6 if marker_id in layout.guard_markers else size // 4 + round(2 * px_per_mm)
        _dashed_rect(
            page, (x - pad, y - pad), (x + size + pad, y + size + pad), step=max(4, round(2 * px_per_mm))
        )
        for line, text in enumerate((f"id {marker_id}", corners[marker_id])):
            origin = (x - pad, y + size + pad + round((6 + 5 * line) * px_per_mm))
            cv2.putText(page, text, origin, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 0, thickness)

    footer = (
        f"{layout.hardware_version}: ArUco {layout.aruco_dictionary}, {layout.marker_size_mm:g} mm. "
        "Print at 100 %."
    )
    cv2.putText(
        page, footer, (margin, page.shape[0] - margin), cv2.FONT_HERSHEY_SIMPLEX, font_scale, 0, thickness
    )
    return page


def png_with_dpi(image: np.ndarray, dpi: int) -> bytes:
    """Encode as PNG and add a pHYs chunk so printers know the physical size."""
    ok, encoded = cv2.imencode(".png", image)
    assert ok, "PNG encoding failed"
    data = encoded.tobytes()
    pixels_per_metre = round(dpi / MM_PER_INCH * 1000)
    body = b"pHYs" + struct.pack(">IIB", pixels_per_metre, pixels_per_metre, 1)
    chunk = struct.pack(">I", 9) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    header_end = 8 + 8 + 13 + 4  # signature, IHDR length+type, IHDR data, IHDR crc
    return data[:header_end] + chunk + data[header_end:]


def _corner_names(layout: DrawerLayout) -> dict[int, str]:
    """Marker id -> which drawer corner it belongs in, worked out from its position."""
    names = dict.fromkeys(layout.guard_markers, "shelf beside the drawer")
    for marker in layout.markers:
        vertical = "top" if marker.y + marker.size / 2 < layout.height / 2 else "bottom"
        horizontal = "left" if marker.x + marker.size / 2 < layout.width / 2 else "right"
        names[marker.id] = f"{vertical}-{horizontal} corner"
    return names


def _dashed_rect(
    page: np.ndarray, top_left: tuple[int, int], bottom_right: tuple[int, int], step: int
) -> None:
    (x1, y1), (x2, y2) = top_left, bottom_right
    for x in range(x1, x2, 2 * step):
        cv2.line(page, (x, y1), (min(x + step, x2), y1), 160, 1)
        cv2.line(page, (x, y2), (min(x + step, x2), y2), 160, 1)
    for y in range(y1, y2, 2 * step):
        cv2.line(page, (x1, y), (x1, min(y + step, y2)), 160, 1)
        cv2.line(page, (x2, y), (x2, min(y + step, y2)), 160, 1)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write a printable A4 sheet of the drawer's ArUco markers.")
    parser.add_argument("--out", type=Path, default=Path("markers.png"))
    parser.add_argument("--hardware-version", default="drawer-v1")
    parser.add_argument("--dpi", type=int, default=300)
    args = parser.parse_args(argv)

    layout = load_layout(args.hardware_version)
    args.out.write_bytes(png_with_dpi(marker_sheet(layout, args.dpi), args.dpi))
    print(
        f"wrote {args.out} ({layout.hardware_version}, {layout.marker_size_mm:g} mm markers, {args.dpi} dpi)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
