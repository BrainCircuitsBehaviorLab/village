"""Keeps the data of the subjects up to date when a project is used in more than
one box (MULTI_BOX_PROJECT).

Every box synchronizes its data directory to the same place (the server or the
hard drive). A subject that runs sessions in several boxes has its sessions
spread among them, and each box only knows its own: its global CSV
(sessions/<subject>/<subject>.csv) and its training state (next_settings in
subjects.csv) would be those of the sessions run in that box.

A box never writes into another one: in a pass, it only takes from the sync
destination what it needs, in its SYNC state (no task is running and no
subject is in the box). For the subjects of its subjects.csv:

1. It copies the session CSVs it does not have (not the _RAW ones, nor the
   videos). Its own files are never overwritten.
2. It copies the deleted_sessions.csv and subjects.csv of the other boxes to
   a mirror directory, out of the data directory (so it is not synchronized).
3. It rebuilds the global CSV of the subjects with new sessions, or with
   sessions deleted in any box since the previous pass, leaving out the
   sessions deleted in every box.
4. When the latest session of a subject has just arrived from another box,
   it copies the next_settings and next_session_time of that box, so the
   training continues where it was. A change made by hand afterwards is kept
   until a newer session arrives from another box.

The regenerated files are then synchronized to the destination by the usual
synchronization.
"""

import json
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from village.scripts.global_csv_for_subject import main as rebuild_subject_csv
from village.scripts.global_csv_for_subject import session_datetime

MIRROR_DIRECTORY = ".other_boxes"  # inside the project directory
STATE_FILE = "state.json"
RSYNC_TIMEOUT_S = 120


@dataclass
class Destination:
    """Where the boxes synchronize their data directory.

    Attributes:
        directory (str): SYNC_DIRECTORY, on the server or on the hard drive.
        user (str): The server user; "" for a hard drive.
        host (str): The server host; "" for a hard drive.
        port (int | None): The SSH port, None for the default one.
    """

    directory: str
    user: str = ""
    host: str = ""
    port: int | None = None

    @property
    def is_server(self) -> bool:
        return self.host != ""

    def path(self, relative: str = "") -> str:
        """The rsync source of a directory of the destination."""
        path = str(Path(self.directory, relative)).rstrip("/") + "/"
        return f"{self.user}@{self.host}:{path}" if self.is_server else path


@dataclass
class PassResult:
    """What a pass did."""

    sessions_copied: int = 0
    rebuilt: list[str] = field(default_factory=list)
    settings_copied: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.sessions_copied or self.rebuilt or self.settings_copied)

    def text(self) -> str:
        parts = [f"{self.sessions_copied} sessions copied from other boxes"]
        if self.rebuilt:
            parts.append("history rebuilt: " + ", ".join(self.rebuilt))
        if self.settings_copied:
            parts.append(
                "training settings taken from another box: "
                + ", ".join(self.settings_copied)
            )
        return "Sync with other boxes: " + "; ".join(parts) + "."


def mirror_directory(project_directory: str) -> Path:
    """The directory with the tables of the other boxes."""
    return Path(project_directory, MIRROR_DIRECTORY)


def deleted_sessions_of_all_boxes(
    own_deleted: list[str], project_directory: str
) -> list[str]:
    """The sessions deleted in this box and in the other boxes (as copied in
    the last pass).

    Args:
        own_deleted (list[str]): The sessions deleted in this box.
        project_directory (str): PROJECT_DIRECTORY.

    Returns:
        list[str]: The filenames of all the deleted sessions.
    """
    deleted = set(own_deleted)
    for path in mirror_directory(project_directory).glob("*/deleted_sessions.csv"):
        deleted |= _read_column(path, "filename")
    return sorted(deleted)


