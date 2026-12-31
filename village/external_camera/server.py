"""The program of the external camera (EXTERNAL_CAMERA setting).

It runs on a second Raspberry Pi, not on the one of the box, and records a
second video of each session (for example, of the eye of the animal, to measure
its pupil), started and stopped by Training Village.

It only needs picamera2, installed with Raspberry Pi OS. The web view, to aim
the camera, also needs OpenCV (sudo apt install python3-opencv). On a Raspberry
Pi with Training Village (the image, or a clone of the repository),
setup_external_camera.sh, next to this file, sets it up as a service. It can
also run on its own, copied with village/scripts/camera_stream.py to a
directory of the external Raspberry Pi:

    python3 server.py --directory ~/external_camera_data

Training Village sends it HTTP requests, with JSON bodies:

    GET  /status  The state: recording or not, the clock, the free space...
    POST /start   {"filename", "subject", "framerate", "resolution",
                   "exposure", "gain"}: starts recording.
    POST /trial   {"trial"}: the trial that starts.
    POST /stop    Stops recording.
    POST /configure  {"framerate", "resolution", "exposure", "gain"}: opens
                  the camera with these settings, for the web view (when
                  Training Village starts and when its settings are saved);
                  during a recording, they are applied when it stops.

The camera is open all the time, also when it is not recording, so the web
view shows it: when the program starts, with the settings of the last
recording or configure.

Every request tells the program that Training Village is still there: if it
gets none for CONTACT_TIMEOUT_S while recording (Training Village was closed in
the middle of a session), it stops recording by itself.

While recording, the files are in <directory>/recording/<subject>/. When the
recording stops, they are moved to
<directory>/videos/<subject>/EXTERNAL/<filename>_EXTERNAL.mp4 (and .csv and
.json), from where Training Village takes them after the session, removing them
from here.

The CSV has a row per frame, with the columns of the CSV of the box camera:
frame, trial, annotation (always empty) and timestamp. The timestamp is
computed as in the box camera: the SensorTimestamp of the frame, converted to
wall-clock time with a reference taken when the recording starts. For both
videos to have the same times, both Raspberry Pis must have the same wall-clock
time: chrony (see the documentation). The JSON has the settings of the
recording, and the state of the clock (chrony) when it started and stopped.
"""

# For the Python of older Raspberry Pi OS versions (3.9)
from __future__ import annotations

import argparse
import json
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, TextIO

try:
    from village.scripts.camera_stream import CameraStream
except ImportError:
    try:  # camera_stream.py copied next to this file
        from camera_stream import CameraStream  # type: ignore
    except ImportError:  # no OpenCV: no web view
        CameraStream = None  # type: ignore

DEFAULT_PORT = 8001
DEFAULT_STREAM_PORT = 8002
STREAM_FPS = 10
FOLDER = "EXTERNAL"  # the subfolder of the subject in the videos directory
SUFFIX = "_" + FOLDER  # added to the filename of the session
CSV_COLUMNS = "frame;trial;annotation;timestamp\n"
CONTACT_TIMEOUT_S = 300.0
MIN_FREE_GB = 1.0
DEFAULT_CONFIG: dict[str, Any] = {
    "framerate": 60,
    "resolution": [640, 480],
    "exposure": 0,  # microseconds, 0: automatic
    "gain": 0.0,  # 0: automatic
}


class RecorderError(Exception):
    """A request that cannot be done: answered with its message."""


class PicameraBackend:
    """The camera, with picamera2. It is imported here, so the rest of the
    module (also used by Training Village and the tests) does not need it."""

    def __init__(self, index: int = 0) -> None:
        self.index = index
        self.cam: Any = None
        self.model = ""

    def is_open(self) -> bool:
        return self.cam is not None

    def open(
        self,
        framerate: int,
        resolution: list[int],
        exposure: int,
        gain: float,
        on_frame: Any,
    ) -> None:
        """Opens the camera and starts it; on_frame is called with the
        SensorTimestamp (nanoseconds) and the image of every frame."""
        from picamera2 import MappedArray, Picamera2

        self.close()
        duration = int(1_000_000 / framerate)
        controls: dict[str, Any] = {"FrameDurationLimits": (duration, duration)}
        if exposure > 0:
            controls["ExposureTime"] = exposure
        if gain > 0:
            controls["AnalogueGain"] = gain
        cam = Picamera2(self.index)
        try:
            config = cam.create_video_configuration(
                main={"size": tuple(resolution)}, controls=controls
            )
            cam.align_configuration(config)
            cam.configure(config)

            def callback(request: Any) -> None:
                timestamp = request.get_metadata().get("SensorTimestamp")
                if timestamp is None:
                    timestamp = time.monotonic_ns()
                with MappedArray(request, "main") as m:
                    on_frame(timestamp, m.array)

            cam.pre_callback = callback
            cam.start()
        except Exception:
            cam.close()
            raise
        self.cam = cam
        self.model = str(cam.camera_properties.get("Model", ""))

    def start_encoder(self, path: str) -> None:
        from picamera2.encoders import H264Encoder, Quality
        from picamera2.outputs import FfmpegOutput

        self.cam.start_encoder(
            H264Encoder(), FfmpegOutput(path), quality=Quality.MEDIUM
        )

    def stop_encoder(self) -> None:
        self.cam.stop_encoder()

    def close(self) -> None:
        if self.cam is None:
            return
        try:
            self.cam.stop()
        finally:
            self.cam.close()
            self.cam = None


