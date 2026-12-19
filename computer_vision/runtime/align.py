"""Find the drawer in a photo with the ArUco markers in its corners and warp it to the canonical layout.

The markers are fixed to the drawer, so this also corrects a drawer that sits a few mm off, a slightly
tilted camera and small rotations. With fewer than layout.min_markers markers we refuse to guess.
"""

from dataclasses import dataclass

import cv2
import numpy as np

from computer_vision.runtime.layouts import DrawerLayout

# After the fit a marker corner may land at most this many canonical pixels (~1 mm) from where the layout
# says it should be. Clean photos fit within 0.5 px; a marker glued 15 mm off misses by about 9 px. A lens
# with strong barrel distortion also misses: undistort first or raise this after measuring real photos.
MAX_CORNER_ERROR_PX = 6.0


@dataclass(frozen=True)
class Alignment:
    """Result of align_drawer: the warped image (layout.width x layout.height) or the reason it failed."""

    image: np.ndarray | None
    markers_found: tuple[int, ...]
    error: str | None = None
    homography: np.ndarray | None = None  # photo pixels -> canonical pixels, when aligned

    @property
    def ok(self) -> bool:
        return self.image is not None


def detect_markers(image: np.ndarray, layout: DrawerLayout) -> dict[int, np.ndarray]:
    """Marker id -> its 4 corners (4x2 float32, image pixels) for the layout's markers seen exactly once."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    dictionary = cv2.aruco.getPredefinedDictionary(layout.aruco_dictionary_id())
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    corners, ids, _ = cv2.aruco.ArucoDetector(dictionary, params).detectMarkers(gray)
    if ids is None:
        return {}
    seen: dict[int, list[np.ndarray]] = {}
    for marker_id, marker_corners in zip(ids.flatten().tolist(), corners, strict=True):
        if layout.marker(marker_id) is not None:
            seen.setdefault(marker_id, []).append(marker_corners.reshape(4, 2).astype(np.float32))
    # A marker id seen twice (a reflection, a stray printout) is ambiguous: ignore it.
    return {marker_id: found[0] for marker_id, found in seen.items() if len(found) == 1}


def align_drawer(image: np.ndarray, layout: DrawerLayout) -> Alignment:
    """Warp the photo so the drawer matches the canonical layout, or explain why that isn't possible."""
    found = detect_markers(image, layout)
    ids = tuple(sorted(found))
    if not found:
        return Alignment(None, ids, "no alignment markers found")
    if len(found) < layout.min_markers:
        return Alignment(
            None,
            ids,
            f"only {len(found)} of {len(layout.markers)} alignment markers found (need {layout.min_markers})",
        )

    src = np.concatenate([found[i] for i in ids])
    dst = np.array([corner for i in ids for corner in layout.marker(i).corners()], dtype=np.float32)
    homography, _ = cv2.findHomography(src, dst, 0)
    if homography is None or not np.all(np.isfinite(homography)):
        return Alignment(None, ids, "alignment markers don't fit the drawer layout")

    projected = cv2.perspectiveTransform(src.reshape(-1, 1, 2), homography).reshape(-1, 2)
    worst = float(np.max(np.linalg.norm(projected - dst, axis=1)))
    if worst > MAX_CORNER_ERROR_PX:
        return Alignment(None, ids, f"alignment markers don't fit the drawer layout (off by {worst:.0f} px)")

    warped = cv2.warpPerspective(
        image, homography, (layout.width, layout.height), flags=cv2.INTER_LINEAR, borderValue=(0, 0, 0)
    )
    return Alignment(warped, ids, homography=homography)
