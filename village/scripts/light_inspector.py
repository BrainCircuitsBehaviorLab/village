"""Light inspector: live view of a camera with manual exposure, gain and lens
position, and the brightness distribution of an area drawn on the image,
split in two groups of pixels (see light_stats.py).

On the Raspberry Pi, with village stopped (only one program can use the
camera at a time):

    python -m village.scripts.light_inspector --camera 0

On a recorded video or a saved frame (no camera controls):

    python -m village.scripts.light_inspector --video CORRIDOR.mp4
    python -m village.scripts.light_inspector --image frame.png

Drag on the image to draw the area. The dark group of Otsu's split is
painted in red only if it looks like an object: the heterogeneity of the
area (1 - median of the dark group / median of the bright group) above the
"object if heterogeneity above" value. "Save frame"
writes the grayscale frame (PNG) and the settings and statistics (JSON) to
--out.
"""

import argparse
import json
import sys
import threading
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PyQt5.QtCore import QPoint, QRect, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFontDatabase, QImage, QMouseEvent, QPainter, QPen
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from village.scripts.light_stats import AreaStats, area_stats

WIDTH = 640
HEIGHT = 480
# largest size the image is shown at (a bigger video is scaled down)
MAX_VIEW = (960, 720)
REFRESH_MS = 50
TEXT_REFRESH_S = 0.25  # the numbers change too fast to read at every frame

DARK_COLOR = QColor(220, 60, 60)
BRIGHT_COLOR = QColor(150, 150, 150)
MEAN_COLOR = QColor(60, 120, 255)
MEDIAN_COLOR = QColor(40, 180, 60)
OTSU_COLOR = QColor(220, 0, 0)
MANUAL_COLOR = QColor(255, 150, 0)

OVERLAY_NONE = "none"

# the dark group of Otsu's split is an object if the heterogeneity of the
# area is above this (changeable in the window)
HETEROGENEITY_LIMIT = 0.25
OVERLAY_OTSU = "Otsu dark group"
OVERLAY_MANUAL = "manual threshold"


# ---------------------------------------------------------------- sources ---


class CameraSource:
    """A Raspberry Pi camera (picamera2), grayscale from the Y plane of
    YUV420, captured in a background thread."""

    has_controls = True

    def __init__(self, index: int, fps: int) -> None:
        from libcamera import controls  # only on the Raspberry Pi
        from picamera2 import Picamera2

        self.fps = fps
        self.cam = Picamera2(index)
        duration = int(1_000_000 / fps)
        cam_controls: dict[str, Any] = {
            "FrameDurationLimits": (duration, duration),
            "Sharpness": 1.0,
            "Contrast": 1.0,
        }
        try:
            cam_controls["NoiseReductionMode"] = (
                controls.draft.NoiseReductionModeEnum.Fast
            )
        except AttributeError:
            pass
        main = {"size": (WIDTH, HEIGHT), "format": "YUV420"}
        # the same sensor mode as village (full field of view of the IMX708)
        config = self.cam.create_video_configuration(
            raw={"size": (2304, 1296)}, main=main, controls=cam_controls
        )
        self.cam.align_configuration(config)
        self.cam.configure(config)
        self.width, self.height = self.cam.camera_configuration()["main"]["size"]
        self.camera_controls: dict[str, tuple] = dict(self.cam.camera_controls)
        self.has_lens = "LensPosition" in self.camera_controls
        if self.has_lens:
            self.cam.set_controls(
                {"AfMode": controls.AfModeEnum.Manual, "LensPosition": 1.0}
            )
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._metadata: dict[str, Any] = {}
        self._number = 0
        self._running = True
        self.cam.start()
        self._thread = threading.Thread(target=self._capture, daemon=True)
        self._thread.start()

    def _capture(self) -> None:
        while self._running:
            try:
                request = self.cam.capture_request()
            except Exception:
                if self._running:
                    time.sleep(0.1)
                continue
            try:
                yuv = request.make_array("main")
                gray = np.ascontiguousarray(yuv[: self.height, : self.width])
                metadata = request.get_metadata()
            finally:
                request.release()
            with self._lock:
                self._frame = gray
                self._metadata = metadata
                self._number += 1

    def latest(self) -> tuple[int, np.ndarray | None, dict[str, Any]]:
        """Number of the last frame (to know if it is new), the frame and the
        metadata the camera reports for it."""
        with self._lock:
            return self._number, self._frame, self._metadata

    def set_controls(self, values: dict[str, Any]) -> None:
        self.cam.set_controls(values)

    def set_auto_exposure(self, auto: bool) -> None:
        if "ExposureTimeMode" in self.camera_controls:  # libcamera >= 0.5
            mode = 0 if auto else 1  # 0 = auto, 1 = manual
            self.cam.set_controls({"ExposureTimeMode": mode, "AnalogueGainMode": mode})
        else:
            self.cam.set_controls({"AeEnable": auto})

    def close(self) -> None:
        self._running = False
        self._thread.join(timeout=2)
        self.cam.stop()
        self.cam.close()