class Recorder:
    """The camera and its recordings. The requests are done one at a time;
    the CSV is also written by the camera thread, under file_lock."""

    def __init__(self, directory: Path, backend: Any, stream_port: int = 0) -> None:
        self.directory = directory
        self.recording_directory = directory / "recording"
        self.videos_directory = directory / "videos"
        self.backend = backend
        self.lock = threading.Lock()
        self.file_lock = threading.Lock()
        self.camera_config: dict[str, Any] | None = None
        self.camera_error = ""
        self.recording = False
        self.name = ""
        self.subject = ""
        self.trial = 0
        self.frame = 0
        self.csv_file: TextIO | None = None
        self.base_wall = 0.0
        self.base_mono_ns = 0
        self.info: dict[str, Any] = {}
        self.last_contact = time.monotonic()
        self.stream: Any = None
        self.directory.mkdir(parents=True, exist_ok=True)
        if stream_port and CameraStream is not None:
            try:
                self.stream = CameraStream(
                    stream_port, STREAM_FPS, "External camera", True
                )
            except OSError as e:
                print(f"No web view on port {stream_port}: {e}")
        self.recover_unfinished()
        try:  # with the last settings, for the web view
            self.open_camera(self.load_config())
        except Exception:
            print("The camera could not be opened:\n" + traceback.format_exc())

    # requests

    def status(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.lock:
            self.last_contact = time.monotonic()
            self.remove_empty_directories()
            return {
                "recording": self.recording,
                "filename": self.name if self.recording else "",
                "camera_ok": self.backend.is_open(),
                "camera_error": self.camera_error,
                "camera_model": self.backend.model,
                "config": self.camera_config,
                "clock": clock_status(),
                "free_gb": round(free_gb(self.directory), 1),
                "videos_directory": str(self.videos_directory),
            }

    def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        filename = safe_name(payload.get("filename"), "filename")
        subject = safe_name(payload.get("subject"), "subject")
        config = config_from(payload)
        with self.lock:
            self.last_contact = time.monotonic()
            if self.recording:  # the stop of the previous session never came
                self.stop_recording()
            free = free_gb(self.directory)
            if free < MIN_FREE_GB:
                raise RecorderError(f"only {free:.1f} GB free")
            self.open_camera(config)
            directory = self.recording_directory / subject
            directory.mkdir(parents=True, exist_ok=True)
            self.name = filename + SUFFIX
            self.subject = subject
            clock = clock_status()
            self.info = {
                "filename": self.name,
                "subject": subject,
                **config,
                "camera_model": self.backend.model,
                "clock_at_start": clock,
            }
            with self.file_lock:
                self.csv_file = (directory / (self.name + ".csv")).open("w")
                self.csv_file.write(CSV_COLUMNS)
                self.frame = 0
                self.trial = 0
                self.base_wall = time.time()
                self.base_mono_ns = time.monotonic_ns()
            try:
                self.backend.start_encoder(str(directory / (self.name + ".mp4")))
            except Exception:
                with self.file_lock:
                    self.csv_file.close()
                    self.csv_file = None
                raise
            self.recording = True
            self.save_config(config)
            return {"recording": True, "clock": clock}

    def set_trial(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            trial = int(payload["trial"])
        except (KeyError, TypeError, ValueError) as e:
            raise RecorderError("trial must be an integer") from e
        self.last_contact = time.monotonic()
        self.trial = trial
        return {"recording": self.recording}

    def stop(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.lock:
            self.last_contact = time.monotonic()
            if not self.recording:
                return {"recording": False, "frames": 0}
            frames = self.stop_recording()
            try:  # the settings sent during the recording (configure), if any
                self.open_camera(self.load_config())
            except RecorderError:
                pass  # camera_error says why (status)
            return {"recording": False, "frames": frames}

    def configure(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Opens the camera with these settings, so the web view shows the
        image as it will be recorded, and keeps them for the next time the
        program starts. During a recording the camera keeps the settings of
        the recording: these ones are applied when it stops."""
        config = config_from(payload)
        with self.lock:
            self.last_contact = time.monotonic()
            self.save_config(config)
            if self.recording:
                return {"applied": False, "recording": True}
            self.open_camera(config)
            return {"applied": True, "recording": False}

    # the camera thread

    def on_frame(self, timestamp_ns: int, frame: Any) -> None:
        if self.recording:
            with self.file_lock:
                if self.csv_file is not None:
                    self.frame += 1
                    seconds = self.base_wall + (timestamp_ns - self.base_mono_ns) / 1e9
                    self.csv_file.write(f"{self.frame};{self.trial};;{seconds:.6f}\n")
        if self.stream is not None and frame is not None:
            self.stream.offer(frame)

    # internals

    def open_camera(self, config: dict[str, Any]) -> None:
        """Opens the camera with these settings, if it is not open with them."""
        if self.backend.is_open() and config == self.camera_config:
            return
        self.camera_config = None
        try:
            self.backend.open(
                config["framerate"],
                config["resolution"],
                config["exposure"],
                config["gain"],
                self.on_frame,
            )
        except Exception as e:
            self.camera_error = f"{type(e).__name__}: {e}"
            raise RecorderError("the camera could not be opened: " + str(e)) from e
        self.camera_config = dict(config)
        self.camera_error = ""

    def stop_recording(self) -> int:
        """Stops the recording, and moves its files to the videos directory.

        Returns:
            int: The number of frames recorded.
        """
        self.recording = False
        encoder_error = ""
        try:
            self.backend.stop_encoder()
        except Exception as e:
            encoder_error = f"{type(e).__name__}: {e}"
        with self.file_lock:
            frames = self.frame
            if self.csv_file is not None:
                self.csv_file.close()
                self.csv_file = None
        self.info["frames"] = frames
        self.info["clock_at_stop"] = clock_status()
        if encoder_error:
            self.info["encoder_error"] = encoder_error
        directory = self.recording_directory / self.subject
        (directory / (self.name + ".json")).write_text(json.dumps(self.info, indent=2))
        self.move_to_videos(directory, self.subject)
        return frames

    def move_to_videos(self, directory: Path, subject: str) -> None:
        target = self.videos_directory / subject / FOLDER
        target.mkdir(parents=True, exist_ok=True)
        for file in directory.iterdir():
            if file.is_file():
                file.replace(target / file.name)
        try:
            directory.rmdir()
        except OSError:
            pass

    def recover_unfinished(self) -> None:
        """Moves the files of a recording that did not finish (the program or
        the Raspberry Pi stopped while recording) to the videos directory: the
        CSV has the frames until then; the video may not be readable."""
        if not self.recording_directory.is_dir():
            return
        for directory in self.recording_directory.iterdir():
            if directory.is_dir() and any(directory.iterdir()):
                print("Recording that did not finish, kept: " + directory.name)
                self.move_to_videos(directory, directory.name)

    def remove_empty_directories(self) -> None:
        """Removes the directories left empty after Training Village took the
        files."""
        if not self.videos_directory.is_dir():
            return
        directories = [p for p in self.videos_directory.rglob("*") if p.is_dir()]
        for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
            try:
                directory.rmdir()
            except OSError:
                pass

    def watch_contact(self) -> None:
        """Runs check_contact every 5 seconds, in its own thread."""
        while True:
            time.sleep(5)
            self.check_contact()

    def check_contact(self) -> None:
        """Stops the recording when Training Village has not sent anything
        for CONTACT_TIMEOUT_S."""
        with self.lock:
            silent = time.monotonic() - self.last_contact
            if self.recording and silent > CONTACT_TIMEOUT_S:
                print("No news from Training Village: recording stopped.")
                self.stop_recording()

    def load_config(self) -> dict[str, Any]:
        try:
            saved = json.loads((self.directory / "config.json").read_text())
            return config_from(saved)
        except Exception:
            return dict(DEFAULT_CONFIG)

    def save_config(self, config: dict[str, Any]) -> None:
        (self.directory / "config.json").write_text(json.dumps(config))

    def close(self) -> None:
        with self.lock:
            if self.recording:
                self.stop_recording()
            self.backend.close()
        if self.stream is not None:
            self.stream.close()


def safe_name(value: Any, what: str) -> str:
    """A filename or subject name that cannot leave its directory."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 200
        or value.startswith(".")
        or "/" in value
        or "\\" in value
    ):
        raise RecorderError(f"invalid {what}: {value!r}")
    return value


def config_from(payload: dict[str, Any]) -> dict[str, Any]:
    """The settings of the recording in a request (the default ones for those
    not in it)."""
    values = {**DEFAULT_CONFIG, **payload}
    try:
        config: dict[str, Any] = {
            "framerate": int(values["framerate"]),
            "resolution": [int(v) for v in values["resolution"]],
            "exposure": int(values["exposure"]),
            "gain": float(values["gain"]),
        }
    except (TypeError, ValueError) as e:
        raise RecorderError("invalid camera settings: " + str(e)) from e
    if not 1 <= config["framerate"] <= 240:
        raise RecorderError("the framerate must be between 1 and 240")
    if len(config["resolution"]) != 2 or min(config["resolution"]) <= 0:
        raise RecorderError("the resolution must be [width, height]")
    if config["exposure"] < 0 or config["gain"] < 0:
        raise RecorderError("the exposure and the gain cannot be negative")
    return config


def free_gb(directory: Path) -> float:
    return shutil.disk_usage(directory).free / 1e9


def clock_status() -> dict[str, Any]:
    """The state of the clock, as chrony reports it.

    Returns:
        dict: synchronized (bool), offset_ms (float | None; positive if this
        clock is ahead of its source), source (str) and error (str).
    """
    try:
        process = subprocess.run(
            ["chronyc", "tracking"], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError) as e:
        return {"synchronized": False, "offset_ms": None, "source": "", "error": str(e)}
    if process.returncode != 0:
        return {
            "synchronized": False,
            "offset_ms": None,
            "source": "",
            "error": process.stderr.strip() or process.stdout.strip(),
        }
    return parse_chrony_tracking(process.stdout)


def parse_chrony_tracking(text: str) -> dict[str, Any]:
    """Reads the output of chronyc tracking."""
    fields = {}
    for line in text.splitlines():
        key, separator, value = line.partition(":")
        if separator:
            fields[key.strip()] = value.strip()
    offset_ms = None
    # e.g. "System time     : 0.000012345 seconds fast of NTP time"
    parts = fields.get("System time", "").split()
    if len(parts) >= 3:
        try:
            offset_ms = float(parts[0]) * 1000 * (1 if parts[2] == "fast" else -1)
        except ValueError:
            pass
    return {
        "synchronized": fields.get("Leap status") == "Normal",
        "offset_ms": offset_ms,
        "source": fields.get("Reference ID", ""),
        "error": "",
    }


def make_handler(recorder: Recorder) -> type[BaseHTTPRequestHandler]:
    get_routes = {"/status": recorder.status}
    post_routes = {
        "/start": recorder.start,
        "/trial": recorder.set_trial,
        "/stop": recorder.stop,
        "/configure": recorder.configure,
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.run(get_routes, with_body=False)

        def do_POST(self) -> None:
            self.run(post_routes, with_body=True)

        def run(self, routes: dict[str, Any], with_body: bool) -> None:
            route = routes.get(self.path)
            if route is None:
                self.answer(404, {"error": "not found: " + self.path})
                return
            try:
                payload: Any = {}
                if with_body:
                    length = int(self.headers.get("Content-Length") or 0)
                    payload = json.loads(self.rfile.read(length) or b"{}")
                    if not isinstance(payload, dict):
                        raise RecorderError("the body must be a JSON object")
                self.answer(200, route(payload))
            except (RecorderError, json.JSONDecodeError) as e:
                self.answer(400, {"error": str(e)})
            except Exception as e:
                traceback.print_exc()
                self.answer(500, {"error": f"{type(e).__name__}: {e}"})

        def answer(self, code: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:  # Training Village stopped waiting
                pass

        def log_message(self, *args: Any) -> None:
            pass

    return Handler


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="The external camera of Training Village."
    )
    parser.add_argument(
        "--directory",
        default=str(Path.home() / "external_camera_data"),
        help="Where the videos are saved until Training Village takes them.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="The port of the requests (EXTERNAL_CAMERA_PORT).",
    )
    parser.add_argument(
        "--stream-port",
        type=int,
        default=DEFAULT_STREAM_PORT,
        help="The port of the web view, to aim the camera; 0: no web view.",
    )
    parser.add_argument("--camera", type=int, default=0, help="The camera index.")
    args = parser.parse_args(argv)

    recorder = Recorder(
        Path(args.directory).expanduser(),
        PicameraBackend(args.camera),
        args.stream_port,
    )
    server = ThreadingHTTPServer(("", args.port), make_handler(recorder))
    threading.Thread(target=recorder.watch_contact, daemon=True).start()
    # systemctl stop: finish the recording, as with Ctrl+C
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))
    print(f"External camera: requests on port {args.port}", end="")
    if recorder.stream is not None:
        print(f", web view on http://<this address>:{args.stream_port}", end="")
    print(".")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        recorder.close()


if __name__ == "__main__":
    main()
