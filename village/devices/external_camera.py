"""The external camera (EXTERNAL_CAMERA setting): a second Raspberry Pi that
records another video of every session, for example of the eye of the animal.

This is the Training Village side: it tells the program of the external
Raspberry Pi (village/external_camera/server.py) when to start and stop
recording, the name of the files and the trial that starts, and after the
session it takes the files to this Raspberry Pi, where the usual
synchronization uploads them with the rest of the data.

It also sends it the camera settings when Training Village starts and when
its settings are saved, so its web view shows the image as it will be
recorded.

The requests are sent by a thread, in order, so a slow or unreachable external
camera never stops the task. If it cannot record, the session goes on without
its video: an alarm is sent, only once until it works again.
"""

import queue
import subprocess
import threading
import traceback
from pathlib import Path
from typing import Any

import requests  # type: ignore

from village.classes.enums import Active
from village.scripts.log import log
from village.settings import settings

HEARTBEAT_S = 30.0  # the external camera stops if it gets no news for 300 s
START_TIMEOUT_S = 20.0  # it may have to open the camera again
STOP_TIMEOUT_S = 30.0  # it has to finish the video
REQUEST_TIMEOUT_S = 3.0
MAX_CLOCK_OFFSET_MS = 5.0


class ExternalCameraError(Exception):
    """The external camera could not do a request."""


