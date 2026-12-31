"""Tests for the external camera (EXTERNAL_CAMERA): its program, with a fake
camera, and the Training Village side, talking to it on this computer."""

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import pandas as pd
import pytest
import requests  # type: ignore

from village.classes.enums import Active
from village.devices import external_camera as client_module
from village.devices.external_camera import ExternalCamera, clock_problem
from village.external_camera import server as server_module
from village.external_camera.server import Recorder, make_handler

SYNCED = {"synchronized": True, "offset_ms": 0.02, "source": "TV", "error": ""}
FRAME_NS = 16_666_667  # 60 fps


class FakeBackend:
    """A camera that gives the frames the test asks for."""

    def __init__(self) -> None:
        self.on_frame: Any = None
        self.opened = 0
        self.config: tuple = ()
        self.model = "fake"
        self.video = ""
        self.clock_ns = 0  # the time of the last frame

    def is_open(self) -> bool:
        return self.on_frame is not None

    def open(self, framerate, resolution, exposure, gain, on_frame) -> None:
        self.opened += 1
        self.config = (framerate, resolution, exposure, gain)
        self.on_frame = on_frame

    def start_encoder(self, path: str) -> None:
        Path(path).write_bytes(b"video")
        self.video = path

    def stop_encoder(self) -> None:
        self.video = ""

    def close(self) -> None:
        self.on_frame = None

    def frames(self, n: int) -> None:
        self.clock_ns = max(self.clock_ns, time.monotonic_ns())
        for _ in range(n):
            self.clock_ns += FRAME_NS
            self.on_frame(self.clock_ns, None)


class FakeSettings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str) -> Any:
        return self.values[key]


@pytest.fixture
def recorder(tmp_path: Path, monkeypatch) -> Iterator[Recorder]:
    monkeypatch.setattr(server_module, "clock_status", lambda: dict(SYNCED))
    recorder = Recorder(tmp_path / "external", FakeBackend())
    yield recorder
    recorder.close()  # a recording left running is stopped


@pytest.fixture
def server(recorder: Recorder) -> Iterator[Any]:
    """The program of the external camera, on a free port of this computer."""
    from http.server import ThreadingHTTPServer

    http = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(recorder))
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield http
    http.shutdown()
    http.server_close()


@pytest.fixture
def camera(server, tmp_path: Path, monkeypatch) -> ExternalCamera:
    """The Training Village side, with its settings pointing to the server."""
    values = {
        "EXTERNAL_CAMERA": Active.ON,
        "EXTERNAL_CAMERA_HOST": "127.0.0.1",
        "EXTERNAL_CAMERA_PORT": server.server_address[1],
        "EXTERNAL_CAMERA_USER": "pi",
        "EXTERNAL_CAMERA_FRAMERATE": 60,
        "EXTERNAL_CAMERA_RESOLUTION": [640, 480],
        "EXTERNAL_CAMERA_EXPOSURE": 0,
        "EXTERNAL_CAMERA_GAIN": 0.0,
        "VIDEOS_DIRECTORY": str(tmp_path / "videos"),
        "MAXIMUM_SYNC_TIME": 60,
    }
    monkeypatch.setattr(client_module, "settings", FakeSettings(values))
    monkeypatch.setattr(client_module, "log", MagicMock())
    return ExternalCamera()


def fake_log() -> MagicMock:
    return cast(MagicMock, client_module.log)


def fake_settings() -> FakeSettings:
    return cast(FakeSettings, client_module.settings)


def url(server, path: str) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}{path}"


def saved(recorder: Recorder, name: str, subject: str = "A") -> Path:
    return recorder.videos_directory / subject / "EXTERNAL" / name


# --- the program of the external camera --------------------------------------


def test_a_recording_is_saved_with_its_trials(recorder: Recorder) -> None:
    backend = recorder.backend
    recorder.start({"filename": "A_T_20260101_100000", "subject": "A"})
    backend.frames(3)
    recorder.set_trial({"trial": 1})
    backend.frames(2)
    recorder.set_trial({"trial": 2})
    backend.frames(1)

    answer = recorder.stop()
    backend.frames(5)  # not recorded

    assert answer == {"recording": False, "frames": 6}
    name = "A_T_20260101_100000_EXTERNAL"
    df = pd.read_csv(saved(recorder, name + ".csv"), sep=";")
    assert df.columns.tolist() == ["frame", "trial", "annotation", "timestamp"]
    assert df["frame"].tolist() == [1, 2, 3, 4, 5, 6]
    assert df["trial"].tolist() == [0, 0, 0, 1, 1, 2]
    # wall-clock times, one frame apart
    assert abs(df["timestamp"].iloc[0] - time.time()) < 5
    assert df["timestamp"].diff().dropna().round(4).eq(0.0167).all()
    assert saved(recorder, name + ".mp4").read_bytes() == b"video"
    info = json.loads(saved(recorder, name + ".json").read_text())
    assert info["frames"] == 6
    assert info["framerate"] == 60
    assert info["clock_at_start"] == SYNCED
    assert not any((recorder.recording_directory / "A").glob("*"))


