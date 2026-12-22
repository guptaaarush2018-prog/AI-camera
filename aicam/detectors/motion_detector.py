"""Motion detector: a stand-in for the Hailo when there is no Hailo.

OpenCV's MOG2 background subtractor learns what the empty scene looks like and
reports the pixels that differ; each sizeable blob of those becomes a box. It
needs no model download and runs on any machine with OpenCV, which is the
point: it lets `main.py --video` drive tracking, zones, demand and speeds on a
laptop.

It is not a vehicle detector, and its numbers are not the Hailo's numbers:

- Every blob is labelled "car". It cannot tell a bus from a pedestrian from a
  swaying branch, so PCU weights and class counts mean nothing here.
- Vehicles that touch or overlap merge into one blob. Dense queues undercount.
- Stationary vehicles fade into the background after roughly `history` frames,
  and a vehicle that was parked when the video started leaves a "ghost" where
  it stood once it drives off. Queues longer than that are lost — so treat
  queue lengths from this detector as a pipeline smoke test, not a measurement.
- It needs a fixed camera. Pan, zoom or shake turns the whole frame foreground.
"""

from typing import Any

import cv2
import numpy as np

from aicam.detection import Detection
from aicam.detectors.base import Detector

# MOG2 marks pixels it judges to be shadow with this value, foreground with 255.
_SHADOW = 127


class MotionDetector(Detector):
    """Boxes around moving blobs, via MOG2 background subtraction."""

    def __init__(
        self,
        input_size: tuple[int, int] = (640, 360),
        history: int = 900,
        var_threshold: float = 25.0,
        min_area: float = 0.0015,
        warmup: int = 10,
        label: str = "car",
    ):
        """
        `input_size` is what the pipeline resizes each frame to before calling
        `detect`; 640x360 keeps a 16:9 frame undistorted and is cheap on a CPU.
        `history` is how many frames the background model remembers — 900 is
        30 s at 30 fps, long enough that a car stopped at a red light stays
        foreground through a typical red, though not a long one.
        `var_threshold` is MOG2's per-pixel sensitivity (OpenCV's default is
        16; a little higher ignores compression noise in saved video).
        `min_area` is the smallest blob kept, as a fraction of the frame, so it
        means the same at any input size. 0.15% of 640x360 is ~350 px, about a
        distant car's worth.
        `warmup` frames are fed to the model but return nothing, because MOG2
        calls everything foreground until it has seen the scene a few times.
        """
        self._input_size = input_size
        self.subtractor = cv2.createBackgroundSubtractorMOG2(
            history=history, varThreshold=var_threshold, detectShadows=True)
        self.history = history
        self.min_area = min_area
        self.warmup = warmup
        self.label = label
        self._seen = 0
        # Opening removes speckle; closing joins a vehicle split by its own
        # windows or a lane marking into one blob.
        self._open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        self._close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))

    @property
    def input_size(self) -> tuple[int, int]:
        return self._input_size

    def detect(self, image: Any, frame_size: tuple[int, int]) -> list[Detection]:
        self._seen += 1
        if self._seen <= self.warmup:
            # Default rate while warming up: MOG2 learns at 1/frames-seen, so
            # the first few frames build the background quickly.
            self.subtractor.apply(image)
            return []
        # After that, a fixed slow rate. Left on its default, MOG2 would still
        # be learning at ~1/20 a second in, and absorb a car that had sat in
        # one place for a handful of frames — its rear would vanish first.
        mask = self.subtractor.apply(image, learningRate=1.0 / self.history)

        # Drop shadows: a car's shadow would otherwise widen its box sideways
        # into the next lane and drag its ground point off the car.
        mask = np.where(mask > _SHADOW, 255, 0).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self._open)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, self._close)

        mh, mw = mask.shape[:2]
        fw, fh = frame_size
        sx, sy = fw / mw, fh / mh
        min_px = self.min_area * mw * mh

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        detections: list[Detection] = []
        for contour in contours:
            area = cv2.contourArea(contour)
            if area < min_px:
                continue
            x, y, w, h = cv2.boundingRect(contour)
            detections.append(Detection(
                label=self.label,
                # No classifier, so no real confidence. How much of its box the
                # blob fills is the nearest honest number: a solid vehicle
                # scores high, a ragged patch of flicker low.
                score=min(1.0, area / (w * h)),
                x0=int(x * sx), y0=int(y * sy),
                x1=int((x + w) * sx), y1=int((y + h) * sy),
                extra={"source": "motion"},
            ))
        return detections
