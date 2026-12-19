"""A no-training baseline counter built from plain OpenCV steps.

It expects what drawer-v1 gives it: the aligned drawer image (about 6 px per mm), a dark matte floor and
light-coloured blister strips lying bubbles-up. Per strip:

1. strips = bright regions on the dark floor (Otsu threshold, at least MIN_STRIP_GRAY);
2. full pocket = a blob clearly brighter than the strip's plastic (a light pill seen through the bubble);
3. empty pocket = a dark hole inside the strip (the pushed-through foil shows the floor underneath);
4. if the pockets found explain too little of the strip's area (a strip lying foil-up, dark pills, glare)
   every score in that strip is lowered, so the backend asks the patient instead of trusting the count.

Limits (see computer_vision/README.md): it never reports *_back pockets, so a strip lying foil-up is not
counted correctly; dark or transparent pills, glare and strips touching each other also confuse it. The
trained ONNX detector is the real solution; this baseline keeps the pipeline working until it exists.
"""

import cv2
import numpy as np

from computer_vision.runtime.types import Pocket

MIN_STRIP_GRAY = 90  # never treat anything darker than this as part of a strip
MIN_STRIP_AREA = 2500  # px, about one pocket plus its margin
MIN_POCKET_AREA = 250  # px, about 18 px across
MAX_POCKET_AREA = 12000  # px, about 120 px across
MIN_COVERAGE = 0.15  # pockets normally cover 25-40 % of a strip; less means we missed some


class OpenCvCounter:
    """Finds full_front / empty_front pockets with thresholds and contours; see the module docstring."""

    version = "opencv-baseline-1"

    def find_pockets(self, crop: np.ndarray) -> list[Pocket]:
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
        gray = cv2.GaussianBlur(gray, (5, 5), 0)
        otsu, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        _, mask = cv2.threshold(gray, max(otsu, MIN_STRIP_GRAY), 255, cv2.THRESH_BINARY)
        contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        pockets: list[Pocket] = []
        if hierarchy is None:
            return pockets
        for index, contour in enumerate(contours):
            if hierarchy[0][index][3] != -1 or cv2.contourArea(contour) < MIN_STRIP_AREA:
                continue  # a hole (handled with its strip) or a speck
            holes = [contours[i] for i in range(len(contours)) if hierarchy[0][i][3] == index]
            pockets.extend(_strip_pockets(gray, mask, contour, holes))
        return pockets


def _strip_pockets(gray: np.ndarray, mask: np.ndarray, outline: np.ndarray, holes: list) -> list[Pocket]:
    """Pockets of one strip: bright pills on the plastic and dark holes in it."""
    filled = np.zeros_like(mask)
    cv2.drawContours(filled, [outline], -1, 255, -1)
    level = float(np.median(gray[(filled > 0) & (mask > 0)]))
    found: list[tuple[str, float, tuple[float, float, float, float]]] = []

    # Full pockets: blobs well above the plastic's brightness. Opening removes thin bright bubble rims.
    bright = ((gray > level + max(15.0, 0.15 * level)) & (filled > 0)).astype(np.uint8) * 255
    bright = cv2.morphologyEx(bright, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    blobs, _ = cv2.findContours(bright, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for blob in blobs:
        shape = _shape_score(blob)
        if shape is None:
            continue
        x, y, w, h = cv2.boundingRect(blob)
        contrast = _mean_inside(gray, blob) - level
        found.append(("full_front", shape * min(1.0, contrast / 40.0), (x, y, x + w, y + h)))

    # Empty pockets: dark holes inside the strip outline.
    for hole in holes:
        shape = _shape_score(hole)
        contrast = level - _mean_inside(gray, hole)
        if shape is None or contrast < 50:
            continue
        x, y, w, h = cv2.boundingRect(hole)
        found.append(("empty_front", shape * min(1.0, contrast / 80.0), (x, y, x + w, y + h)))

    strip_area = float(np.count_nonzero(filled))
    covered = sum((b[2] - b[0]) * (b[3] - b[1]) for _, _, b in found)
    penalty = min(1.0, covered / strip_area / MIN_COVERAGE)
    return [
        Pocket(cls=cls, score=round((0.35 + 0.64 * quality) * penalty, 3), box=tuple(float(v) for v in box))
        for cls, quality, box in found
    ]


def _shape_score(contour: np.ndarray) -> float | None:
    """0..1 for how pocket-like a blob is (size, solidity, elongation); None if it can't be a pocket."""
    area = cv2.contourArea(contour)
    if not MIN_POCKET_AREA <= area <= MAX_POCKET_AREA:
        return None
    (_, _), (w, h), _ = cv2.minAreaRect(contour)
    if max(w, h) > 3.2 * max(1.0, min(w, h)):
        return None
    solidity = area / max(1.0, cv2.contourArea(cv2.convexHull(contour)))
    if solidity < 0.6:
        return None
    return min(1.0, (solidity - 0.6) / 0.3)


def _mean_inside(gray: np.ndarray, contour: np.ndarray) -> float:
    region = np.zeros_like(gray)
    cv2.drawContours(region, [contour], -1, 255, -1)
    return float(cv2.mean(gray, mask=region)[0])
