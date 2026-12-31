"""Find the slots in a drawer photo and warp the photo to the canonical layout. Two ways:

* Marked slot positions (align_by_positions), for the printed drawer (drawer-v2). Its walls are 2 mm thick,
  so markers don't fit, but the camera is fixed in the bottle: the owner marks once, on a test photo, where
  the walls between the slots are. The marks are on the top RIM of the walls. That is the only height at
  which they separate the slots exactly: the slots are 28 mm deep, and whatever the camera sees through a
  slot's opening is in that slot, however high the strip lies and wherever the camera is. Each slot is
  warped on its own, so the curved picture of a wide-angle lens is followed piece by piece. Up to two guard
  markers on the body next to the drawer tell when the camera has moved since; without them nothing can.
* ArUco markers in the drawer's corners (align_drawer), for drawer-v1. They move with the drawer, so this
  also corrects a drawer that sits a few mm off, a slightly tilted camera and small rotations. With fewer
  than layout.min_markers markers we refuse to guess.
"""

from dataclasses import dataclass, field

import cv2
import numpy as np

from computer_vision.runtime.layouts import DrawerLayout
from computer_vision.runtime.types import Point, SlotPositions

# After the fit a marker corner may land at most this many canonical pixels (~1 mm) from where the layout
# says it should be. Clean photos fit within 0.5 px; a marker glued 15 mm off misses by about 9 px. A lens
# with strong barrel distortion also misses: undistort first or raise this after measuring real photos.
MAX_CORNER_ERROR_PX = 6.0

MIN_SLOT_AREA = 0.002  # share of the photo; a smaller slot shows too few pixels to count anything
# A guard marker may be seen this far (share of the photo's width, ~1 mm) from where it was when the slots
# were marked. Finding the same marker twice differs by less than a tenth of that.
MAX_GUARD_SHIFT = 0.01


@dataclass(frozen=True)
class Alignment:
    """Result of align_drawer: the warped image (layout.width x layout.height) or the reason it failed."""

    image: np.ndarray | None
    markers_found: tuple[int, ...]
    error: str | None = None
    homography: np.ndarray | None = None  # photo pixels -> canonical pixels, when aligned with markers
    slot_homographies: dict[int, np.ndarray] = field(default_factory=dict)  # the same per marked slot

    @property
    def ok(self) -> bool:
        return self.image is not None

    def to_photo(self, slot_number: int) -> np.ndarray:
        """Canonical pixels of a slot -> photo pixels (only when aligned)."""
        matrix = self.slot_homographies.get(slot_number, self.homography)
        assert matrix is not None, "the photo was not aligned"
        return np.linalg.inv(matrix)


def locate_drawer(
    image: np.ndarray, layout: DrawerLayout, positions: SlotPositions | None = None
) -> Alignment:
    """The aligned drawer: by the marked slot positions when there are any, else by its markers."""
    if positions is not None:
        return align_by_positions(image, layout, positions)
    if not layout.markers:
        return Alignment(None, (), "slot positions not set")
    return align_drawer(image, layout)


def find_guards(image: np.ndarray, layout: DrawerLayout) -> dict[int, tuple[Point, ...]]:
    """The guard markers in a photo, as fractions of its size."""
    if not layout.guard_markers:
        return {}
    size = np.array([image.shape[1], image.shape[0]], dtype=np.float64)
    found = detect_markers(image, layout, layout.guard_markers)
    return {i: tuple((float(x), float(y)) for x, y in corners / size) for i, corners in sorted(found.items())}


def _guard_problem(image: np.ndarray, layout: DrawerLayout, positions: SlotPositions) -> str | None:
    """Why the guard markers say that the marked positions can't be trusted; None if they agree or if none
    were recorded. One marker in its place is enough, so glare may hide the other. None at all is refused: a
    big move pushes them out of the photo, and the lines could then lie one slot further."""
    if not positions.guards:
        return None
    now = find_guards(image, layout)
    if not any(marker in now for marker, _ in positions.guards):
        return "guard markers not visible"
    scale = np.array([1.0, image.shape[0] / image.shape[1]])  # both directions as shares of the width
    for marker, before in positions.guards:
        if marker in now:
            shift = np.linalg.norm((np.array(now[marker]) - np.array(before)) * scale, axis=1)
            if float(np.max(shift)) > MAX_GUARD_SHIFT:
                return "the camera moved: set the slot positions again"
    return None


def align_by_positions(image: np.ndarray, layout: DrawerLayout, positions: SlotPositions) -> Alignment:
    """Warp every slot from its marked outline to its place in the canonical layout."""
    problem = _guard_problem(image, layout, positions)
    if problem:
        return Alignment(None, (), problem)
    slots = layout.slots_left_to_right()
    if len(positions.edges) != len(slots) + 1:
        return Alignment(None, (), "slot positions don't fit this drawer")
    height, width = image.shape[:2]
    marks = np.array(positions.edges, dtype=np.float32) * np.array([width, height], dtype=np.float32)
    lines, top, bottom = layout.wall_lines()

    canonical = np.zeros((layout.height, layout.width, 3), dtype=np.uint8)
    homographies = {}
    for index, slot in enumerate(slots):
        (left_top, left_bottom), (right_top, right_bottom) = marks[index], marks[index + 1]
        outline = np.array([left_top, right_top, right_bottom, left_bottom], dtype=np.float32)
        # Clockwise and convex, or the marks are crossed or mirrored.
        clockwise = cv2.contourArea(outline, oriented=True) > MIN_SLOT_AREA * width * height
        if not clockwise or not cv2.isContourConvex(outline):
            return Alignment(None, (), "slot positions don't fit this drawer")
        x1, x2 = lines[index], lines[index + 1]
        place = np.array([(x1, top), (x2, top), (x2, bottom), (x1, bottom)], dtype=np.float32)
        homography = cv2.getPerspectiveTransform(outline, place)
        warped = cv2.warpPerspective(
            image, homography, (layout.width, layout.height), flags=cv2.INTER_LINEAR, borderValue=(0, 0, 0)
        )
        area = np.s_[slot.y : slot.y + slot.h, slot.x : slot.x + slot.w]
        canonical[area] = warped[area]
        homographies[slot.slot_number] = homography
    return Alignment(canonical, (), slot_homographies=homographies)


def detect_markers(
    image: np.ndarray, layout: DrawerLayout, wanted: tuple[int, ...] | None = None
) -> dict[int, np.ndarray]:
    """Marker id -> its 4 corners (4x2 float32, image pixels) for the `wanted` markers seen exactly once
    (default: the layout's corner markers)."""
    if wanted is None:
        wanted = tuple(marker.id for marker in layout.markers)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    dictionary = cv2.aruco.getPredefinedDictionary(layout.aruco_dictionary_id())
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    corners, ids, _ = cv2.aruco.ArucoDetector(dictionary, params).detectMarkers(gray)
    if ids is None:
        return {}
    seen: dict[int, list[np.ndarray]] = {}
    for marker_id, marker_corners in zip(ids.flatten().tolist(), corners, strict=True):
        if marker_id in wanted:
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