class VideoSource:
    """A video file, played in a loop at its own frame rate."""

    has_controls = False
    has_lens = False
    camera_controls: dict[str, tuple] = {}

    def __init__(self, path: str) -> None:
        self.capture = cv2.VideoCapture(path)
        if not self.capture.isOpened():
            raise SystemExit(f"cannot open the video {path}")
        fps = self.capture.get(cv2.CAP_PROP_FPS) or 10.0
        self.period = 1.0 / fps
        self.width = int(self.capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        self.height = int(self.capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        self._next = 0.0
        self._number = 0
        self._frame: np.ndarray | None = None
        self.paused = False

    def latest(self) -> tuple[int, np.ndarray | None, dict[str, Any]]:
        now = time.monotonic()
        if not self.paused and now >= self._next:
            self._next = now + self.period
            ok, frame = self.capture.read()
            if not ok:  # end of the video: start again
                self.capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame = self.capture.read()
            if ok:
                self._frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                self._number += 1
        return self._number, self._frame, {}

    def close(self) -> None:
        self.capture.release()


class ImageSource:
    """A saved frame."""

    has_controls = False
    has_lens = False
    camera_controls: dict[str, tuple] = {}

    def __init__(self, path: str) -> None:
        frame = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
        if frame is None:
            raise SystemExit(f"cannot open the image {path}")
        self._frame = frame
        self.height, self.width = frame.shape

    def latest(self) -> tuple[int, np.ndarray | None, dict[str, Any]]:
        return 1, self._frame, {}

    def close(self) -> None:
        pass


# ---------------------------------------------------------------- widgets ---


class ImageView(QWidget):
    """The frame, the area (drag to draw it) and the overlay of the pixels of
    the dark group."""

    area_changed = pyqtSignal()

    def __init__(self, width: int, height: int) -> None:
        super().__init__()
        self.frame_size = (width, height)
        self.scale = min(1.0, MAX_VIEW[0] / width, MAX_VIEW[1] / height)
        self.setFixedSize(int(width * self.scale), int(height * self.scale))
        # default area: the centre of the frame
        self.area = (width // 3, height // 3, 2 * width // 3, 2 * height // 3)
        self._image: QImage | None = None
        self._rgb: np.ndarray | None = None  # kept alive for _image
        self._drag_start: tuple[int, int] | None = None
        self._drag_end: tuple[int, int] | None = None

    def set_frame(self, gray: np.ndarray, mask: np.ndarray | None) -> None:
        rgb = np.repeat(gray[:, :, None], 3, axis=2)
        if mask is not None:
            x1, y1, x2, y2 = self.area
            sub = rgb[y1:y2, x1:x2]
            red = np.array([255, 0, 0], dtype=np.float32)
            sub[mask] = (sub[mask] * 0.4 + red * 0.6).astype(np.uint8)
        self._rgb = np.ascontiguousarray(rgb)
        h, w, _ = self._rgb.shape
        self._image = QImage(self._rgb.data, w, h, 3 * w, QImage.Format_RGB888)
        self.update()

    def _to_frame(self, point: QPoint) -> tuple[int, int]:
        x = int(point.x() / self.scale)
        y = int(point.y() / self.scale)
        w, h = self.frame_size
        return min(max(x, 0), w), min(max(y, 0), h)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._drag_start = self._to_frame(event.pos())
        self._drag_end = self._drag_start

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_start is not None:
            self._drag_end = self._to_frame(event.pos())
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_start is None:
            return
        (xa, ya), (xb, yb) = self._drag_start, self._to_frame(event.pos())
        self._drag_start = self._drag_end = None
        if abs(xb - xa) >= 4 and abs(yb - ya) >= 4:  # ignore a plain click
            self.area = (min(xa, xb), min(ya, yb), max(xa, xb), max(ya, yb))
            self.area_changed.emit()
        self.update()

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        if self._image is not None:
            painter.drawImage(self.rect(), self._image)
        s = self.scale
        x1, y1, x2, y2 = self.area
        painter.setPen(QPen(QColor(255, 220, 0), 2))
        painter.drawRect(
            QRect(int(x1 * s), int(y1 * s), int((x2 - x1) * s), int((y2 - y1) * s))
        )
        if self._drag_start is not None and self._drag_end is not None:
            (xa, ya), (xb, yb) = self._drag_start, self._drag_end
            painter.setPen(QPen(QColor(0, 220, 255), 1, Qt.DashLine))
            painter.drawRect(
                QRect(
                    int(min(xa, xb) * s),
                    int(min(ya, yb) * s),
                    int(abs(xb - xa) * s),
                    int(abs(yb - ya) * s),
                )
            )
        painter.end()


class HistogramView(QWidget):
    """Histogram of the area: dark group in red, bright group in grey, and
    lines for the mean, the median, Otsu's threshold and the manual one."""

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumSize(560, 300)
        self.hist: np.ndarray | None = None
        self.log_scale = True
        self.otsu: int | None = None
        self.lines: list[tuple[float, QColor, str]] = []

    def set_data(
        self,
        hist: np.ndarray,
        otsu: int | None,
        lines: list[tuple[float, QColor, str]],
    ) -> None:
        self.hist = hist
        self.otsu = otsu
        self.lines = lines
        self.update()

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(255, 255, 255))
        left, right, top, bottom = 50, 22, 26, 24
        plot_w = self.width() - left - right
        plot_h = self.height() - top - bottom
        painter.setPen(QPen(QColor(0, 0, 0), 1))
        painter.drawRect(left, top, plot_w, plot_h)
        for level in (0, 64, 128, 192, 255):
            x = left + int((level + 0.5) * plot_w / 256)
            painter.drawLine(x, top + plot_h, x, top + plot_h + 4)
            painter.drawText(x - 12, top + plot_h + 18, str(level))
        if self.hist is None:
            painter.end()
            return
        values = (
            np.log10(1.0 + self.hist) if self.log_scale else self.hist.astype(float)
        )
        peak = float(values.max()) or 1.0
        painter.drawText(4, top + 10, f"{int(self.hist.max())}")
        painter.drawText(4, top + plot_h, "0")
        bar_w = plot_w / 256
        painter.setPen(Qt.NoPen)
        for level in range(256):
            height = values[level] / peak * plot_h
            if height <= 0:
                continue
            dark = self.otsu is not None and level <= self.otsu
            painter.setBrush(DARK_COLOR if dark else BRIGHT_COLOR)
            painter.drawRect(
                int(left + level * bar_w),
                int(top + plot_h - height),
                max(1, int(np.ceil(bar_w))),
                int(np.ceil(height)),
            )
        x_text = left
        for value, color, label in self.lines:
            x = int(left + (value + 0.5) * bar_w)
            painter.setPen(
                QPen(color, 2, Qt.DashLine if label == "manual" else Qt.SolidLine)
            )
            painter.drawLine(x, top, x, top + plot_h)
            painter.setPen(QPen(color, 1))
            painter.drawText(x_text, 16, f"{label} {value:.0f}")
            x_text += 110
        painter.end()


# ------------------------------------------------------------ main window ---


def format_stats(
    stats: AreaStats,
    area: tuple[int, int, int, int],
    manual: int,
    manual_count: int,
    heterogeneity_limit: float,
) -> str:
    a = stats.all
    p = stats.percentiles
    x1, y1, x2, y2 = area
    p90 = p[90] or 1

    lines = [
        f"AREA ({x1},{y1})-({x2},{y2})  {a.count} px",
        f"  mean {a.mean:6.1f}   median {a.median:5.0f}   sd {a.sd:5.1f}",
        f"  min {a.minimum}   max {a.maximum}",
        "  " + "  ".join(f"p{k} {v}" for k, v in p.items()),
        f"  min/p90 {a.minimum / p90:.2f}   p1/p90 {p[1] / p90:.2f}"
        f"   p5/p90 {p[5] / p90:.2f}",
        "",
        f"MANUAL THRESHOLD {manual}: {manual_count} px"
        f" ({100 * manual_count / max(a.count, 1):.1f} %) at or below",
        f"  threshold/p90 {manual / p90:.2f}",
        "",
    ]
    split = stats.split
    if split is None:
        lines.append("OTSU SPLIT: a single grey level, nothing to split")
        return "\n".join(lines)
    d, b = split.dark, split.bright
    lines += [
        f"OTSU SPLIT  threshold {split.threshold}"
        f"   threshold/p90 {split.threshold / p90:.2f}",
        "              dark    bright",
        f"  pixels   {d.count:7d}   {b.count:7d}",
        f"  %        {100 * d.fraction:7.1f}   {100 * b.fraction:7.1f}",
        f"  mean     {d.mean:7.1f}   {b.mean:7.1f}",
        f"  median   {d.median:7.0f}   {b.median:7.0f}",
        f"  sd       {d.sd:7.1f}   {b.sd:7.1f}",
        f"  min-max  {d.minimum:3d}-{d.maximum:<3d}   {b.minimum:3d}-{b.maximum:<3d}",
        "",
        f"  Ashman D      {split.ashman_d:6.2f}   (> 2: separate groups)",
        f"  Otsu eta      {split.eta:6.2f}   (0 to 1)",
        f"  valley depth  {split.valley_depth:6.2f}   (0 no valley, 1 empty valley)",
        "",
        f"  heterogeneity, medians  {split.heterogeneity:5.2f}"
        "   (1 - dark / bright)",
        f"  heterogeneity, means    {split.mean_heterogeneity:5.2f}",
        (
            f"  --> OBJECT (heterogeneity > {heterogeneity_limit:.2f})"
            if split.heterogeneity > heterogeneity_limit
            else f"  --> no object (heterogeneity <= {heterogeneity_limit:.2f})"
        ),
    ]
    return "\n".join(lines)


class LightInspector(QWidget):
    def __init__(self, source: Any, out: Path) -> None:
        super().__init__()
        self.source = source
        self.out = out
        self.setWindowTitle("Light inspector")
        self.view = ImageView(source.width, source.height)
        self.view.area_changed.connect(self._force_text)
        self.histogram = HistogramView()
        self.stats_label = QLabel()
        self.stats_label.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.stats_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.stats_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.reported_label = QLabel()

        self._last_number = -1
        self._last_text = 0.0
        self._gray: np.ndarray | None = None
        self._metadata: dict[str, Any] = {}
        self._stats: AreaStats | None = None

        controls = self._build_controls()
        left = QVBoxLayout()
        left.addWidget(self.view)
        left.addLayout(controls)
        left.addWidget(self.reported_label)
        left.addStretch()
        right = QVBoxLayout()
        right.addWidget(self.histogram)
        right.addWidget(self.stats_label, 1)
        layout = QHBoxLayout(self)
        layout.addLayout(left)
        layout.addLayout(right, 1)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._refresh)
        self.timer.start(REFRESH_MS)

    # ----------------------------------------------------------- controls ---

    def _build_controls(self) -> QGridLayout:
        grid = QGridLayout()
        row = 0
        source = self.source
        ranges = source.camera_controls

        self.auto_box = QCheckBox("auto exposure")
        self.exposure_spin = QSpinBox()
        self.gain_spin = QDoubleSpinBox()
        self.lens_spin = QDoubleSpinBox()
        self.fps_spin = QSpinBox()
        if source.has_controls:
            low, high, _ = ranges.get("ExposureTime", (100, 1_000_000, None))
            self.exposure_spin.setRange(max(int(low), 1), min(int(high), 1_000_000))
            self.exposure_spin.setSingleStep(1000)
            self.exposure_spin.setValue(min(max(10000, int(low)), int(high)))
            self.exposure_spin.setSuffix(" us")
            low, high, _ = ranges.get("AnalogueGain", (1.0, 16.0, None))
            self.gain_spin.setRange(float(low), float(high))
            self.gain_spin.setSingleStep(0.1)
            self.gain_spin.setValue(max(1.0, float(low)))
            self.fps_spin.setRange(1, 60)
            self.fps_spin.setValue(source.fps)
            self.auto_box.setChecked(True)
            self.auto_box.toggled.connect(self._auto_changed)
            self.exposure_spin.valueChanged.connect(self._send_exposure)
            self.gain_spin.valueChanged.connect(self._send_exposure)
            self.fps_spin.valueChanged.connect(self._send_fps)
            self._auto_changed(True)

            grid.addWidget(self.auto_box, row, 0, 1, 2)
            row += 1
            grid.addWidget(QLabel("exposure"), row, 0)
            grid.addWidget(self.exposure_spin, row, 1)
            row += 1
            grid.addWidget(QLabel("gain"), row, 0)
            grid.addWidget(self.gain_spin, row, 1)
            row += 1
            if source.has_lens:
                low, high, _ = ranges["LensPosition"]
                self.lens_spin.setRange(float(low), float(high))
                self.lens_spin.setSingleStep(0.1)
                self.lens_spin.setValue(1.0)
                self.lens_spin.valueChanged.connect(
                    lambda value: source.set_controls({"LensPosition": float(value)})
                )
                grid.addWidget(QLabel("lens position"), row, 0)
                grid.addWidget(self.lens_spin, row, 1)
                row += 1
            grid.addWidget(QLabel("fps"), row, 0)
            grid.addWidget(self.fps_spin, row, 1)
            row += 1

        self.manual_spin = QSpinBox()
        self.manual_spin.setRange(0, 255)
        self.manual_spin.setValue(60)
        self.manual_spin.valueChanged.connect(self._force_text)
        grid.addWidget(QLabel("manual threshold"), row, 0)
        grid.addWidget(self.manual_spin, row, 1)
        row += 1

        self.overlay_combo = QComboBox()
        self.overlay_combo.addItems([OVERLAY_OTSU, OVERLAY_MANUAL, OVERLAY_NONE])
        grid.addWidget(QLabel("paint in red"), row, 0)
        grid.addWidget(self.overlay_combo, row, 1)
        row += 1

        self.heterogeneity_spin = QDoubleSpinBox()
        self.heterogeneity_spin.setRange(0.0, 1.0)
        self.heterogeneity_spin.setSingleStep(0.01)
        self.heterogeneity_spin.setValue(HETEROGENEITY_LIMIT)
        self.heterogeneity_spin.valueChanged.connect(self._force_text)
        grid.addWidget(QLabel("object if heterogeneity above"), row, 0)
        grid.addWidget(self.heterogeneity_spin, row, 1)
        row += 1

        self.log_box = QCheckBox("histogram in log scale")
        self.log_box.setChecked(True)
        self.log_box.toggled.connect(self._log_changed)
        grid.addWidget(self.log_box, row, 0, 1, 2)
        row += 1

        buttons = QHBoxLayout()
        save = QPushButton("Save frame")
        save.clicked.connect(self._save)
        buttons.addWidget(save)
        if isinstance(source, VideoSource):
            pause = QPushButton("Pause")
            pause.setCheckable(True)
            pause.toggled.connect(lambda on: setattr(source, "paused", on))
            buttons.addWidget(pause)
        grid.addLayout(buttons, row, 0, 1, 2)
        return grid

    def _auto_changed(self, auto: bool) -> None:
        self.exposure_spin.setEnabled(not auto)
        self.gain_spin.setEnabled(not auto)
        if not auto:
            # start from what the auto exposure had reached
            exposure = self._metadata.get("ExposureTime")
            gain = self._metadata.get("AnalogueGain")
            for spin, value in ((self.exposure_spin, exposure), (self.gain_spin, gain)):
                if value is not None:
                    spin.blockSignals(True)
                    spin.setValue(type(spin.value())(value))
                    spin.blockSignals(False)
        self.source.set_auto_exposure(auto)
        if not auto:
            self._send_exposure()

    def _send_exposure(self, *_: Any) -> None:
        if self.auto_box.isChecked():
            return
        self.source.set_controls(
            {
                "ExposureTime": int(self.exposure_spin.value()),
                "AnalogueGain": float(self.gain_spin.value()),
            }
        )

    def _send_fps(self, fps: int) -> None:
        duration = int(1_000_000 / fps)
        self.source.set_controls({"FrameDurationLimits": (duration, duration)})

    def _log_changed(self, on: bool) -> None:
        self.histogram.log_scale = on
        self.histogram.update()

    def _force_text(self, *_: Any) -> None:
        self._last_text = 0.0
        self._last_number = -1  # recompute even if the frame is the same

    # ------------------------------------------------------------ refresh ---

    def _refresh(self) -> None:
        number, gray, metadata = self.source.latest()
        if gray is None or number == self._last_number:
            return
        self._last_number = number
        self._gray = gray
        self._metadata = metadata
        x1, y1, x2, y2 = self.view.area
        roi = gray[y1:y2, x1:x2]
        if roi.size == 0:
            return
        stats = area_stats(roi)
        self._stats = stats
        manual = self.manual_spin.value()
        heterogeneity_limit = self.heterogeneity_spin.value()
        split = stats.split
        otsu = split.threshold if split is not None else None
        # the dark group is an object only if it is dark enough compared with
        # the bright group
        is_object = split is not None and split.heterogeneity > heterogeneity_limit

        overlay = self.overlay_combo.currentText()
        mask = None
        if overlay == OVERLAY_OTSU and is_object:
            mask = roi <= otsu
        elif overlay == OVERLAY_MANUAL:
            mask = roi <= manual
        self.view.set_frame(gray, mask)

        lines = [
            (stats.all.mean, MEAN_COLOR, "mean"),
            (stats.all.median, MEDIAN_COLOR, "median"),
            (float(manual), MANUAL_COLOR, "manual"),
        ]
        if otsu is not None:
            lines.append((float(otsu), OTSU_COLOR, "Otsu"))
        self.histogram.set_data(stats.histogram, otsu if is_object else None, lines)

        now = time.monotonic()
        if now - self._last_text >= TEXT_REFRESH_S:
            self._last_text = now
            manual_count = int(stats.histogram[: manual + 1].sum())
            self.stats_label.setText(
                format_stats(
                    stats, self.view.area, manual, manual_count, heterogeneity_limit
                )
            )
            self.reported_label.setText(self._reported_text(metadata))

    @staticmethod
    def _reported_text(metadata: dict[str, Any]) -> str:
        if not metadata:
            return ""
        parts = []
        if "ExposureTime" in metadata:
            parts.append(f"exposure {metadata['ExposureTime']} us")
        if "AnalogueGain" in metadata:
            parts.append(f"gain {metadata['AnalogueGain']:.2f}")
        if metadata.get("LensPosition") is not None:
            parts.append(f"lens {metadata['LensPosition']:.2f}")
        if metadata.get("FrameDuration"):
            parts.append(f"{1_000_000 / metadata['FrameDuration']:.1f} fps")
        return "camera reports: " + ", ".join(parts)

    # --------------------------------------------------------------- save ---

    def _save(self) -> None:
        if self._gray is None:
            return
        self.out.mkdir(parents=True, exist_ok=True)
        name = "light_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        cv2.imwrite(str(self.out / (name + ".png")), self._gray)
        info: dict[str, Any] = {
            "area": list(self.view.area),
            "manual_threshold": self.manual_spin.value(),
            "object_if_heterogeneity_above": self.heterogeneity_spin.value(),
            "camera_reports": {
                key: self._metadata[key]
                for key in (
                    "ExposureTime",
                    "AnalogueGain",
                    "LensPosition",
                    "FrameDuration",
                )
                if key in self._metadata
            },
        }
        if self._stats is not None:
            stats = asdict(self._stats)
            stats["histogram"] = self._stats.histogram.tolist()
            info["stats"] = stats
        with (self.out / (name + ".json")).open("w") as f:
            json.dump(info, f, indent=2, default=float)
        self.reported_label.setText(f"saved {name}.png / .json in {self.out}")

    def closeEvent(self, event: Any) -> None:
        self.timer.stop()
        self.source.close()
        super().closeEvent(event)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--camera", type=int, default=0, help="camera index")
    parser.add_argument("--fps", type=int, default=10, help="camera frame rate")
    parser.add_argument("--video", help="a video file instead of the camera")
    parser.add_argument("--image", help="an image file instead of the camera")
    parser.add_argument(
        "--out",
        default=str(Path.home() / "light_inspector"),
        help="folder for the saved frames",
    )
    args = parser.parse_args()

    app = QApplication(sys.argv)
    source: Any
    if args.image:
        source = ImageSource(args.image)
    elif args.video:
        source = VideoSource(args.video)
    else:
        source = CameraSource(args.camera, args.fps)
    window = LightInspector(source, Path(args.out))
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