def run_pass(
    destination: Destination,
    sessions_directory: str,
    data_directory: str,
    project_directory: str,
    system_name: str,
    subjects: list[str],
    own_deleted: list[str],
    update_subject: Callable[[str, dict[str, str]], None],
) -> PassResult:
    """Takes from the destination the data of the subjects from other boxes
    (see the module docstring).

    Args:
        destination (Destination): Where the boxes synchronize their data.
        sessions_directory (str): SESSIONS_DIRECTORY of this box.
        data_directory (str): DATA_DIRECTORY of this box, the one synchronized.
        project_directory (str): PROJECT_DIRECTORY of this box.
        system_name (str): SYSTEM_NAME of this box.
        subjects (list[str]): The subjects of this box.
        own_deleted (list[str]): The sessions deleted in this box.
        update_subject (Callable): Changes the row of a subject in this box's
            subjects.csv: called with its name and the values to set.

    Returns:
        PassResult: What was done.

    Raises:
        RuntimeError: If the destination cannot be read.
    """
    result = PassResult()
    sessions_path = Path(sessions_directory)
    relative_sessions = Path(sessions_directory).relative_to(data_directory)
    mirror = mirror_directory(project_directory)
    mirror.mkdir(parents=True, exist_ok=True)
    if not destination.is_server and not Path(destination.directory).is_dir():
        raise RuntimeError("The sync directory was not found: " + destination.directory)

    # 1. the session CSVs this box does not have
    rules = []
    for subject in subjects:
        rules += [
            f"- /{subject}/{subject}.csv",
            f"- /{subject}/*_RAW.csv",
            f"+ /{subject}/",
            f"+ /{subject}/*.csv",
        ]
    rules.append("- *")
    copied = _rsync(
        destination.path(str(relative_sessions)),
        str(sessions_path) + "/",
        rules,
        destination,
        ignore_existing=True,
    )
    new_sessions: dict[str, set[str]] = {}
    for name in copied:
        subject, _, file = name.partition("/")
        if file:
            new_sessions.setdefault(subject, set()).add(file)
    result.sessions_copied = sum(len(files) for files in new_sessions.values())

    # 2. the tables of the other boxes
    rules = [
        f"- /{system_name}/",
        "+ /*/",
        "+ /*/deleted_sessions.csv",
        "+ /*/subjects.csv",
        "- *",
    ]
    _rsync(destination.path(), str(mirror) + "/", rules, destination)

    # 3. rebuild the global CSVs
    deleted = deleted_sessions_of_all_boxes(own_deleted, project_directory)
    state_path = mirror / STATE_FILE
    previous = _load_state(state_path)
    if previous is None:  # first pass: all of them
        to_rebuild = {s for s in subjects if (sessions_path / s).is_dir()}
    else:
        to_rebuild = set(new_sessions)
        for file in set(deleted) ^ set(previous):
            for subject in subjects:
                if (
                    file.startswith(subject + "_")
                    and (sessions_path / subject / file).exists()
                ):
                    to_rebuild.add(subject)
    for subject in sorted(to_rebuild):
        result.unreadable += rebuild_subject_csv(subject, sessions_directory, deleted)
        result.rebuilt.append(subject)

    # 4. the training state, when the latest session comes from another box
    deleted_set = set(deleted)
    for subject, files in sorted(new_sessions.items()):
        latest = _latest_session(sessions_path / subject, subject, deleted_set)
        if latest is None or latest not in files:
            continue
        box = _read_value(sessions_path / subject / latest, "system_name")
        if not box or box == system_name:
            continue
        row = _subject_row(mirror / box / "subjects.csv", subject)
        if row is None or not row.get("next_settings"):
            continue
        update_subject(
            subject,
            {
                "next_settings": row["next_settings"],
                "next_session_time": row.get("next_session_time", ""),
            },
        )
        result.settings_copied.append(subject)

    _save_state(state_path, deleted)
    return result


def _rsync(
    source: str,
    target: str,
    rules: list[str],
    destination: Destination,
    ignore_existing: bool = False,
) -> list[str]:
    """Copies the files of source allowed by the filter rules to target.

    Returns:
        list[str]: The files copied, relative to target. Empty if the source
        does not exist (nothing synchronized there yet).

    Raises:
        RuntimeError: If rsync fails.
    """
    with tempfile.NamedTemporaryFile("w", suffix=".rules", delete=False) as file:
        file.write("\n".join(rules) + "\n")
        rules_path = file.name
    command = [
        "rsync",
        "-rt",  # recursive, keeping the modification times
        "--prune-empty-dirs",
        "--timeout=30",
        "--out-format=%n",  # print the name of every file copied
        f"--filter=merge {rules_path}",
    ]
    if ignore_existing:
        command.append("--ignore-existing")
    if destination.is_server:
        ssh = "ssh -o ConnectTimeout=10"
        if destination.port is not None:
            ssh += f" -p {destination.port}"
        command += ["-e", ssh]
    command += [source, target]
    try:
        process = subprocess.run(
            command, capture_output=True, text=True, timeout=RSYNC_TIMEOUT_S
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("rsync took too long: " + source) from e
    finally:
        Path(rules_path).unlink()
    if process.returncode == 23 and "No such file or directory" in process.stderr:
        return []
    if process.returncode not in (0, 24):  # 24: files vanished while copying
        raise RuntimeError(
            f"rsync failed ({process.returncode}) from {source}: "
            + process.stderr.strip()
        )
    return [
        line.strip()
        for line in process.stdout.splitlines()
        if line.strip() and not line.strip().endswith("/")
    ]


def _latest_session(directory: Path, subject: str, deleted: set[str]) -> str | None:
    """The filename of the latest session of a subject, not deleted."""
    latest: tuple[str, str] | None = None
    for entry in directory.iterdir():
        file = entry.name
        if (
            file in deleted
            or file == subject + ".csv"
            or file.endswith("_RAW.csv")
            or not file.endswith(".csv")
        ):
            continue
        try:
            key = (session_datetime(file), file)
        except ValueError:
            continue
        if latest is None or key > latest:
            latest = key
    return latest[1] if latest else None


def _read_value(path: Path, column: str) -> str:
    """The value of a column in the first row of a CSV, or ""."""
    try:
        df = pd.read_csv(path, sep=";", nrows=1, dtype=str, keep_default_na=False)
        return str(df[column].iloc[0])
    except Exception:
        return ""


def _read_column(path: Path, column: str) -> set[str]:
    try:
        df = pd.read_csv(path, sep=";", dtype=str, keep_default_na=False)
        return set(df[column])
    except Exception:
        return set()


def _subject_row(path: Path, subject: str) -> dict[str, str] | None:
    """The row of a subject in a subjects.csv, or None."""
    try:
        df = pd.read_csv(path, sep=";", dtype=str, keep_default_na=False)
        rows = df[df["name"] == subject]
    except Exception:
        return None
    if rows.empty:
        return None
    return {str(k): str(v) for k, v in rows.iloc[-1].items()}


def _load_state(path: Path) -> list[str] | None:
    """The deleted sessions in the previous pass, or None if there was none."""
    try:
        return list(json.loads(path.read_text())["deleted"])
    except Exception:
        return None


def _save_state(path: Path, deleted: list[str]) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"deleted": deleted}))
    temporary.replace(path)
