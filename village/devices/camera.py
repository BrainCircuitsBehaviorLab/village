import queue
import subprocess
import threading
import time
import traceback
from contextlib import suppress
from pathlib import Path
from pprint import pprint
from typing import Any

import cv2
import numpy as np
import pandas as pd

from village.classes.enums import Active, AreaActive

try:
    from libcamera import controls
    from picamera2 import MappedArray, Picamera2, Preview
    from picamera2.encoders import H264Encoder, Quality
    from picamera2.outputs import FfmpegOutput
    from picamera2.previews.qt import QPicamera2
except Exception:
    pass

from PyQt5.QtCore import QTimer
from PyQt5.QtGui import QPainter
from PyQt5.QtWidgets import QWidget

from village.classes.null_classes import NullCamera
from village.custom_classes.camera_area_base import CameraAreaBase
from village.manager import manager
from village.scripts.camera_stream import CameraStream
from village.scripts.corridor_exposure import (
    CHANGE_WINDOW_S,
    AreaMeasure,
    ExposureControl,
    ExposureLimits,
    LightChangeDetector,
    measure_area,
)
from village.scripts.error_queue import error_queue
from village.scripts.log import log
from village.scripts.time_utils import TimeUtils, time_utils
from village.settings import Color, settings

BLACK_FRAME_MAX = 1
# has_image(): seconds without a non-black frame after which the image is
# considered lost (a failing camera delivers black frames).
NO_IMAGE_S = 3

# Watchdog restarts: after a restart that did not bring the image back, the
# next one waits twice as long (20 s, 40 s, 80 s... up to 15 min), so a
# broken camera or cable is not restarted in a loop. Back to 20 s as soon as
# the camera works again.
RESTART_BACKOFF_S = 20
RESTART_BACKOFF_MAX_S = 900
# During a session the BOX camera is restarted at most this many times, so a
# broken camera does not keep disturbing the task (sound, timing). Outside a
# session only the backoff above applies.
BOX_MAX_RESTARTS_PER_SESSION = 3

# info about picamera2: https://datasheets.raspberrypi.com/camera/picamera2-manual.pdf

# to debug errors
# Picamera2.set_logging(Picamera2.DEBUG)
# logging.basicConfig(
#     filename="camera_errors.log",
#     filemode="a",
#     format="%(asctime)s %(levelname)s %(name)s: %(message)s",
#     level=logging.DEBUG
# )


# use this function to get info
def print_info_about_the_connected_cameras() -> None:
    """Prints diagnostic information about connected cameras using Picamera2."""
    print("INFO ABOUT THE CONNECTED CAMERAS:")
    pprint(Picamera2.global_camera_info())
    print()


# the preview class
class LowFreqQPicamera2(QPicamera2):
    """A QPicamera2 subclass that renders frames at a lower frequency.

    Attributes:
        _frame_counter (int): Counter for skipped frames.
        _good_frame (int): The interval at which frames should be rendered.
    """

    def __init__(self, picam2, *args, framerate, cam=None, **kwargs) -> None:
        """Initializes the LowFreqQPicamera2.

        Args:
            picam2: The Picamera2 instance.
            framerate (int): The full framerate of the camera.
            cam: The Camera instance owning this widget (for draw_preview).
        """
        super().__init__(picam2, *args, **kwargs)
        self._frame_counter = 0
        self._good_frame = framerate // int(settings.get("CAM_PREVIEWS_FRAMERATE"))
        self._cam = cam

    def render_request(self, completed_request) -> None:
        """Renders requests only at the specified subsampled rate.

        Args:
            completed_request: The completed camera request.
        """
        self._frame_counter += 1
        if self._frame_counter == self._good_frame:
            self._frame_counter = 0
            super().render_request(completed_request)

    def drawForeground(self, painter: QPainter, rect) -> None:
        """Draws screen-only overlays on top of the camera frame
        (which is a QGraphicsView in QPicamera2!)."""
        super().drawForeground(painter, rect)
        if self._cam is None:
            return
        painter.save()
        painter.resetTransform()
        self._cam.task_is_running = manager.state.task_is_running()
        manager.camera_draw.draw_preview(self._cam, painter)
        painter.restore()


# --- Exposure level encoding ------------------------------------------------
# The EXPOSURE_* settings are a single 0-2 brightness level (higher = brighter),
# each packing an AeExposureMode + an ExposureValue bias:
#     0 -> Normal, EV 0   (dimmest in low light: Normal caps exposure early)
#     1 -> Long,   EV 0   (longer exposure -> brighter/cleaner under IR)
#     2 -> Long,   EV +1  (brighter target, uses digital gain -> brightest/noisier)
# AeExposureMode int values: 0 = Normal, 2 = Long.


def decode_exposure_setting(value: int) -> tuple[int, float, str]:
    """Decode a 0-2 exposure level into (AeExposureMode, ExposureValue, name)."""
    level = int(round(value))
    if level <= 0:
        return 0, 0.0, "normal EV0"
    if level == 1:
        return 2, 0.0, "long EV0"
    return 2, 1.0, "long EV+1"