def test_the_camera_is_opened_again_only_when_the_settings_change(
    recorder: Recorder,
) -> None:
    backend = recorder.backend
    opened = backend.opened
    for framerate in (60, 60, 30):
        recorder.start({"filename": "A_T_1", "subject": "A", "framerate": framerate})
        recorder.stop()
    assert backend.opened == opened + 1
    assert backend.config[0] == 30
    # and the next time the program starts, with the last settings
    assert recorder.load_config()["framerate"] == 30


def test_configure_opens_the_camera_for_the_web_view(recorder: Recorder) -> None:
    answer = recorder.configure({"framerate": 30, "exposure": 8000, "gain": 2.0})

    assert answer == {"applied": True, "recording": False}
    assert recorder.backend.config == (30, [640, 480], 8000, 2.0)
    # and the next time the program starts, with these settings
    assert recorder.load_config()["exposure"] == 8000


def test_configure_during_a_recording_is_applied_when_it_stops(
    recorder: Recorder,
) -> None:
    backend = recorder.backend
    recorder.start({"filename": "A_T_1", "subject": "A", "framerate": 60})

    answer = recorder.configure({"framerate": 30})

    assert answer == {"applied": False, "recording": True}
    assert backend.config[0] == 60  # the recording keeps its settings
    recorder.stop()
    assert backend.config[0] == 30
    # a session with the same settings does not open the camera again
    opened = backend.opened
    recorder.start({"filename": "A_T_2", "subject": "A", "framerate": 30})
    recorder.stop()
    assert backend.opened == opened


def test_a_start_while_recording_saves_the_previous_recording(
    recorder: Recorder,
) -> None:
    recorder.start({"filename": "A_T_1", "subject": "A"})
    recorder.backend.frames(2)

    recorder.start({"filename": "B_T_2", "subject": "B"})

    assert saved(recorder, "A_T_1_EXTERNAL.csv").exists()
    assert recorder.recording and recorder.name == "B_T_2_EXTERNAL"


def test_without_news_the_recording_stops(recorder: Recorder, monkeypatch) -> None:
    recorder.start({"filename": "A_T_1", "subject": "A"})
    recorder.check_contact()
    assert recorder.recording

    monkeypatch.setattr(server_module, "CONTACT_TIMEOUT_S", -1.0)
    recorder.check_contact()

    assert not recorder.recording
    assert saved(recorder, "A_T_1_EXTERNAL.mp4").exists()


