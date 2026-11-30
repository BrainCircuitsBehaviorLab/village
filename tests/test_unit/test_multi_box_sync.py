"""Tests for the sync between boxes of a project (MULTI_BOX_PROJECT), with the
destination as a local directory (SYNC_TYPE HD). They need GNU rsync (the one
of the Raspberry Pi); they are skipped where there is another one (macOS)."""

import shutil
import subprocess
from pathlib import Path

import pandas as pd
import pytest

from village.scripts import multi_box_sync
from village.scripts.multi_box_sync import Destination, run_pass


def _gnu_rsync() -> bool:
    if shutil.which("rsync") is None:
        return False
    out = subprocess.run(["rsync", "--version"], capture_output=True, text=True)
    return out.stdout.startswith("rsync ")


pytestmark = pytest.mark.skipif(not _gnu_rsync(), reason="needs GNU rsync")

SUBJECT_COLUMNS = "name;tag;basal_weight;active;next_session_time;next_settings\n"


def write_session(directory: Path, subject: str, date: str, box: str) -> str:
    """Writes a session CSV of a subject, run in a box; returns its filename."""
    name = f"{subject}_T_{date}.csv"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(
        "date;trial;subject;task;system_name;run_mode\n"
        f"{date};1;{subject};T;{box};Auto\n"
    )
    return name


def write_subjects(directory: Path, rows: list[str]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "subjects.csv").write_text(SUBJECT_COLUMNS + "".join(rows))


def write_deleted(directory: Path, filenames: list[str]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "deleted_sessions.csv").write_text(
        "filename\n" + "".join(f + "\n" for f in filenames)
    )


class Box:
    """The box v1, and the sync destination with the data of box v2."""

    def __init__(self, tmp_path: Path) -> None:
        self.project = tmp_path / "project"
        self.data = self.project / "data"
        self.sessions = self.data / "sessions"
        self.sync = tmp_path / "drive" / "project_data"
        self.sync_sessions = self.sync / "sessions"
        self.updates: list[tuple[str, dict]] = []
        self.own_deleted: list[str] = []

    def run(self, subjects: list[str] | None = None) -> multi_box_sync.PassResult:
        return run_pass(
            destination=Destination(directory=str(self.sync)),
            sessions_directory=str(self.sessions),
            data_directory=str(self.data),
            project_directory=str(self.project),
            system_name="v1",
            subjects=subjects or ["A"],
            own_deleted=self.own_deleted,
            update_subject=lambda name, values: self.updates.append((name, values)),
        )

    def history(self, subject: str = "A") -> pd.DataFrame:
        return pd.read_csv(self.sessions / subject / (subject + ".csv"), sep=";")


@pytest.fixture
def box(tmp_path: Path) -> Box:
    box = Box(tmp_path)
    # the session of A in this box, also synced to the destination
    own = write_session(box.sessions / "A", "A", "20260101_100000", "v1")
    (box.sync_sessions / "A").mkdir(parents=True)
    shutil.copy2(box.sessions / "A" / own, box.sync_sessions / "A" / own)
    write_subjects(box.data / "v1", ["A;t1;20;ON;2026-01-01 12:00:00;{}\n"])
    write_subjects(box.sync / "v1", ["A;t1;20;ON;2026-01-01 12:00:00;{}\n"])
    return box


def test_sessions_of_other_boxes_are_copied_and_the_history_rebuilt(box: Box) -> None:
    write_session(box.sync_sessions / "A", "A", "20260102_100000", "v2")
    (box.sync_sessions / "A" / "A_T_20260102_100000_RAW.csv").write_text("raw\n")
    (box.sync_sessions / "A" / "A.csv").write_text("the history of v2\n")
    write_subjects(box.sync / "v2", ['A;t1;20;ON;2026-01-03 09:00:00;{"s": 2}\n'])

    result = box.run()

    files = sorted(p.name for p in (box.sessions / "A").iterdir())
    assert files == ["A.csv", "A_T_20260101_100000.csv", "A_T_20260102_100000.csv"]
    assert result.sessions_copied == 1
    assert box.history()["system_name"].tolist() == ["v1", "v2"]
    assert box.updates == [
        ("A", {"next_settings": '{"s": 2}', "next_session_time": "2026-01-03 09:00:00"})
    ]
    # the tables of this box are not copied from the destination
    mirror = multi_box_sync.mirror_directory(str(box.project))
    assert sorted(p.name for p in mirror.iterdir()) == ["state.json", "v2"]


def test_a_second_pass_without_news_changes_nothing(box: Box) -> None:
    write_session(box.sync_sessions / "A", "A", "20260102_100000", "v2")
    write_subjects(box.sync / "v2", ['A;t1;20;ON;2026-01-03 09:00:00;{"s": 2}\n'])
    box.run()
    box.updates.clear()

    result = box.run()

    assert not result.changed
    assert box.updates == []  # a change made by hand afterwards is kept


def test_own_files_are_never_overwritten(box: Box) -> None:
    own = box.sessions / "A" / "A_T_20260101_100000.csv"
    (box.sync_sessions / "A" / own.name).write_text("different\n")
    before = own.read_text()

    box.run()

    assert own.read_text() == before


def test_sessions_deleted_in_other_boxes_are_left_out(box: Box) -> None:
    deleted = write_session(box.sync_sessions / "A", "A", "20260102_100000", "v2")
    write_session(box.sync_sessions / "A", "A", "20260103_100000", "v2")
    box.run()
    assert box.history()["session"].tolist() == [1, 2, 3]

    write_deleted(box.sync / "v2", [deleted])  # deleted later in v2
    result = box.run()

    assert result.rebuilt == ["A"]
    assert box.history()["date"].tolist() == ["20260101_100000", "20260103_100000"]
    assert deleted in multi_box_sync.deleted_sessions_of_all_boxes([], str(box.project))


def test_settings_are_not_taken_when_the_latest_session_is_from_this_box(
    box: Box,
) -> None:
    write_session(box.sync_sessions / "A", "A", "20251231_100000", "v2")  # older
    write_subjects(box.sync / "v2", ['A;t1;20;ON;2026-01-03 09:00:00;{"s": 2}\n'])

    result = box.run()

    assert result.sessions_copied == 1
    assert box.updates == []


def test_only_the_subjects_of_the_box(box: Box) -> None:
    write_session(box.sync_sessions / "Z", "Z", "20260102_100000", "v2")

    box.run(subjects=["A", "B"])

    assert not (box.sessions / "Z").exists()


def test_nothing_synchronized_yet(tmp_path: Path) -> None:
    box = Box(tmp_path)
    box.sync.mkdir(parents=True)
    write_session(box.sessions / "A", "A", "20260101_100000", "v1")

    result = box.run()

    assert result.sessions_copied == 0
    assert box.history()["session"].tolist() == [1]  # first pass: rebuilt


def test_drive_not_connected(tmp_path: Path) -> None:
    box = Box(tmp_path)
    with pytest.raises(RuntimeError, match="not found"):
        box.run()