class ExternalCamera:
    def __init__(self) -> None:
        self._commands: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self._lock = threading.Lock()
        self._pending = 0  # commands put and not done yet
        self._idle = threading.Condition(self._lock)
        self._thread: threading.Thread | None = None
        # a session asked for a recording, and has not stopped it
        self.session = False
        # used only by the thread:
        self._recording = False  # the external camera started this recording
        self._subject = "system"
        self._unreachable_logged = False  # in this session
        self._alarm_sent = False  # and it has not worked since

    @staticmethod
    def is_on() -> bool:
        return settings.get("EXTERNAL_CAMERA") == Active.ON

    # called by Training Village

    def configure(self) -> None:
        """Sends the camera settings to the external camera, if it is on: it
        opens the camera with them, so its web view shows the image as it will
        be recorded. Called when Training Village starts and when its settings
        are saved."""
        if self.is_on():
            self._put("configure", self.camera_settings())

    def start(self, filename: str, subject: str) -> None:
        """Asks the external camera to start recording, if it is on."""
        if not self.is_on():
            return
        payload = {"filename": filename, "subject": subject, **self.camera_settings()}
        self.session = True
        self._put("start", payload)

    def set_trial(self, trial: int) -> None:
        """Tells the external camera the trial that starts."""
        if self.session:
            self._put("trial", {"trial": trial})

    def stop(self) -> None:
        """Asks the external camera to stop recording."""
        if self.session:
            self.session = False
            self._put("stop", {})

    def wait_until_done(self, timeout: float) -> bool:
        """Waits until the requests sent so far are done.

        Returns:
            bool: False if they were not done in timeout seconds.
        """
        with self._idle:
            return self._idle.wait_for(lambda: self._pending == 0, timeout)

    def take_videos(self) -> None:
        """Takes the finished files of the external camera to VIDEOS_DIRECTORY
        (removing them from the external Raspberry Pi), so the usual
        synchronization uploads them. Called in SYNC, after the session."""
        if not self.is_on():
            return
        self.wait_until_done(STOP_TIMEOUT_S + 5)
        try:
            status = self._request("GET", "/status", None, REQUEST_TIMEOUT_S)
            command = self.take_videos_command(str(status["videos_directory"]))
            process = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=int(settings.get("MAXIMUM_SYNC_TIME")),
            )
            if process.returncode not in (0, 24):  # 24: files vanished
                raise ExternalCameraError(
                    f"rsync failed ({process.returncode}): " + process.stderr.strip()
                )
        except Exception:
            log.error(
                "Could not take the videos of the external camera: they stay there"
                " until the next session",
                exception=traceback.format_exc(),
            )
            return
        taken = [
            line
            for line in process.stdout.splitlines()
            if line.strip() and not line.endswith("/")
        ]
        if taken:
            log.info(f"Videos of the external camera taken: {len(taken)} files.")

    @staticmethod
    def camera_settings() -> dict[str, Any]:
        """The settings of the external camera, as its program reads them."""
        return {
            "framerate": int(settings.get("EXTERNAL_CAMERA_FRAMERATE")),
            "resolution": [int(v) for v in settings.get("EXTERNAL_CAMERA_RESOLUTION")],
            "exposure": int(settings.get("EXTERNAL_CAMERA_EXPOSURE")),
            "gain": float(settings.get("EXTERNAL_CAMERA_GAIN")),
        }

    @staticmethod
    def take_videos_command(source: str) -> list[str]:
        """The rsync command that brings the files of the external camera."""
        user = str(settings.get("EXTERNAL_CAMERA_USER")).strip()
        host = str(settings.get("EXTERNAL_CAMERA_HOST")).strip()
        remote = f"{user}@{host}" if user else host
        return [
            "rsync",
            "-rt",  # recursive, keeping the modification times
            "--remove-source-files",  # once each file is copied
            "--timeout=30",
            "--out-format=%n",
            "-e",
            "ssh -o ConnectTimeout=10 -o BatchMode=yes"
            " -o StrictHostKeyChecking=accept-new",
            remote + ":" + source.rstrip("/") + "/",
            str(Path(settings.get("VIDEOS_DIRECTORY"))) + "/",
        ]

    # the thread

    def _put(self, command: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._pending += 1
            self._commands.put((command, payload))
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()

    def _run(self) -> None:
        while True:
            try:
                command, payload = self._commands.get(timeout=HEARTBEAT_S)
            except queue.Empty:
                if self._recording:
                    self._heartbeat()
                continue
            try:
                self._do(command, payload)
            except Exception:
                log.error(
                    "External camera: error in " + command,
                    exception=traceback.format_exc(),
                )
            finally:
                with self._idle:
                    self._pending -= 1
                    self._idle.notify_all()

    def _do(self, command: str, payload: dict[str, Any]) -> None:
        if command == "start":
            self._start(payload)
            return
        if command == "configure":
            try:
                self._request("POST", "/configure", payload, START_TIMEOUT_S)
            except ExternalCameraError as e:
                log.error(
                    "External camera: could not send it the camera settings ("
                    + str(e)
                    + ")."
                )
            return
        if not self._recording:  # it could not start: nothing to tell it
            return
        if command == "trial":
            try:
                self._request("POST", "/trial", payload, REQUEST_TIMEOUT_S)
            except ExternalCameraError as e:
                self._log_unreachable(e)
        elif command == "stop":
            self._recording = False
            try:
                self._request("POST", "/stop", {}, STOP_TIMEOUT_S)
            except ExternalCameraError as e:
                log.error(
                    "External camera: could not stop the recording ("
                    + str(e)
                    + "). It stops by itself when it gets no news.",
                    subject=self._subject,
                )

    def _start(self, payload: dict[str, Any]) -> None:
        self._subject = str(payload["subject"])
        self._unreachable_logged = False
        try:
            answer = self._request("POST", "/start", payload, START_TIMEOUT_S)
        except ExternalCameraError as e:
            self._recording = False
            self._warn(
                "External camera: could not start the recording ("
                + str(e)
                + "). The session goes on without its video."
            )
            return
        self._recording = True
        problem = clock_problem(answer.get("clock") or {})
        if problem:
            self._warn(
                "External camera: "
                + problem
                + ". Its video is recorded, but its times may not match those of"
                " this Raspberry Pi."
            )
        else:
            self._alarm_sent = False

    def _heartbeat(self) -> None:
        try:
            self._request("GET", "/status", None, REQUEST_TIMEOUT_S)
        except ExternalCameraError as e:
            self._log_unreachable(e)

    def _warn(self, message: str) -> None:
        """An alarm the first time, an error while it goes on."""
        if self._alarm_sent:
            log.error(message, subject=self._subject)
        else:
            log.alarm(message, subject=self._subject)
            self._alarm_sent = True

    def _log_unreachable(self, error: Exception) -> None:
        if not self._unreachable_logged:
            self._unreachable_logged = True
            log.error(
                "External camera not reachable during the session: " + str(error),
                subject=self._subject,
            )

    @staticmethod
    def _request(
        method: str, path: str, payload: dict[str, Any] | None, timeout: float
    ) -> dict[str, Any]:
        host = str(settings.get("EXTERNAL_CAMERA_HOST")).strip()
        if not host:
            raise ExternalCameraError("EXTERNAL_CAMERA_HOST is empty")
        url = f"http://{host}:{int(settings.get('EXTERNAL_CAMERA_PORT'))}{path}"
        try:
            if method == "GET":
                response = requests.get(url, timeout=timeout)
            else:
                response = requests.post(url, json=payload, timeout=timeout)
        except requests.RequestException as e:
            raise ExternalCameraError(f"no answer from {host}: {e}") from e
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200:
            raise ExternalCameraError(
                str(body.get("error") or f"HTTP {response.status_code}")
            )
        return body


def clock_problem(clock: dict[str, Any]) -> str:
    """What is wrong with the clock of the external camera (as reported by
    chrony), or "" if nothing."""
    if not clock.get("synchronized"):
        error = str(clock.get("error") or "").strip()
        return "its clock is not synchronized (chrony)" + (
            f": {error}" if error else ""
        )
    offset = clock.get("offset_ms")
    if offset is not None and abs(float(offset)) > MAX_CLOCK_OFFSET_MS:
        return f"its clock is {float(offset):.1f} ms away from its source"
    return ""


external_camera = ExternalCamera()
