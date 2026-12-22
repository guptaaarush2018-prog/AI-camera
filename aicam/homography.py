"""Homography: pixels on the road plane -> metres.

Speed in px/s means nothing across camera mountings. Four surveyed points on
the road (lane-marking corners, a measured stop-bar) fix the mapping from the
image to a flat ground plane, after which distances and speeds are real units.

The plane assumption holds for a road surface, not for a vehicle's roof, so
feed it `Detection.ground` (where the tyres touch), never `center`.

Reference points live in the site config under "homography" (see
config/int-04.example.json): four pixel points and four matching ground points
in metres, in the same order. Ground axes are arbitrary but must be consistent;
we use x to the right and y away from the camera.
"""

from dataclasses import dataclass
from typing import Sequence

import numpy as np

Point = tuple[float, float]


@dataclass(frozen=True)
class Homography:
    matrix: np.ndarray  # 3x3, pixels -> metres

    @classmethod
    def from_points(cls, pixels: Sequence[Point], metres: Sequence[Point]) -> "Homography":
        """Solve the exact 4-point mapping (direct linear transform, h33 = 1)."""
        if len(pixels) != 4 or len(metres) != 4:
            raise ValueError("need exactly four pixel points and four ground points")
        a, b = [], []
        for (x, y), (u, v) in zip(pixels, metres):
            a.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
            b.append(u)
            a.append([0, 0, 0, x, y, 1, -v * x, -v * y])
            b.append(v)
        try:
            h = np.linalg.solve(np.array(a, float), np.array(b, float))
        except np.linalg.LinAlgError:
            raise ValueError("reference points are degenerate (three are collinear?)")
        return cls(np.append(h, 1.0).reshape(3, 3))

    @classmethod
    def from_config(cls, cfg: dict) -> "Homography":
        h = cfg["homography"]
        return cls.from_points([tuple(p) for p in h["pixels"]], [tuple(p) for p in h["metres"]])

    def scaled(self, frame_size: tuple[int, int], display_size: tuple[int, int]) -> "Homography":
        """The same mapping for a pipeline running at another resolution.

        Reference pixels are clicked on a still of `frame_size`, like the zone
        polygons; detections arrive in display pixels, so shrink them back to
        the calibration frame before applying the matrix.
        """
        if tuple(frame_size) == tuple(display_size):
            return self
        fx = display_size[0] / frame_size[0]
        fy = display_size[1] / frame_size[1]
        return Homography(self.matrix @ np.diag([1 / fx, 1 / fy, 1.0]))

    def to_ground(self, pt: Point) -> Point:
        x, y, w = self.matrix @ np.array([pt[0], pt[1], 1.0])
        return float(x / w), float(y / w)

    def to_pixel(self, pt: Point) -> Point:
        x, y, w = np.linalg.inv(self.matrix) @ np.array([pt[0], pt[1], 1.0])
        return float(x / w), float(y / w)

    def distance_m(self, a: Point, b: Point) -> float:
        ga, gb = self.to_ground(a), self.to_ground(b)
        return float(np.hypot(ga[0] - gb[0], ga[1] - gb[1]))