# the camera class
class Camera:
    """Controls a Picamera2 device, handles recording, and performs real-time detection.

    Attributes:
        width (int): Frame width.
        height (int): Frame height.
        index (int): Camera index.
        name (str): Camera name (e.g., "BOX", "CORRIDOR").
        framerate (int): Camera framerate.
        encoder_quality: Quality setting for H264 encoder.
        encoder (H264Encoder): The video encoder instance.
        cam (Picamera2): The Picamera2 instance.
        config: The camera configuration.
        path_video (str): Path to the output video file.
        path_csv (str): Path to the output CSV file.
        path_picture (str): Path to save snapshots.
        output (FfmpegOutput): The output handler for recording.
        filename (str): Base filename for recordings.
        color_areas (list): Colors for detection areas.
        thickness_line (int): Line thickness for drawing.
        detection_color (tuple): Color for detection indicators.
        detection_size (int): Size of detection indicators.
        color_rectangle (tuple): Color for the status rectangle.
        color_text (tuple): Color for text overlays.
        change (bool): Flag to trigger property updates.
        annotation (str): Current annotation text.
        trial (int): Current trial number.
        tracking (bool): Whether position tracking is enabled.
        x_position (int): Centroid X coordinate.
        y_position (int): Centroid Y coordinate.
        frames (list[int]): List of frame numbers.
        trials (list[int]): List of trial numbers.
        annotations (list[str]): List of annotations.
        x_positions (list[int]): List of X positions.
        y_positions (list[int]): List of Y positions.
        camera_timestamps (list[float]): List of camera sensor timestamps.
        origin_rectangle (tuple): Coordinates for status bar background.
        end_rectangle (tuple): Dimensions for status bar background.
        origin_text1 (tuple): Position for first text line.
        origin_text2 (tuple): Position for second text line.
        origin_areas (list): Positions for area status text.
        font: Font used for overlays.
        scale (float): Font scale.
        thickness_text (int): Font thickness.
        frame_number (int): Current frame number.
        camera_timestamp_start (float): Start timestamp for recording.
        masks (list): Detection masks for each area.
        counts (list[int]): Pixel counts for each area.
        error (str): Error message.
        error_frame (int): Frame number where error occurred.
        is_recording (bool): Recording status.
        two_mice_detections (int): Counter for multiple mouse detections.
        prohibited_detections (int): Counter for prohibited area detections.
        area4_alarm_timer (time_utils.Timer): Timer for area 4 alarms.
        box_alarm_timer (time_utils.Timer): Timer for box alarms.
        camera_timestamp (float): Timestamp of current frame.
        watchdog_timer (QTimer): Timer to restart camera if frozen.
    """

    def __init__(self, index: int, framerate: int, name: str) -> None:
        """Initializes the Camera.

        Args:
            index (int): Camera index.
            framerate (int): Desired framerate.
            name (str): Name of the camera.
        """

        frame_duration = int(1000000 / framerate)

        resolution = settings.get("CAM_BOX_RESOLUTION") if name == "BOX" else [640, 480]

        self.width = resolution[0]
        self.height = resolution[1]

        # camera settings
        cam_raw = {"size": (2304, 1296)}
        cam_main = {"size": (self.width, self.height)}
        cam_controls = {
            "NoiseReductionMode": controls.draft.NoiseReductionModeEnum.Fast,
            "FrameDurationLimits": (frame_duration, frame_duration),
            "AfMode": controls.AfModeEnum.Manual,
            "LensPosition": 1.0,
            "Sharpness": 1.0,
            "Contrast": 1.0,
        }
        encoder_quality = Quality.VERY_LOW  # VERY_LOW, LOW, MEDIUM, HIGH, VERY_HIGH

        self.index = index
        self.name = name
        self.framerate = framerate
        self.encoder_quality = encoder_quality
        self.encoder = H264Encoder()
        self.cam = Picamera2(index)
        self.config = self.cam.create_video_configuration(
            raw=cam_raw, main=cam_main, controls=cam_controls
        )
        self.cam.align_configuration(self.config)
        self.cam.configure(self.config)
        self.path_video = self._placeholder_path(".mp4")
        self.path_csv = self._placeholder_path(".csv")
        self.path_picture = str(
            Path(settings.get("SYSTEM_DIRECTORY")) / (name + ".jpg")
        )
        self.output = FfmpegOutput(self.path_video)
        self.filename = ""
        self.cam.pre_callback = self.pre_process

        self.change = True
        self.task_is_running: bool = False
        self.annotation = ""
        self.trial = 0
        self.tracking = False
        self.x_position = -1
        self.y_position = -1
        self.frames: list[int] = []
        self.trials: list[int] = []
        self.annotations: list[str] = []
        self.x_positions: list[int] = []
        self.y_positions: list[int] = []
        self.camera_timestamps: list[float] = []
        self.items_to_draw: dict[str, Any] = {}
        # A copy of each frame before anything is drawn on it (status bar,
        # camera draw), kept only while requested with request_clean_frame:
        # the camera calibration needs the dots under the status bar.
        self.clean_frame: np.ndarray | None = None
        self._clean_frame_until = 0.0  # monotonic time
        # video segments for the current session (BOX only): the watchdog
        # restart appends a new segment path here instead of starting a
        # brand new session file; they get merged back into segments[0] by
        # _concat_video_segments() when the session really ends.
        self._video_segments: list[str] = []

        self.masks: list[Any] = [-1, -1, -1, -1]
        self.counts: list[int] = [-1, -1, -1, -1]

        # AREA_EXTRA: a 5th, special corridor area (see set_properties) that
        # checks the passage between the two homecages isn't blocked, over a
        # user-configurable window (AREA_EXTRA_HOURS) instead of the fixed
        # 1-hour window used above for areas 1-4. Initialized before
        # set_properties() below, since set_properties() reads/writes these.
        self.has_area_extra = False
        self.area_extra_empty_limit = 0
        self.area_extra_occupied: int = 0
        self.area_extra_total: int = 0
        self._area_extra_timer: TimeUtils.Timer | None = None

        # CORRIDOR_EXPOSURE_CONTROL (CORRIDOR only, see corridor_exposure.py):
        # None while the camera's own auto exposure is used. Initialized
        # before set_properties() below, which configures it.
        self.exposure_control: ExposureControl | None = None
        self.light_detector: LightChangeDetector | None = None
        self._exposure_day: bool | None = None  # light state it is tuned for
        # exposure time and gain learned for the day (True) and night (False)
        self._exposure_values: dict[bool, list[float]] = {
            True: list(settings.get("CORRIDOR_EXPOSURE_DAY_VALUES")),
            False: list(settings.get("CORRIDOR_EXPOSURE_NIGHT_VALUES")),
        }
        # percentile / background relation learned for the day and the night
        # (see ExposureControl.k), kept across day/night changes
        self._exposure_k: dict[bool, float | None] = {True: None, False: None}
        self._exposure_saved: dict[bool, list[float]] = {
            k: list(v) for k, v in self._exposure_values.items()
        }
        self._exposure_save_timer = time_utils.Timer(600)
        # messages for the log, written by exposure_housekeeping() from the
        # background thread (not from the camera thread)
        self._exposure_messages: queue.Queue[tuple[str, str]] = queue.Queue()
        self.exposure_us = 0  # from the frame metadata
        self.analogue_gain = 0.0  # from the frame metadata
        self.backgrounds: list[float] = [float("nan")] * 4
        self.light_event = ""  # "change" / "pause" / ""
        # the current pause comes from a detected light change (not from a
        # day/night change): its end is logged
        self._light_change_pause = False
        self.exposure_text = ""  # drawn on the corridor frame
        self.backgrounds_list: list[list[float]] = []
        self.exposures_list: list[int] = []
        self.gains_list: list[float] = []
        self.light_events_list: list[str] = []
        self._exposure_in_csv = False

        if self.change:
            self.set_properties()
            self.change = False

        self.frame_number = 0
        self.camera_timestamp_start = 0.0

        self.error = ""
        self.error_frame = 0

        self.is_recording = False

        self.two_mice_detections = 0
        self.prohibited_detections = 0
        self.trigger_event = threading.Event()

        self.area4_alarm_timer = time_utils.Timer(3600)
        self.box_alarm_timer = time_utils.Timer(3600)

        self.camera_timestamp = time_utils.now_timestamp()
        self._hour_occupied: list[int] = [0, 0, 0, 0]
        self._hour_total: int = 0

        self.last_good_frame = self.camera_timestamp  # last non-black frame
        self._restart_backoff_s: float = RESTART_BACKOFF_S
        self._next_restart_allowed = 0.0  # monotonic time
        self._session_restarts = 0  # BOX only, reset when a session starts
        self._gave_up_restarting = False  # BOX only, idem
        self.watchdog_timer = QTimer()
        self.watchdog_timer.setInterval(20000)
        self.watchdog_timer.timeout.connect(self.watchdog_tick)

        self.task_is_running = False

        # live view in a web browser (BOX only, CAM_BOX_STREAM)
        self.stream: CameraStream | None = None
        if name == "BOX" and settings.get("CAM_BOX_STREAM") == Active.ON:
            self.start_stream()

        self.cam.start()
        self.watchdog_timer.start()

    def set_properties(self) -> None:
        """Updates camera detection properties from settings."""
        # black or white detection setting
        self.color: Color = settings.get("DETECTION_COLOR")

        # areas and thresholds settings
        self.areas: list[list[int]] = []
        self.thresholds: list[int] = []
        self.number_of_areas = 4

        # Corridor areas carry two thresholds: index 4 = day (visible light,
        # black mouse), index 5 = night (IR only, greyish mouse).
        day = self.name == "CORRIDOR" and manager.corridor_cycle_is_day

        for i in range(1, self.number_of_areas + 1):
            area = settings.get("AREA" + str(i) + "_" + self.name)
            self.areas.append(area[0:4])
            self.thresholds.append(area[5] if (not day and len(area) > 5) else area[4])

        # areas active and allowed settings. An area is either OFF (nothing
        # set) or exactly one of ALLOWED / NOT_ALLOWED / TRIGGER.
        self.areas_active: list[bool] = []
        self.areas_allowed: list[bool] = []
        self.areas_not_allowed: list[bool] = []
        self.areas_trigger: list[bool] = []
        self.area1_is_triggered = False
        self.area2_is_triggered = False
        self.area3_is_triggered = False
        self.area4_is_triggered = False
        self.area1_animals = -1
        self.area2_animals = -1
        self.area3_animals = -1
        self.area4_animals = -1

        if self.name == "CORRIDOR":
            self.areas_active = [True, True, True, True]
            self.areas_allowed = [True, True, True, True]
            self.areas_not_allowed = [False, False, False, False]
            self.areas_trigger = [False, False, False, False]
        else:
            for i in range(1, self.number_of_areas + 1):
                val = settings.get("USAGE" + str(i) + "_BOX")
                self.areas_active.append(val != AreaActive.OFF)
                self.areas_allowed.append(val == AreaActive.ALLOWED)
                self.areas_not_allowed.append(val == AreaActive.NOT_ALLOWED)
                self.areas_trigger.append(val == AreaActive.TRIGGER)

                # A CustomAreaBase targeting this area replaces its rectangle
                # with the shape's bounding box (used for drawing and the
                # mask-overlay preview); detection uses the shape mask itself,
                # see detect_black/white_position_contours.
                override = manager.custom_areas.get(i)
                if override is not None:
                    override.height = self.height
                    override.width = self.width
                    x1, y1, x2, y2 = override.bbox()
                    self.areas[i - 1] = [x1, y1, x2, y2]

        # AREA_EXTRA: a 5th, special corridor area (see the EXTRA tab in
        # MONITOR) appended after the 4 regular ones -- detect_black/white()
        # and the drawing helpers already iterate over however many entries
        # self.areas actually has, so appending here is enough to make it
        # detected and drawn with no changes needed there. Not part of
        # number_of_areas on purpose: that constant also bounds the settings
        # keys read above (AREA1.._CORRIDOR/_BOX, USAGE1..4_BOX), and there
        # is no AREA5_CORRIDOR/USAGE5_BOX to read.
        self.has_area_extra = (
            self.name == "CORRIDOR" and settings.get("CORRIDOR_AREA_EXTRA") == Active.ON
        )
        if self.has_area_extra:
            area_extra = settings.get("AREA_EXTRA_CORRIDOR")
            self.areas.append(area_extra[0:4])
            self.thresholds.append(
                area_extra[5] if (not day and len(area_extra) > 5) else area_extra[4]
            )
            self.areas_active.append(True)
            self.areas_allowed.append(True)
            self.areas_not_allowed.append(False)
            self.areas_trigger.append(False)
            self.area_extra_empty_limit = settings.get("DETECTION_OF_MOUSE_AREA_EXTRA")[
                0
            ]
            hours = max(int(settings.get("AREA_EXTRA_HOURS")), 1)
            if self._area_extra_timer is None or self._area_extra_timer.seconds != (
                hours * 3600
            ):
                self._area_extra_timer = time_utils.Timer(hours * 3600)

        # masks/counts are allocated once, at __init__, with 4 slots -- grow
        # them (never shrink) to match self.areas whenever area_extra adds a
        # 5th, so _detect_area(4, ...) has somewhere to write.
        if len(self.masks) < len(self.areas):
            grow = len(self.areas) - len(self.masks)
            self.masks.extend([-1] * grow)
            self.counts.extend([-1] * grow)

        # detection settings
        self.zero_or_one_mouse = settings.get("DETECTION_OF_MOUSE_" + self.name)[0]
        self.one_or_two_mice = settings.get("DETECTION_OF_MOUSE_" + self.name)[1]
        self.view_detection = settings.get("VIEW_DETECTION_" + self.name) == Active.ON
        if self.name == "BOX":
            self.tracking = settings.get("CAM_BOX_TRACKING_POSITION") == Active.ON
        else:
            self.tracking = False

        color_area1 = tuple(settings.get("COLOR_AREA1"))
        color_area2 = tuple(settings.get("COLOR_AREA2"))
        color_area3 = tuple(settings.get("COLOR_AREA3"))
        color_area4 = tuple(settings.get("COLOR_AREA4"))
        self.color_areas = [color_area1, color_area2, color_area3, color_area4]
        if self.has_area_extra:
            self.color_areas.append(tuple(settings.get("COLOR_EXTRA")))
        self.thickness_line = settings.get("RECTANGLES_LINEWIDTH")
        self.detection_color = tuple(settings.get("COLOR_DETECTION"))
        self.detection_size = settings.get("DETECTION_CIRCLE_SIZE")

        # lens position, sharpness and contrast settings
        lensposition = settings.get("LENS_POSITION_" + self.name)
        sharpness = settings.get("SHARPNESS_" + self.name)

        self.cam.set_controls({"LensPosition": lensposition})
        self.cam.set_controls({"Sharpness": sharpness})

        # exposure settings
        if self.name == "CORRIDOR":
            key = "EXPOSURE_DAY_CORRIDOR" if day else "EXPOSURE_NIGHT_CORRIDOR"
        else:
            key = "EXPOSURE_BOX"
        value = settings.get(key)
        ae_mode, ev, _mode_name = decode_exposure_setting(value)
        self.cam.set_controls({"ExposureValue": ev, "AeExposureMode": ae_mode})
        if self.name == "CORRIDOR":
            self._configure_exposure_control(day)

    def start_stream(self) -> None:
        """Starts the live view of the camera in a web browser, at
        http://<raspberry address>:<CAM_BOX_STREAM_PORT>. It shows the frames
        as they are recorded, with the status bar and the drawings."""
        port = int(settings.get("CAM_BOX_STREAM_PORT"))
        # picamera2's XBGR8888 and BGR888 give the channels in RGB order
        rgb_order = self.config["main"]["format"] in ("XBGR8888", "BGR888")
        try:
            self.stream = CameraStream(
                port,
                int(settings.get("CAM_PREVIEWS_FRAMERATE")),
                settings.get("SYSTEM_NAME") + " " + self.name,
                rgb_order,
            )
        except OSError as e:
            try:
                error_queue.put_nowait(
                    (
                        "cam",
                        "Camera "
                        + self.name
                        + ": could not start the web view on port "
                        + str(port)
                        + " ("
                        + str(e)
                        + ").",
                        "",
                    )
                )
            except queue.Full:
                pass

    def start_camera(self) -> None:
        """Starts the camera capture."""
        self.cam.start()

    def stop_camera(self) -> None:
        """Stops the camera capture."""
        self.cam.stop()

    def close(self) -> None:
        """Stops the camera and releases it, before the app exits.

        self.frame is a view of a camera buffer (MappedArray), not a copy: it
        is deleted before closing, or picamera2 cannot free that buffer and
        prints a BufferError when the objects are destroyed at exit. The
        camera can't be used after this.
        """
        self.watchdog_timer.stop()
        if self.stream is not None:
            self.stream.close()
        try:
            self.cam.stop()
        except Exception:
            pass
        self.__dict__.pop("frame", None)
        try:
            self.cam.close()
        except Exception:
            pass

    def stop_preview_window(self) -> None:
        """Stops the preview window and resets preview to NULL."""
        if self.cam._preview is not None:
            self.cam.stop_preview()
        self.window.cleanup()
        self.cam.start_preview(Preview.NULL)

    def start_recording(
        self, path_video: str = "", path_csv: str = "", is_restart: bool = False
    ) -> None:
        """Starts recording video and data.

        Args:
            path_video (str): Custom video path. Defaults to automatic naming
                based on settings.
            path_csv (str): Custom CSV path. Defaults to automatic naming
                based on settings.
            is_restart (bool): True when called by the watchdog after a
                "no frames"/ffmpeg-died restart mid-session. Instead of
                starting a brand new session file, records into a new
                "<original>_<n>.mp4" segment while keeping the same CSV
                path as before -- see restart_camera() and
                _concat_video_segments(), which merges the segments back
                into one file when the session really ends.
        """
        self.filename = Path(path_video).stem
        if path_video != "":
            self.path_video = path_video
            self.path_csv = path_csv
            self.camera_timestamp_start = 0.0
            self._video_segments = [self.path_video]
            # a new session: the BOX restart limit and backoff start again
            self._session_restarts = 0
            self._gave_up_restarting = False
            self._restart_backoff_s = RESTART_BACKOFF_S
            self._next_restart_allowed = 0.0
        elif is_restart and self._video_segments:
            base = Path(self._video_segments[0])
            segment_number = len(self._video_segments) + 1
            self.path_video = str(
                base.with_name(f"{base.stem}_{segment_number}{base.suffix}")
            )
            # self.path_csv stays the same across restarts -- single CSV
            self._video_segments.append(self.path_video)
        else:
            time_start = time_utils.now_string_for_filename()
            self.camera_timestamp_start = 0.0
            self.path_video = str(
                Path(settings.get("VIDEOS_DIRECTORY"))
                / (self.name + "_" + time_start + ".mp4")
            )
            self.path_csv = str(
                Path(settings.get("VIDEOS_DIRECTORY"))
                / (self.name + "_" + time_start + ".csv")
            )
            self._video_segments = [self.path_video]
        self.output = FfmpegOutput(self.path_video)
        self.is_recording = True
        self.camera_timestamp = time_utils.now_timestamp()
        try:
            self.cam.stop_encoder()
        except Exception:
            pass
        try:
            self.cam.start_encoder(
                self.encoder, self.output, quality=self.encoder_quality
            )
        except Exception:
            self.is_recording = False
            try:
                error_queue.put_nowait(
                    (
                        "cam",
                        "Camera "
                        + self.name
                        + ": start_encoder failed, recording off.",
                        traceback.format_exc(),
                    )
                )
            except queue.Full:
                pass

    def stop_recording(self) -> None:
        """Stops recording, saves CSV data, and merges BOX video segments
        (if the watchdog restarted recording mid-session) into one file."""
        if self.is_recording:
            self.is_recording = False
            self.cam.stop_encoder()
        # Called unconditionally (not just when is_recording was True) so
        # that data isn't lost if the last watchdog restart attempt failed
        # and left is_recording False at session end; save_csv() already
        # no-ops safely if recording was never actually started.
        self.save_csv()
        if self.name == "BOX" and len(self._video_segments) > 1:
            # Synchronous on purpose: this runs in SAVE_* (covered by the
            # camera watchdog window), and the merge must be finished before
            # SYNC's rsync or an app exit, or they would find the extra
            # segments and a half-written merged file.
            self._concat_video_segments(list(self._video_segments))
        self.reset_values()

    def _concat_video_segments(self, segments: list[str]) -> None:
        """Merges BOX video segments produced by watchdog restarts back into
        segments[0] via ffmpeg stream-copy (fast, no re-encode -- just
        repackages the compressed frames), then deletes the extra segment
        files. Called from stop_recording, in the main loop, so the merge is
        done before anything else (rsync, a project's after_session, an app
        exit) can see the segments.

        Segments that don't exist or are empty are skipped: if the camera gave
        no frames before a restart, ffmpeg never wrote that segment. When only
        one segment is left, it is just renamed to segments[0].
        """
        final_path = segments[0]
        list_file = final_path + ".concat.txt"
        tmp_output = final_path + ".merged.mp4"
        existing = [
            seg for seg in segments if Path(seg).exists() and Path(seg).stat().st_size
        ]
        if len(existing) <= 1:
            try:
                if existing and existing[0] != final_path:
                    Path(existing[0]).replace(final_path)
            except Exception:
                try:
                    error_queue.put_nowait(
                        (
                            "cam",
                            "Camera "
                            + self.name
                            + ": failed to rename video segment after restart.",
                            traceback.format_exc(),
                        )
                    )
                except queue.Full:
                    pass
            return
        segments = existing
        try:
            with Path(list_file).open("w") as f:
                for seg in segments:
                    f.write(f"file '{seg}'\n")
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    list_file,
                    "-c",
                    "copy",
                    tmp_output,
                ],
                check=True,
                capture_output=True,
            )
            Path(tmp_output).replace(final_path)
            for seg in segments:
                if seg != final_path:
                    Path(seg).unlink(missing_ok=True)
            print(
                f"Camera {self.name}: merged {len(segments)} video "
                f"segments into {final_path}"
            )
        except Exception as e:
            print(f"Error: Camera {self.name}: failed to merge video segments: {e}")
            try:
                error_queue.put_nowait(
                    (
                        "cam",
                        "Camera "
                        + self.name
                        + ": failed to merge video segments after restart.",
                        traceback.format_exc(),
                    )
                )
            except queue.Full:
                pass
        finally:
            Path(list_file).unlink(missing_ok=True)
            Path(tmp_output).unlink(missing_ok=True)

    def reset_values(self) -> None:
        """Resets all tracking and recording variables to defaults."""
        self.annotation = ""
        self.trial = 0
        self.frames = []
        self.camera_timestamps = []
        self.x_positions = []
        self.y_positions = []
        self.trials = []
        self.annotations = []
        self.backgrounds_list = []
        self.exposures_list = []
        self.gains_list = []
        self.light_events_list = []
        self._exposure_in_csv = False
        self.frame_number = 0
        self.camera_timestamp_start = 0.0
        self._video_segments = []
        self.error = ""
        self.filename = ""
        self.x_position = -1
        self.y_position = -1
        self.area1_is_triggered = False
        self.area2_is_triggered = False
        self.area3_is_triggered = False
        self.area4_is_triggered = False
        self.area1_animals = -1
        self.area2_animals = -1
        self.area3_animals = -1
        self.area4_animals = -1
        self.camera_timestamp = time_utils.now_timestamp()
        # Back to the placeholder paths, which save_csv never writes: a later
        # stop_recording with nothing recorded (a manual task without subject,
        # a calibration) must not overwrite the CSV of the last session
        self.path_video = self._placeholder_path(".mp4")
        self.path_csv = self._placeholder_path(".csv")

    def _placeholder_path(self, suffix: str) -> str:
        """The path used while no recording has been started: <NAME><suffix>
        in VIDEOS_DIRECTORY. save_csv does nothing with it."""
        return str(Path(settings.get("VIDEOS_DIRECTORY")) / (self.name + suffix))

    def save_csv(self) -> None:
        """Saves the recorded data frames to a CSV file. Does nothing if no
        recording has been started since the last one was saved."""
        if self.path_csv == self._placeholder_path(".csv"):
            return

        if self.tracking:
            frames = tuple(self.frames)
            trials = tuple(self.trials)
            annotations = tuple(self.annotations)
            x_positions = tuple(self.x_positions)
            y_positions = tuple(self.y_positions)
            camera_timestamps = tuple(self.camera_timestamps)

            rows = list(
                zip(
                    frames,
                    trials,
                    annotations,
                    camera_timestamps,
                    x_positions,
                    y_positions,
                    strict=False,
                )
            )

            df = pd.DataFrame(
                rows,
                columns=[
                    "frame",
                    "trial",
                    "annotation",
                    "timestamp",
                    "x_position",
                    "y_position",
                ],
            )

        else:
            frames = tuple(self.frames)
            trials = tuple(self.trials)
            annotations = tuple(self.annotations)
            camera_timestamps = tuple(self.camera_timestamps)

            rows = list(
                zip(
                    frames,
                    trials,
                    annotations,
                    camera_timestamps,
                    strict=False,
                )
            )

            df = pd.DataFrame(
                rows,
                columns=[
                    "frame",
                    "trial",
                    "annotation",
                    "timestamp",
                ],
            )

        # The corridor is not trial-structured: its trial is always 0
        if self.name == "CORRIDOR":
            df = df.drop(columns="trial")
            if self._exposure_in_csv:
                df = self._add_exposure_columns(df)

        df.to_csv(self.path_csv, index=False, sep=";")

    def print_info_about_config(self) -> None:
        """Prints the current camera configuration to console."""
        print("INFO ABOUT THE " + self.name + " CAM CONFIGURATION:")
        pprint(self.config)
        print()

    def watchdog_tick(self) -> None:
        """Restarts the camera if it froze OR if the ffmpeg recorder died.

        Checked all the time, recording or not: a failing camera delivers
        black frames, so the box must never be completely dark (it is also
        how the box is checked to be empty between sessions). ffmpeg is only
        checked while recording.

        A lack of frames while the system saves or syncs data (and for 10 s
        after) is expected, not a camera failure: the 10 s without frames only
        count outside that window (see Manager.camera_gap_expected).

        Restarts that do not bring the image back are spaced out (see
        RESTART_BACKOFF_S), and the BOX is restarted at most
        BOX_MAX_RESTARTS_PER_SESSION times per session (while recording).
        """
        reason = ""
        try:
            no_frames = time_utils.now_timestamp() - self.last_good_frame > 10
            if no_frames and not manager.camera_gap_expected():
                reason = "no frames in 10s"
            elif self.is_recording:
                ff = getattr(self.output, "ffmpeg", None)
                broken = getattr(self.output, "output_broken", False)
                if broken or (ff is not None and ff.poll() is not None):
                    reason = "ffmpeg died"
        except Exception:
            return
        if not reason:
            if not no_frames:
                self._restart_backoff_s = RESTART_BACKOFF_S  # working again
            return
        now = time.monotonic()
        if now < self._next_restart_allowed:
            return
        if self.name == "BOX" and self.is_recording:
            if self._session_restarts >= BOX_MAX_RESTARTS_PER_SESSION:
                if not self._gave_up_restarting:
                    self._gave_up_restarting = True
                    msg = (
                        "Camera BOX: still failing after "
                        + str(BOX_MAX_RESTARTS_PER_SESSION)
                        + " restarts. Not restarting it again until the next"
                        + " session."
                    )
                    try:
                        error_queue.put_nowait(("cam", msg, ""))
                    except queue.Full:
                        pass
                return
            self._session_restarts += 1
        self._next_restart_allowed = now + self._restart_backoff_s
        self._restart_backoff_s = min(
            self._restart_backoff_s * 2, RESTART_BACKOFF_MAX_S
        )
        try:
            self.restart_camera(reason)
        except Exception:
            pass

    def restart_camera(self, reason: str = "not responding") -> None:
        """Restarts the camera subprocess and watchdog.

        Args:
            reason (str): Why the restart was triggered, included in the alarm.
        """
        self.watchdog_timer.stop()
        try:
            error_queue.put_nowait(
                ("cam", "Camera " + self.name + ": " + reason + ". Restarting.", "")
            )
        except queue.Full:
            pass
        self.is_recording = False
        try:
            self.cam.stop_recording()
        except Exception:
            pass
        try:
            self.cam.stop()
        except Exception:
            pass
        if self.name == "CORRIDOR":
            # Each corridor video has its own CSV: save the interrupted one's
            # and start the next one clean. (The BOX keeps a single CSV across
            # its segments, so it is not touched here.)
            try:
                self.save_csv()
            except Exception:
                pass
            self.reset_values()
        time.sleep(1)
        started = False
        try:
            self.cam.start()
            started = True
        except Exception:
            pass
        self.camera_timestamp = time_utils.now_timestamp()
        self.last_good_frame = self.camera_timestamp
        self.watchdog_timer.start()
        if started and self.name == "CORRIDOR":
            self.start_recording()
        elif started and self.name == "BOX" and self._video_segments:
            # was recording before the failure -- resume into a new segment
            # instead of leaving the session without any more video/csv data
            self.start_recording(is_restart=True)

    def pre_process(self, request: Any) -> None:
        """Callback for frame processing. Handles detection, drawing, and recording.

        Args:
            request (Any): The camera request containing the frame buffer.
        """
        if self.change:
            self.set_properties()
            self.change = False
        self.frame_number += 1

        with MappedArray(request, "main") as m:
            self.frame = m.array
            if self.frame is not None:
                if time.monotonic() < self._clean_frame_until:
                    self.clean_frame = self.frame.copy()
                elif self.clean_frame is not None:
                    self.clean_frame = None
                metadata = request.get_metadata()
                sensor_timestamp = metadata["SensorTimestamp"]
                self.camera_timestamp = time_utils.monotonic_ns_to_timestamps(
                    sensor_timestamp
                )
                if self.is_recording and self.camera_timestamp_start == 0.0:
                    self.camera_timestamp_start = self.camera_timestamp
                self.timing = int(
                    (self.camera_timestamp - self.camera_timestamp_start) * 1000
                )
                self.task_is_running = manager.state.task_is_running()
                self.get_gray_frame()
                if int(self.gray_frame.max()) > BLACK_FRAME_MAX:
                    self.last_good_frame = self.camera_timestamp
                self.detect_and_trigger()
                if self.name == "CORRIDOR":
                    try:
                        self._update_exposure(metadata)
                    except Exception:
                        with suppress(queue.Full):
                            error_queue.put_nowait(
                                (
                                    "cam",
                                    "Camera CORRIDOR: exposure control failed.",
                                    traceback.format_exc(),
                                )
                            )
                try:
                    manager.camera_draw.draw(self)
                except Exception:
                    self._report_user_code_error("camera draw")
                if self.stream is not None:
                    self.stream.offer(self.frame)
                self.write_csv()
                if self.name == "BOX" and self.is_recording:
                    self.areas_box_ok()
                if self.name == "CORRIDOR" and self.counts[0] != -1:
                    self._hour_total += 1
                    for i in range(4):
                        if self.counts[i] >= self.zero_or_one_mouse:
                            self._hour_occupied[i] += 1
                if self.has_area_extra and self.counts[4] != -1:
                    self.area_extra_total += 1
                    if self.counts[4] >= self.area_extra_empty_limit:
                        self.area_extra_occupied += 1

    def request_clean_frame(self, seconds: float) -> None:
        """Keeps self.clean_frame, a copy of every frame before the status bar
        and the camera draw are drawn on it, for the next `seconds`. Call it
        again before they run out to keep it; afterwards the copy stops, so it
        costs nothing when nobody needs it. The video and the screen still get
        the frame with everything drawn.

        Args:
            seconds (float): How long to keep the copies.
        """
        self._clean_frame_until = time.monotonic() + seconds

    def get_gray_frame(self) -> None:
        """Converts the current frame to grayscale."""
        self.gray_frame = cv2.cvtColor(self.frame, cv2.COLOR_BGR2GRAY)

    # @time_utils.measure_time
    def detect_and_trigger(self) -> None:
        """Performs detection based on color settings and position tracking.

        For the BOX camera, trigger() runs on every frame, also when no animal
        is detected, so the camera trigger can act on an empty area too.
        """
        if self.color == Color.BLACK:
            if self.tracking:
                self.detect_black_position_contours()
            else:
                self.detect_black()
        else:
            if self.tracking:
                self.detect_white_position_contours()
            else:
                self.detect_white()

        if self.tracking:
            if self.x_position != -1:
                self.trigger_event.set()
            else:
                self.trigger_event.clear()

        if self.name == "BOX":
            self.trigger()

    def _area_is_triggered(self, index: int) -> bool:
        """True if the tracked position is inside area `index`.

        For an area overridden by a CustomAreaBase, checks the actual shape
        (not its bounding box, which cam.areas[index] holds for that case).
        """
        # custom_areas overrides only ever target BOX areas.
        override = self.custom_areas.get(index + 1) if self.name == "BOX" else None
        if override is not None:
            return override.contains(self.x_position, self.y_position)
        x1, y1, x2, y2 = self.areas[index]
        return x1 <= self.x_position <= x2 and y1 <= self.y_position <= y2

    def _animals_in_area(self, index: int) -> int:
        """How many animals area `index` holds, from its pixel count and the
        two detection limits (DETECTION_OF_MOUSE_BOX): 0, 1, 2 (two or more),
        or -1 if the area is OFF."""
        count = self.counts[index]
        if count < 0:
            return -1
        if count < self.zero_or_one_mouse:
            return 0
        if count <= self.one_or_two_mice:
            return 1
        return 2

    def trigger(self) -> None:
        """Updates the state of the areas and calls the camera trigger.

        areaN_animals: 0, 1 or 2 (two or more) animals in area N, from its
        pixel count; -1 if the area is OFF. areaN_is_triggered: True if area
        N is a TRIGGER area and the tracked position is inside it (False when
        no animal is tracked).
        """
        self.area1_animals = self._animals_in_area(0)
        self.area2_animals = self._animals_in_area(1)
        self.area3_animals = self._animals_in_area(2)
        self.area4_animals = self._animals_in_area(3)

        tracked = self.x_position != -1
        self.area1_is_triggered = (
            self.areas_trigger[0] and tracked and self._area_is_triggered(0)
        )
        self.area2_is_triggered = (
            self.areas_trigger[1] and tracked and self._area_is_triggered(1)
        )
        self.area3_is_triggered = (
            self.areas_trigger[2] and tracked and self._area_is_triggered(2)
        )
        self.area4_is_triggered = (
            self.areas_trigger[3] and tracked and self._area_is_triggered(3)
        )

        if manager.triggers_active():
            try:
                manager.camera_trigger.trigger(self)
            except Exception:
                self._report_user_code_error("camera trigger")

    def _report_user_code_error(self, what: str) -> None:
        """Reports an error in the project's camera trigger or camera draw,
        called on every frame, as an alarm at most once per hour (the traceback
        goes to the events). The frame is still processed: an exception left
        to reach picamera2's callback thread would stop the camera.
        """
        try:
            error_queue.put_nowait(
                (
                    "cam",
                    "Error in the " + what + ", camera " + self.name,
                    traceback.format_exc(),
                )
            )
        except queue.Full:
            pass

    def detect_black(self) -> None:
        """Detects black objects in defined areas using thresholding."""
        for index, (x1, y1, x2, y2) in enumerate(self.areas):
            if self.areas_active[index]:
                self._detect_area(index, x1, y1, x2, y2, cv2.THRESH_BINARY_INV)
            else:
                self.masks[index] = -1
                self.counts[index] = -1

    def detect_white(self) -> None:
        """Detects white objects in defined areas using thresholding."""
        for index, (x1, y1, x2, y2) in enumerate(self.areas):
            if self.areas_active[index]:
                self._detect_area(index, x1, y1, x2, y2, cv2.THRESH_BINARY)
            else:
                self.masks[index] = -1
                self.counts[index] = -1

    @property
    def custom_areas(self) -> dict[int, CameraAreaBase]:
        """BOX area index (1-4) -> CustomAreaBase overriding that area's shape.

        Lives on manager; exposed here for the cam API.
        """
        return manager.custom_areas

    def _detect_area(
        self,
        index: int,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        flag: int,
        mask: np.ndarray | None = None,
    ) -> None:
        """Binarizes area `index`'s own ROI (== self.areas[index], which for
        an override is the shape's bounding box, see set_properties).

        For a plain rectangle area, that's the whole story. For an area
        overridden by a CustomAreaBase (self.custom_areas), the shape's
        cached mask is cropped to that same ROI and ANDed in — only the
        bounding box is ever thresholded/masked, never the full frame.

        If `mask` is given (position tracking is on, see
        detect_black/white_position_contours), this area's detection is also
        merged into it, at its (x1, y1) offset — equivalent to merging a
        full-frame version, since outside the ROI it's 0 either way.
        """
        roi = self.gray_frame[y1:y2, x1:x2]
        if roi.size == 0:
            self.masks[index] = -1
            self.counts[index] = -1
            return

        _, roi_bin = cv2.threshold(roi, self.thresholds[index], 255, flag)
        roi_bin = np.asarray(roi_bin, dtype=np.uint8)

        # custom_areas overrides only ever target BOX areas; detect_black/
        # detect_white also run for CORRIDOR, which must never match here.
        override = self.custom_areas.get(index + 1) if self.name == "BOX" else None
        if override is not None:
            shape_roi = override.mask()[y1:y2, x1:x2]
            roi_bin = cv2.bitwise_and(roi_bin, roi_bin, mask=shape_roi)

        if mask is not None:
            sub = mask[y1:y2, x1:x2]
            np.maximum(sub, roi_bin, out=sub)

        self.masks[index] = roi_bin
        self.counts[index] = cv2.countNonZero(roi_bin)

    def detect_black_position_contours(self) -> None:
        """Detects position of black mouse using contours."""
        mask = np.zeros_like(self.gray_frame, dtype=np.uint8)
        for index, (x1, y1, x2, y2) in enumerate(self.areas):
            if self.areas_active[index]:
                self._detect_area(index, x1, y1, x2, y2, cv2.THRESH_BINARY_INV, mask)
            else:
                self.masks[index] = -1
                self.counts[index] = -1

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        if not contours:
            self.x_position = -1
            self.y_position = -1
            return

        best_c = None
        best_area = 0.0
        for c in contours:
            a = cv2.contourArea(c)
            if a >= self.zero_or_one_mouse and a > best_area:
                best_area = a
                best_c = c

        if best_c is None:
            self.x_position = -1
            self.y_position = -1
            return

        M = cv2.moments(best_c)
        if M["m00"] > 0:
            cx = int(M["m10"] / M["m00"])
            cy = int(M["m01"] / M["m00"])
            self.x_position = cx
            self.y_position = cy
        else:
            self.x_position = -1
            self.y_position = -1

    def detect_white_position_contours(self) -> None:
        """Detects position of white mouse using contours."""
        mask = np.zeros_like(self.gray_frame, dtype=np.uint8)
        for index, (x1, y1, x2, y2) in enumerate(self.areas):
            if self.areas_active[index]:
                self._detect_area(index, x1, y1, x2, y2, cv2.THRESH_BINARY, mask)
            else:
                self.masks[index] = -1
                self.counts[index] = -1

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        if not contours:
            self.x_position = -1
            self.y_position = -1
            return

        best_c = None
        best_area = 0.0
        for c in contours:
            a = cv2.contourArea(c)
            if a >= self.zero_or_one_mouse and a > best_area:
                best_area = a
                best_c = c

        if best_c is None:
            self.x_position = -1
            self.y_position = -1
            return

        M = cv2.moments(best_c)
        if M["m00"] > 0:
            cx = int(M["m10"] / M["m00"])
            cy = int(M["m01"] / M["m00"])
            self.x_position = cx
            self.y_position = cy
        else:
            self.x_position = -1
            self.y_position = -1

    def write_csv(self) -> None:
        """Appends current frame data to internal lists for CSV export."""
        if self.is_recording:
            self.frames.append(self.frame_number)
            self.trials.append(self.trial)
            self.annotations.append(self.annotation)
            self.camera_timestamps.append(self.camera_timestamp)
            if self.tracking:
                self.x_positions.append(self.x_position)
                self.y_positions.append(self.y_position)
            if self.name == "CORRIDOR":
                self.backgrounds_list.append(list(self.backgrounds))
                self.exposures_list.append(self.exposure_us)
                self.gains_list.append(self.analogue_gain)
                self.light_events_list.append(self.light_event)
                if self.exposure_control is not None:
                    self._exposure_in_csv = True

    def start_preview_window(self) -> QWidget:
        """Starts a low-frequency preview window for the GUI.

        Returns:
            QWidget: The preview widget.
        """
        if self.cam._preview is not None:
            self.cam.stop_preview()
        self.window = LowFreqQPicamera2(
            picam2=self.cam, framerate=self.framerate, cam=self
        )
        return self.window

    def write_text(self, text: str) -> None:
        """Sets the annotation text to be displayed on the frame.

        Args:
            text (str): The annotation text.
        """
        self.annotation = text

    def has_image(self) -> bool:
        """Whether the camera is giving a real image (not only black frames).

        Without image the area counts mean nothing: with black frames every
        area looks full for black mice and empty for white mice.

        Returns:
            bool: True if a non-black frame arrived in the last NO_IMAGE_S
            seconds.
        """
        return time_utils.now_timestamp() - self.last_good_frame <= NO_IMAGE_S

    def areas_corridor_ok(self) -> bool:
        """Checks if the corridor areas are in valid states (no unexpected detections).

        Returns:
            bool: True if areas are okay, False otherwise.
        """
        if self.detection_paused:
            log.info(
                "Corridor detection paused (light change)",
                subject=manager.subject.name,
            )
            return False
        if self.counts[0] >= self.zero_or_one_mouse:
            log.info(
                "Detection in area1: " + str(self.counts[0]),
                subject=manager.subject.name,
            )
            return False
        elif self.counts[1] >= self.zero_or_one_mouse:
            log.info(
                "Detection in area2: " + str(self.counts[1]),
                subject=manager.subject.name,
            )
            return False
        elif self.counts[2] > self.one_or_two_mice:
            log.info(
                "Large detection in area3: " + str(self.counts[2]),
                subject=manager.subject.name,
            )
            return False
        elif self.counts[3] >= self.zero_or_one_mouse:
            text = "Detection in area4 when it should be empty: " + str(self.counts[3])
            if self.area4_alarm_timer.has_elapsed():
                log.alarm(text, subject=manager.subject.name)
            else:
                log.info(text, subject=manager.subject.name)

            return False
        else:
            return True

    def areas_box_ok(self) -> None:
        """Checks box areas for allowed/prohibited detections and logs
        alarms if needed."""
        pixels_allowed = sum(
            count
            for count, allowed in zip(self.counts, self.areas_allowed, strict=False)
            if allowed
        )
        pixels_not_allowed = sum(
            count
            for count, not_allowed in zip(
                self.counts, self.areas_not_allowed, strict=False
            )
            if not_allowed
        )

        if pixels_allowed > self.one_or_two_mice:
            if self.box_alarm_timer.ten_seconds_elapsed():
                self.two_mice_detections += 1
            if self.two_mice_detections >= 3:
                self.two_mice_detections = 0
                if self.box_alarm_timer.has_elapsed():
                    log.alarm("2 subjects in box. Area: " + str(pixels_allowed))

        elif pixels_not_allowed >= self.zero_or_one_mouse:
            if self.box_alarm_timer.ten_seconds_elapsed():
                self.prohibited_detections += 1
            if self.prohibited_detections >= 3:
                self.prohibited_detections = 0
                if self.box_alarm_timer.has_elapsed():
                    log.alarm(
                        "1 subject in prohibited area. Area: " + str(pixels_not_allowed)
                    )

    def check_hourly_occupation(self) -> None:
        """Checks if any corridor area was occupied more than 90% of the last hour."""
        if self._hour_total == 0:
            return
        if settings.get("CORRIDOR_OCCUPATION_ALARM") == Active.ON:
            busy = [
                f"Area{i + 1}"
                for i in range(4)
                if self._hour_occupied[i] / self._hour_total > 0.9
            ]
            if busy:
                areas = ", ".join(busy)
                log.alarm(
                    f"{areas} occupied more than 90% of the last hour",
                    subject=manager.subject.name,
                )
        self._hour_occupied = [0, 0, 0, 0]
        self._hour_total = 0

    def check_area_extra_occupation(self) -> None:
        """If AREA_EXTRA is active, checks whether it's been occupied more
        than 90% of the last AREA_EXTRA_HOURS window, and raises a repeating
        alarm if so. Called once per hour change, like check_hourly_occupation,
        but only actually evaluates/resets once its own (longer) window has
        elapsed.
        """
        if not self.has_area_extra or self._area_extra_timer is None:
            return
        if not self._area_extra_timer.has_elapsed():
            return
        if self.area_extra_total > 0:
            hours = int(settings.get("AREA_EXTRA_HOURS"))
            if self.area_extra_occupied / self.area_extra_total > 0.9:
                log.alarm(
                    "Communication between homecages has been closed for "
                    f"more than {hours} hours",
                    subject=manager.subject.name,
                    repeat=True,
                )
        self.area_extra_occupied = 0
        self.area_extra_total = 0

    def area_1_empty(self) -> bool:
        """Checks if area 1 is empty."""
        return not self.detection_paused and self.counts[0] < self.zero_or_one_mouse

    def area_2_empty(self) -> bool:
        """Checks if area 2 is empty."""
        return not self.detection_paused and self.counts[1] < self.zero_or_one_mouse

    def area_3_empty(self) -> bool:
        """Checks if area 3 is empty."""
        return not self.detection_paused and self.counts[2] < self.zero_or_one_mouse

    def area_4_empty(self) -> bool:
        """Checks if area 4 is empty."""
        return not self.detection_paused and self.counts[3] < self.zero_or_one_mouse

    # ── CORRIDOR_EXPOSURE_CONTROL ────────────────────────────────────────────

    @property
    def detection_paused(self) -> bool:
        """True while the exposure settles after a light change: the corridor
        areas then count as neither empty nor ok, so no door moves."""
        control = self.exposure_control
        return control is not None and control.paused

    def _exposure_limits(self) -> ExposureLimits:
        """The limits of the hardware: the exposure time up to the frame
        duration, the analogue gain within the range of the sensor."""
        frame_us = int(1000000 / self.framerate)
        controls = self.cam.camera_controls
        min_us = 100
        exposure_range = controls.get("ExposureTime")
        if exposure_range and exposure_range[0]:
            min_us = max(1, int(exposure_range[0]))
        min_us = min(min_us, frame_us)
        min_gain, max_gain = 1.0, 16.0  # Camera Module 3, if not reported
        gain_range = controls.get("AnalogueGain")
        if gain_range and gain_range[0] and gain_range[1]:
            min_gain = max(1.0, float(gain_range[0]))
            max_gain = max(min_gain, float(gain_range[1]))
        return ExposureLimits(min_us, frame_us, min_gain, max_gain)

    def _configure_exposure_control(self, day: bool) -> None:
        """Turns the exposure control on or off, from the settings. A new
        light state (day/night) starts from the exposure learned for it, with
        the detection paused until it settles."""
        if settings.get("CORRIDOR_EXPOSURE_CONTROL") != Active.ON:
            if self.exposure_control is not None:
                self.exposure_control = None
                self.light_detector = None
                self._exposure_day = None
                self.exposure_text = ""
                self._set_auto_exposure(True)
            return
        limits = self._exposure_limits()
        target = float(
            settings.get(
                "CORRIDOR_BACKGROUND_TARGET_BLACK"
                if self.color == Color.BLACK
                else "CORRIDOR_BACKGROUND_TARGET_WHITE"
            )
        )
        control = self.exposure_control
        if control is None or self._exposure_day != day:
            exposure_us: float
            gain: float
            if control is None and self.exposure_us > 0:
                # turned ON while running: start from what the camera's auto
                # exposure was using, an image like the one there was
                exposure_us = float(self.exposure_us)
                gain = max(self.analogue_gain, 1.0)
            else:
                exposure_us, gain = self._exposure_values[day][0:2]
            control = ExposureControl(
                target,
                limits,
                exposure_us,
                gain,
                self.framerate,
                k=self._exposure_k[day],
            )
            control.start_pause(time.monotonic())
            self._light_change_pause = False  # a day/night change
            self.exposure_control = control
            self.light_detector = LightChangeDetector(
                round(CHANGE_WINDOW_S * self.framerate)
            )
            self._exposure_day = day
            self._set_auto_exposure(False)
        else:
            control.target = target
            control.set_limits(limits)
        self._apply_exposure()

    def _set_auto_exposure(self, on: bool) -> None:
        """Turns the camera's own auto exposure on or off."""
        if "ExposureTimeMode" in self.cam.camera_controls:  # libcamera >= 0.5
            mode = 0 if on else 1  # 0 = auto, 1 = manual
            self.cam.set_controls({"ExposureTimeMode": mode, "AnalogueGainMode": mode})
        else:
            self.cam.set_controls({"AeEnable": on})

    def _apply_exposure(self) -> None:
        """Sends the exposure of the control to the camera (it takes effect a
        few frames later)."""
        control = self.exposure_control
        if control is None:
            return
        self.cam.set_controls(
            {"ExposureTime": control.exposure_us, "AnalogueGain": control.gain}
        )

    def _update_exposure(self, metadata: dict[str, Any]) -> None:
        """Called every corridor frame after the detection: measures the areas,
        detects light changes and adjusts the exposure."""
        self.exposure_us = int(metadata.get("ExposureTime", 0))
        self.analogue_gain = float(metadata.get("AnalogueGain", 0.0))
        self.light_event = ""
        control = self.exposure_control
        detector = self.light_detector
        if control is None or detector is None:
            self.backgrounds = [float("nan")] * 4
            return

        dark = self.color == Color.BLACK
        measures: list[AreaMeasure] = []
        backgrounds: list[float] = []
        for index in range(4):
            x1, y1, x2, y2 = self.areas[index]
            roi = self.gray_frame[y1:y2, x1:x2]
            if roi.size == 0:
                backgrounds.append(float("nan"))
                continue
            mask = self.masks[index]
            measure = measure_area(
                roi, mask if isinstance(mask, np.ndarray) else None, dark
            )
            measures.append(measure)
            backgrounds.append(
                float("nan") if measure.background is None else measure.background
            )
        self.backgrounds = backgrounds
        now = time.monotonic()

        if not control.paused:
            ratio = detector.update([m.percentile for m in measures])
            if ratio is not None:
                control.light_change(ratio, now)
                self._apply_exposure()
                self.light_event = "change"
                self._light_change_pause = True
                self._exposure_messages.put(
                    (
                        "info",
                        f"Light change detected in the corridor (x{ratio:.2f}), "
                        "detection paused",
                    )
                )
                self._set_exposure_text()
                return

        was_paused = control.paused
        if control.update(measures, now):
            self._apply_exposure()
        if control.paused:
            self.light_event = "pause"
        elif was_paused:
            detector.reset()  # its history has the jump in it
        for event in control.events():
            if event == "pause_end":
                # only after a detected light change: the pauses of the
                # day/night changes are routine
                if self._light_change_pause:
                    text = "Corridor detection resumed: the exposure has settled"
                    self._exposure_messages.put(("info", text))
                self._light_change_pause = False
            elif event == "pause_timeout":
                text = "Corridor detection resumed: the exposure did not settle in 5 s"
                self._exposure_messages.put(("error", text))
                self._light_change_pause = False
            elif event == "too_dark":
                text = (
                    "Corridor too dark: exposure and gain at their maximum "
                    "(more light is needed)"
                )
                self._exposure_messages.put(("error", text))
            elif event == "too_bright":
                text = "Corridor too bright: exposure at its minimum"
                self._exposure_messages.put(("error", text))
        if not control.paused and self._exposure_day is not None:
            self._exposure_k[self._exposure_day] = control.k
            self._exposure_values[self._exposure_day] = [
                float(control.exposure_us),
                control.gain,
            ]
        self._set_exposure_text()

    def _set_exposure_text(self) -> None:
        """The exposure info drawn on the corridor frame."""
        valid = [b for b in self.backgrounds if not np.isnan(b)]
        background = f"{np.median(valid):.0f}" if valid else "-"
        text = (
            f"exp {self.exposure_us / 1000:.1f}ms  gain {self.analogue_gain:.1f}  "
            f"bg {background}"
        )
        if self.detection_paused:
            text += "  PAUSED"
        self.exposure_text = text

    def exposure_housekeeping(self) -> None:
        """Called every second from the background thread: writes the exposure
        messages to the log and, every 10 minutes, saves the exposure learned
        for each light state (not from the camera thread)."""
        while True:
            try:
                kind, text = self._exposure_messages.get_nowait()
            except queue.Empty:
                break
            if kind == "error":
                log.error(text)
            else:
                log.info(text)
        if self.exposure_control is None or not self._exposure_save_timer.has_elapsed():
            return
        for day, key in (
            (True, "CORRIDOR_EXPOSURE_DAY_VALUES"),
            (False, "CORRIDOR_EXPOSURE_NIGHT_VALUES"),
        ):
            values = list(self._exposure_values[day])
            if values != self._exposure_saved[day]:
                settings.set(key, values)
                self._exposure_saved[day] = values

    def _add_exposure_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Adds the CORRIDOR_EXPOSURE_CONTROL columns to the corridor CSV:
        the background of each area, exposure time, gain and light events."""
        n = len(df)
        backgrounds = list(self.backgrounds_list)[:n]
        exposures = list(self.exposures_list)[:n]
        gains = list(self.gains_list)[:n]
        events = list(self.light_events_list)[:n]
        if min(len(backgrounds), len(exposures), len(gains), len(events)) < n:
            return df  # the lists did not grow together: skip the columns
        for index in range(4):
            df[f"bg{index + 1}"] = [round(b[index], 1) for b in backgrounds]
        df["exposure_us"] = exposures
        df["gain"] = [round(g, 2) for g in gains]
        df["light_event"] = events
        return df

    def take_picture(self) -> None:
        """Captures a snapshot from the camera."""
        self.cam.capture_file(self.path_picture)


def get_camera(index: int, framerate: int, name: str) -> Camera | NullCamera:
    """Factory function to initialize a Camera.

    Args:
        index (int): Camera index.
        framerate (int): Framerate.
        name (str): Camera name.

    Returns:
        CameraBase: An initialized Camera or null class on failure.
    """
    if name == "CORRIDOR" and not manager.use_of_corridor:
        null_camera = NullCamera()
        null_camera.error = ""
        return null_camera
    try:
        available = Picamera2.global_camera_info()
        if index >= len(available):
            null_camera = NullCamera()
            null_camera.error = "Cam " + name + " not found at index " + str(index)
            return null_camera
        cam = Camera(index, framerate, name)
        return cam
    except Exception:
        null_camera = NullCamera()
        null_camera.error = log.clean_text(
            traceback.format_exc(), "Could not initialize cam " + name
        )
        return null_camera


cam_corridor = get_camera(
    settings.get("CAM_CORRIDOR_INDEX"),
    settings.get("CAM_CORRIDOR_FRAMERATE"),
    "CORRIDOR",
)
cam_box = get_camera(
    settings.get("CAM_BOX_INDEX"), settings.get("CAM_BOX_FRAMERATE"), "BOX"
)