def test_an_unfinished_recording_is_kept_when_the_program_starts(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(server_module, "clock_status", lambda: dict(SYNCED))
    unfinished = tmp_path / "external" / "recording" / "A"
    unfinished.mkdir(parents=True)
    (unfinished / "A_T_1_EXTERNAL.csv").write_text("frame;trial;annotation;timestamp\n")

    recorder = Recorder(tmp_path / "external", FakeBackend())

    assert saved(recorder, "A_T_1_EXTERNAL.csv").exists()
    assert not unfinished.exists()


def test_the_empty_directories_are_removed(recorder: Recorder) -> None:
    recorder.start({"filename": "A_T_1", "subject": "A"})
    recorder.stop()
    for file in saved(recorder, "").iterdir():
        file.unlink()  # taken by Training Village

    recorder.status()

    assert recorder.videos_directory.is_dir()
    assert not any(recorder.videos_directory.iterdir())


def test_bad_requests_are_answered_with_their_error(server) -> None:
    bad = [
        {"filename": "../x", "subject": "A"},
        {"filename": "A_T_1", "subject": ".hidden"},
        {"filename": "A_T_1", "subject": "A", "framerate": 0},
        {"filename": "A_T_1", "subject": "A", "resolution": [640]},
    ]
    for payload in bad:
        response = requests.post(url(server, "/start"), json=payload, timeout=5)
        assert response.status_code == 400
        assert response.json()["error"]
    response = requests.post(url(server, "/configure"), json={"gain": -1}, timeout=5)
    assert response.status_code == 400
    assert response.json()["error"]
    assert requests.get(url(server, "/nothing"), timeout=5).status_code == 404


def test_the_output_of_chrony_is_read() -> None:
    text = """Reference ID    : 0AC8A040 (10.200.160.64)
Stratum         : 4
System time     : 0.000012500 seconds slow of NTP time
Leap status     : Normal
"""
    clock = server_module.parse_chrony_tracking(text)
    assert clock["synchronized"] is True
    assert clock["offset_ms"] == pytest.approx(-0.0125)
    assert clock["source"] == "0AC8A040 (10.200.160.64)"
    unsynced = text.replace("Normal", "Not synchronised").replace("slow", "fast")
    clock = server_module.parse_chrony_tracking(unsynced)
    assert clock["synchronized"] is False
    assert clock["offset_ms"] == pytest.approx(0.0125)


# --- the Training Village side -----------------------------------------------


def test_a_session_is_recorded(camera: ExternalCamera, recorder: Recorder) -> None:
    camera.start("A_T_20260101_100000", "A")
    assert camera.wait_until_done(10)
    recorder.backend.frames(2)
    camera.set_trial(1)
    assert camera.wait_until_done(10)
    recorder.backend.frames(2)

    camera.stop()

    assert camera.wait_until_done(10)
    df = pd.read_csv(saved(recorder, "A_T_20260101_100000_EXTERNAL.csv"), sep=";")
    assert df["trial"].tolist() == [0, 0, 1, 1]
    fake_log().alarm.assert_not_called()
    fake_log().error.assert_not_called()


def test_the_settings_are_sent_for_the_web_view(
    camera: ExternalCamera, recorder: Recorder
) -> None:
    fake_settings().values["EXTERNAL_CAMERA_EXPOSURE"] = 8000

    camera.configure()

    assert camera.wait_until_done(10)
    assert recorder.backend.config == (60, [640, 480], 8000, 0.0)
    assert not recorder.recording
    fake_log().alarm.assert_not_called()
    fake_log().error.assert_not_called()


def test_settings_not_sent_are_an_error_not_an_alarm(
    camera: ExternalCamera, server
) -> None:
    server.shutdown()
    server.server_close()

    camera.configure()

    assert camera.wait_until_done(10)
    fake_log().alarm.assert_not_called()
    assert "camera settings" in fake_log().error.call_args[0][0]


def test_off_does_nothing(camera: ExternalCamera, recorder: Recorder) -> None:
    fake_settings().values["EXTERNAL_CAMERA"] = Active.OFF
    camera.configure()
    camera.start("A_T_1", "A")
    camera.set_trial(1)
    camera.stop()
    assert not recorder.recording
    assert camera._thread is None


def test_unreachable_camera_alarm_only_once(camera: ExternalCamera, server) -> None:
    server.shutdown()
    server.server_close()
    log = fake_log()

    for _ in range(2):
        camera.start("A_T_1", "A")
        camera.set_trial(1)
        camera.stop()
        assert camera.wait_until_done(10)

    assert log.alarm.call_count == 1  # the session goes on, with one alarm
    assert "goes on without its video" in log.alarm.call_args[0][0]
    assert log.error.call_count == 1  # the second time, an error


def test_unsynchronized_clock_is_warned(
    camera: ExternalCamera, recorder: Recorder, monkeypatch
) -> None:
    unsynced = {**SYNCED, "synchronized": False, "error": "506 Cannot talk"}
    monkeypatch.setattr(server_module, "clock_status", lambda: unsynced)

    camera.start("A_T_1", "A")
    assert camera.wait_until_done(10)

    assert recorder.recording  # it records anyway
    assert "not synchronized" in fake_log().alarm.call_args[0][0]
    camera.stop()
    assert camera.wait_until_done(10)


def test_clock_problem() -> None:
    assert clock_problem(SYNCED) == ""
    assert "5.2 ms" in clock_problem({**SYNCED, "offset_ms": -5.2})
    assert "not synchronized" in clock_problem({"synchronized": False})


def test_take_videos_command(camera: ExternalCamera) -> None:
    command = camera.take_videos_command("/home/pi/external_camera_data/videos")
    assert command[0] == "rsync"
    assert "--remove-source-files" in command
    assert command[-2] == "pi@127.0.0.1:/home/pi/external_camera_data/videos/"
    assert command[-1] == fake_settings().get("VIDEOS_DIRECTORY") + "/"


def test_old_videos_of_the_external_camera_are_found_for_removal(monkeypatch) -> None:
    import sys
    from datetime import datetime

    monkeypatch.setitem(sys.modules, "fire", sys.modules.get("fire", MagicMock()))
    from village.scripts.safe_removal_of_data import parse_timestamp_from_filename

    expected = datetime(2026, 1, 1, 10, 0, 0)
    for name in [
        "A_T_20260101_100000.mp4",
        "A_T_20260101_100000_EXTERNAL.mp4",
        "A_T_20260101_100000_EXTERNAL.csv",
        "CORRIDOR_20260101_100000.mp4",
    ]:
        assert parse_timestamp_from_filename(name) == expected
    assert parse_timestamp_from_filename("notes.txt") is None

    def before(filename: str) -> datetime | None:
        """The function before the external camera (without the IndexError
        of a name without "_")."""
        try:
            timestamp_str = (
                filename.split("_")[-2] + filename.split("_")[-1].split(".")[0]
            )
            return datetime.strptime(timestamp_str, "%Y%m%d%H%M%S")
        except ValueError:
            return None

    # any other name is read as before
    for name in [
        "A_T_20260101_100000.mp4",
        "A_T_20260101_100000.mp4.tmp",
        "._A_T_20260101_100000.mp4",
        "A.b_T_20260101_100000.mp4",
        "A_T_20260101_100000_RAW.csv",
        "A_EXTERNAL_20260101_100000.mp4",
        ".DS_Store",
    ]:
        assert parse_timestamp_from_filename(name) == before(name), name
