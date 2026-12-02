"""Find where the main face is over time, for vertical reframing and thumbnails.

Uses OpenCV's YuNet face detector (MIT licence). The model (~230 KB) is
downloaded once to ~/.cache/videotoolkit. If it can't be downloaded, OpenCV's
bundled Haar cascade is used instead (less accurate, no download needed).
"""

from __future__ import annotations

import subprocess
import urllib.request
from functools import cache
from pathlib import Path

import numpy as np

from . import analysis, ffmpeg
from .project import Project

MODEL_URL = "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
MODEL_PATH = Path.home() / ".cache" / "videotoolkit" / "face_detection_yunet_2023mar.onnx"
ANALYSIS_WIDTH = 640
SAMPLES_PER_SECOND = 2.0


class _Detector:
    """Returns faces as (x, y, w, h, score) in pixels."""

    def __init__(self, width: int, height: int):
        import cv2

        self.kind = "haar"
        try:
            if not MODEL_PATH.exists():
                MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
                tmp = MODEL_PATH.with_suffix(".part")
                urllib.request.urlretrieve(MODEL_URL, tmp)  # noqa: S310 (fixed https URL)
                tmp.replace(MODEL_PATH)
            self.yunet = cv2.FaceDetectorYN.create(str(MODEL_PATH), "", (width, height), 0.7, 0.3, 50)
            self.kind = "yunet"
        except Exception:
            self.haar = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")

    def __call__(self, bgr: np.ndarray) -> list[tuple[float, float, float, float, float]]:
        import cv2

        if self.kind == "yunet":
            _, faces = self.yunet.detect(bgr)
            return [] if faces is None else [(f[0], f[1], f[2], f[3], float(f[-1])) for f in faces]
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        found = self.haar.detectMultiScale(gray, 1.1, 5, minSize=(40, 40))
        return [(x, y, w, h, 1.0) for x, y, w, h in found]


def _frames(path: str, width: int, height: int, fps: float):
    """Yield (time, BGR frame) at `fps` samples per second."""
    cmd = [
        ffmpeg.binary("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", *ffmpeg.PROTOCOLS,
        "-i", path, "-an", "-sn", "-vf", f"fps={fps},scale={width}:{height}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
    ]
    size = width * height * 3
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        assert proc.stdout is not None
        n = 0
        while chunk := proc.stdout.read(size):
            if len(chunk) < size:
                break
            yield n / fps, np.frombuffer(chunk, np.uint8).reshape(height, width, 3)
            n += 1


def detect_in_frame(bgr: np.ndarray) -> list[tuple[float, float, float, float, float]]:
    h, w = bgr.shape[:2]
    return _detector(w, h)(bgr)


@cache
def _detector(width: int, height: int) -> _Detector:
    return _Detector(width, height)


def track(project: Project, sid: str) -> list[list[float]]:
    """Main face over time: [[time, centre_x, centre_y, face_height], ...] in 0-1 units.

    Times with no face are left out. Cached per source.
    """
    src = project.source(sid)
    if not src.info.has_video or not src.info.display_size:
        return []

    def compute() -> list[list[float]]:
        dw, dh = src.info.display_size
        width = min(ANALYSIS_WIDTH, dw)
        height = max(2, round(width * dh / dw / 2) * 2)
        detector = _Detector(width, height)
        points = []
        for t, frame in _frames(src.path, width, height, SAMPLES_PER_SECOND):
            faces = detector(frame)
            if not faces:
                continue
            # The main face: biggest, weighted by confidence.
            x, y, w, h, _ = max(faces, key=lambda f: f[2] * f[3] * f[4])
            points.append([round(float(t), 3), round(float(x + w / 2) / width, 4), round(float(y + h / 2) / height, 4), round(float(h) / height, 4)])
        return points

    return analysis._cached(project, sid, "faces", {"rate": SAMPLES_PER_SECOND, "width": ANALYSIS_WIDTH}, compute)


def smooth_path(points: list[list[float]], duration: float, smoothing: float, step: float) -> list[tuple[float, float]]:
    """A calm horizontal camera path [(time, centre_x)] sampled every `step` seconds.

    Gaps without a face hold the last position. `smoothing` 0..1 sets how slowly the
    crop follows, and small movements inside a dead zone are ignored.
    """
    if not points:
        return [(0.0, 0.5)]
    times = np.array([p[0] for p in points])
    xs = np.array([p[1] for p in points])
    grid = np.arange(0, duration + step, step)
    raw = np.interp(grid, times, xs)  # holds the first/last value outside the range
    alpha = 1 - 0.97 * smoothing  # per-step follow rate
    dead_zone = 0.04 * smoothing
    path = []
    current = raw[0]
    for t, target in zip(grid, raw, strict=True):
        if abs(target - current) > dead_zone:
            current += alpha * (target - current - np.sign(target - current) * dead_zone)
        path.append((round(float(t), 3), float(current)))
    return path
