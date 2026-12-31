from __future__ import annotations

import getpass
import logging
import re
import shutil
import traceback
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from matplotlib import pyplot as plt
from matplotlib.figure import Figure
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import QLayout
from scipy.interpolate import PchipInterpolator

from village.classes.enums import Active
from village.scripts.log import log
from village.scripts.time_utils import time_utils
from village.settings import settings


def change_directory_settings(new_path: str) -> None:
    """Update all directory settings based on a new project root path.

    Args:
        new_path (str): The absolute path to the new project root directory.
    """
    system_name = settings.get("SYSTEM_NAME")
    settings.set("PROJECT_DIRECTORY", new_path)
    settings.set("DATA_DIRECTORY", str(Path(new_path, "data")))
    settings.set("SESSIONS_DIRECTORY", str(Path(new_path, "data", "sessions")))
    settings.set("VIDEOS_DIRECTORY", str(Path(new_path, "data", "videos")))
    settings.set("SYSTEM_DIRECTORY", str(Path(new_path, "data", system_name)))
    settings.set("CODE_DIRECTORY", str(Path(new_path, "code")))
    settings.set("MEDIA_DIRECTORY", str(Path(new_path, "media")))

    directory = Path(new_path).name
    sync_destination = settings.get("SYNC_DESTINATION")
    new_value = str(Path(sync_destination, directory + "_data"))
    settings.set("SYNC_DIRECTORY", new_value)


def change_system_directory_settings() -> None:
    """Updates the system directory setting and renames the directory if it changed.

    This handles cases where the SYSTEM_NAME setting might have been updated.
    """
    system_name = settings.get("SYSTEM_NAME")
    data_directory = settings.get("DATA_DIRECTORY")
    old_system_directory = settings.get("SYSTEM_DIRECTORY")
    new_system_directory = str(Path(data_directory, system_name))

    if old_system_directory != new_system_directory:
        try:
            Path(old_system_directory).rename(new_system_directory)
        except Exception:
            logging.warning(
                "Could not rename system directory from %s to %s",
                old_system_directory,
                new_system_directory,
            )

    Path(new_system_directory).mkdir(parents=True, exist_ok=True)
    settings.set("SYSTEM_DIRECTORY", new_system_directory)


def create_directories() -> None:
    """Create all necessary system directories if they do not exist.

    Uses paths defined in the global settings.
    """
    directory = Path(settings.get("PROJECT_DIRECTORY"))
    directory.mkdir(parents=True, exist_ok=True)
    directory = Path(settings.get("DATA_DIRECTORY"))
    directory.mkdir(parents=True, exist_ok=True)
    directory = Path(settings.get("SESSIONS_DIRECTORY"))
    directory.mkdir(parents=True, exist_ok=True)
    directory = Path(settings.get("VIDEOS_DIRECTORY"))
    directory.mkdir(parents=True, exist_ok=True)
    directory = Path(settings.get("SYSTEM_DIRECTORY"))
    directory.mkdir(parents=True, exist_ok=True)
    directory = Path(settings.get("CODE_DIRECTORY"))
    directory.mkdir(parents=True, exist_ok=True)
    directory = Path(settings.get("MEDIA_DIRECTORY"))
    directory.mkdir(parents=True, exist_ok=True)


def create_directories_from_path(p: str) -> bool:
    """Creates a standard directory structure rooted at the given path.

    Args:
        p (str): Root path for the new directory structure.

    Returns:
        bool: True if successful, False if an exception occurred.
    """
    try:
        path = Path(p)
        path.mkdir(parents=True, exist_ok=True)
        data = Path(path, "data")
        data.mkdir(parents=True, exist_ok=True)
        sessions = Path(data, "sessions")
        sessions.mkdir(parents=True, exist_ok=True)
        videos = Path(data, "videos")
        videos.mkdir(parents=True, exist_ok=True)
        system = Path(data, settings.get("SYSTEM_NAME"))
        system.mkdir(parents=True, exist_ok=True)
        code = Path(path, "code")
        code.mkdir(parents=True, exist_ok=True)
        return True
    except Exception:
        return False


# The example code shipped with Village (also shown in the documentation), and
# the image, image with alpha and video its screen stimuli use.
EXAMPLES_DIRECTORY = (
    Path(__file__).resolve().parents[2] / "docs" / "source" / "examples" / "files"
)
EXAMPLES_MEDIA_DIRECTORY = EXAMPLES_DIRECTORY.parent / "media"


def copy_demo_project() -> None:
    """Copies the example code into the default project, the first time Village runs.

    The examples (EXAMPLES_DIRECTORY) are copied into DEFAULT_CODE_DIRECTORY
    (village_projects/demo-village-project/code), and their media files
    (EXAMPLES_MEDIA_DIRECTORY) into the media folder of that project. Only once,
    and only into an empty folder: that code is the user's to edit, so it is
    never overwritten.
    The flag is still called GITHUB_REPOSITORIES_DOWNLOADED because older
    versions downloaded the demo project from GitHub: a system that already
    has it skips this too. If the copy fails, the default project falls back
    to an empty one.
    """
    if settings.get("GITHUB_REPOSITORIES_DOWNLOADED") == Active.ON:
        return
    directory = Path(settings.get("DEFAULT_CODE_DIRECTORY"))
    if directory.exists() and any(directory.iterdir()):
        settings.set("GITHUB_REPOSITORIES_DOWNLOADED", "ON")
        return
    try:
        shutil.copytree(
            EXAMPLES_DIRECTORY,
            directory,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        shutil.copytree(
            EXAMPLES_MEDIA_DIRECTORY, directory.parent / "media", dirs_exist_ok=True
        )
        settings.set("GITHUB_REPOSITORIES_DOWNLOADED", "ON")
        log.info("Example project copied to " + str(directory))
    except Exception:
        log.error(
            "Could not copy the example project from " + str(EXAMPLES_DIRECTORY),
            exception=traceback.format_exc(),
        )
        base_dir = Path("/home", getpass.getuser(), "village_projects")
        change_directory_settings(new_path=str(Path(base_dir, "empty-project")))


_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_ALL_HOURS: frozenset[int] = frozenset(range(24))


def _hours_spec_to_set(spec: str) -> frozenset[int]:
    """Parse a comma-separated hour-range spec into a frozenset of hours.

    Example: "8-11,16-23" -> frozenset({8,9,10,11,16,...,23})
    """
    hours: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            start, end = part.split("-", 1)
            hours.update(range(int(start), int(end) + 1))
        elif part.isdigit():
            hours.add(int(part))
    return frozenset(hours)


def _hours_set_to_spec(hours: frozenset[int] | set[int]) -> str | None:
    """Convert a set of active hours to a compact range spec.

    Returns None if all 24 hours are active (no spec needed).
    Example: {8,9,10,11,16,...,23} -> "8-11,16-23"
    """
    if frozenset(hours) == _ALL_HOURS:
        return None
    if not hours:
        return ""
    sorted_h = sorted(hours)
    ranges = []
    start = end = sorted_h[0]
    for h in sorted_h[1:]:
        if h == end + 1:
            end = h
        else:
            ranges.append(f"{start}-{end}" if start != end else str(start))
            start = end = h
    ranges.append(f"{start}-{end}" if start != end else str(start))
    return ",".join(ranges)


def _parse_schedule(value: str) -> dict[str, frozenset[int]]:
    """Parse a schedule string into {day: frozenset_of_active_hours}.

    Formats:
      "Mon|Tue:8-11,16-23|Wed"  new format (pipe-separated, hour ranges)
      "Mon-Wed-Fri"              legacy format (all 24 hours for each day)
    """
    schedule: dict[str, frozenset[int]] = {}
    if "|" in value or ":" in value:
        parts = value.split("|")
    else:
        parts = [p for p in value.split("-") if p in _DAYS]
    for part in parts:
        if ":" in part:
            day, hours_spec = part.split(":", 1)
            if day in _DAYS:
                schedule[day] = _hours_spec_to_set(hours_spec)
        elif part in _DAYS:
            schedule[part] = _ALL_HOURS
    return schedule


def is_active_regular(value: str) -> bool:
    """Return True if the current calendar day is scheduled as active."""
    if value == "ON":
        return True
    if value == "OFF":
        return False
    today = _DAYS[time_utils.now().weekday()]
    return today in _parse_schedule(value)


def is_active(value: str) -> bool:
    """Return True if the current hour is within the scheduled active hours."""
    if value == "ON":
        return True
    if value == "OFF":
        return False
    now = time_utils.now()
    today = _DAYS[now.weekday()]
    schedule = _parse_schedule(value)
    if today not in schedule:
        return False
    return now.hour in schedule[today]


def is_active_at(value: str, dt: datetime) -> bool:
    """Return True if `value` (ON/OFF/schedule) is scheduled active at `dt`."""
    if value == "ON":
        return True
    if value == "OFF":
        return False
    schedule = _parse_schedule(value)
    day_name = _DAYS[dt.weekday()]
    return day_name in schedule and dt.hour in schedule[day_name]


def build_active_changes(
    active_history_df: pd.DataFrame | None,
) -> dict[str, list[tuple[pd.Timestamp, str]]]:
    """Groups active_history.csv (see log.active_changed) into a per-subject,
    time-sorted list of (timestamp, active_value) changes.
    """
    active_changes: dict[str, list[tuple[pd.Timestamp, str]]] = {}
    if active_history_df is None or active_history_df.empty:
        return active_changes
    changes_df = active_history_df.copy()
    changes_df["date"] = pd.to_datetime(changes_df["date"])
    changes_df = changes_df.sort_values("date")
    for subject_name, group in changes_df.groupby("subject"):
        active_changes[str(subject_name)] = list(
            zip(group["date"], group["active"], strict=False)
        )
    return active_changes


def is_subject_active_during_hour(
    changes: list[tuple[pd.Timestamp, str]],
    hour_start: pd.Timestamp,
    hour_end: pd.Timestamp,
    fallback_value: str,
) -> bool:
    """True if the subject's schedule was active at any point during
    [hour_start, hour_end) -- checked against every distinct schedule value
    that held during that hour: the one already in effect at hour_start, plus
    any changes that happened partway through it. An hour only counts as
    inactive if every one of those values says so for the whole hour.

    Args:
        changes: (timestamp, active_value) pairs for this subject, sorted by
            timestamp ascending -- see build_active_changes().
        hour_start: Start of the hour being checked (inclusive).
        hour_end: End of the hour being checked (exclusive).
        fallback_value: Used only if `changes` is empty (no history at all
            for this subject) -- today's live active value.
    """
    candidates = [value for ts, value in changes if hour_start <= ts < hour_end]

    before = [value for ts, value in changes if ts <= hour_start]
    if before:
        candidates.append(before[-1])
    elif changes:
        # No change recorded before this hour, but we do have later ones --
        # best guess is that the earliest known value already applied.
        candidates.append(changes[0][1])
    else:
        # No history at all for this subject -- fall back to today's value.
        candidates.append(fallback_value)

    return any(is_active_at(value, hour_start) for value in candidates)


def subject_active_every_hour(
    changes: list[tuple[pd.Timestamp, str]],
    fallback_value: str,
    hours: int,
    now: datetime | None = None,
) -> bool:
    """True if this subject's reconstructed schedule was active during every
    one of the last `hours` one-hour buckets ending now.
    """
    now = now or time_utils.now()
    for delta in range(hours):
        hour_end = now - timedelta(hours=delta)
        hour_start = hour_end - timedelta(hours=1)
        if not is_subject_active_during_hour(
            changes, hour_start, hour_end, fallback_value
        ):
            return False
    return True


def delete_all_elements_from_layout(layout: QLayout) -> None:
    """Recursively removes all widgets and sub-layouts from a QLayout.

    Args:
        layout (QLayout): The layout to clear.
    """
    for i in reversed(range(layout.count())):
        layoutItem = layout.itemAt(i)
        if layoutItem is not None:
            if layoutItem.widget() is not None:
                widgetToRemove = layoutItem.widget()
                widgetToRemove.deleteLater()
            else:
                if layoutItem.layout() is not None:
                    delete_all_elements_from_layout(layoutItem.layout())


def validate_subject_name(name: str) -> str | None:
    """Returns an error message if the name is invalid, None if valid."""
    INVALID_CHARS = r"[^a-zA-Z0-9_\-]"
    if not name or not name.strip():
        return "Subject name cannot be empty."
    if re.search(INVALID_CHARS, name):
        text = "Subject names can only contain letters, numbers, "
        text += "underscores (_) and hyphens (-)."
        return text
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "COM1",
        "COM2",
        "COM3",
        "COM4",
        "COM5",
        "COM6",
        "COM7",
        "COM8",
        "COM9",
        "LPT1",
        "LPT2",
        "LPT3",
        "LPT4",
        "LPT5",
        "LPT6",
        "LPT7",
        "LPT8",
        "LPT9",
    }
    if name.upper() in reserved:
        return f"'{name}' is a reserved system name and cannot be used."
    return None


def cell_text(value: Any) -> str:
    """Returns the text of a cell of the tables of the GUI: empty for a missing
    value (NaN, None, pd.NA), str(value) for anything else.

    The data of the session in progress is in memory, where the cells of the
    states, the events and ordered_list_of_events are lists: they are shown as
    text, as they are saved in the CSV. pd.isna is only asked about single
    values: for a list it answers element by element, not for the cell.
    """
    if pd.api.types.is_scalar(value) and pd.isna(value):
        return ""
    return str(value)


# not used function
def reformat_trial_data(
    data: dict, date: str, trial: int, subject: str, task: str, system_name: str
) -> dict:
    """Reformats raw trial data into a flattened dictionary structure.

    Args:
        data (dict): Raw data dictionary containing events and states.
        date (str): Date string.
        trial (int): Trial number.
        subject (str): Subject identifier.
        task (str): Task identifier.
        system_name (str): System name.

    Returns:
        dict: Flattened dictionary including formatted start/end times.
    """

    output = {
        "date": date,
        "trial": trial,
        "subject": subject,
        "task": task,
        "system_name": system_name,
        "TRIAL_START": data["TRIAL_START"],
        "TRIAL_END": max(
            [max(timestamps) for timestamps in data["Events timestamps"].values()]
        ),
    }

    for event, timestamps in data["Events timestamps"].items():
        output[f"{event}_START"] = ",".join(map(str, timestamps))

    for state, intervals in data["States timestamps"].items():
        starts = [start for start, _ in intervals]
        ends = [end for _, end in intervals]
        output[f"STATE_{state}_START"] = ",".join(map(str, starts))
        output[f"STATE_{state}_END"] = ",".join(map(str, ends))

    useful_keys = data.keys() - {
        "Events timestamps",
        "States timestamps",
        "ordered_list_of_events",
    }

    output.update({key: data[key] for key in useful_keys})

    return output


# not used function
def transform_raw_to_clean(df: pd.DataFrame) -> pd.DataFrame:
    """Transforms raw Bpod trial data into a clean, wide-format DataFrame.

    Processes MSG, START, and END columns to create specific start/end columns
    for each message type.

    Args:
        df (pd.DataFrame): Raw input DataFrame.

    Returns:
        pd.DataFrame: Cleaned and pivoted DataFrame.
    """

    def make_list(x) -> Any | float | str:
        if x.size <= 1:
            return x
        elif x.isnull().all():
            return np.nan
        else:
            return ",".join([str(x.iloc[i]) for i in range(len(x))])

    df0 = df
    df0["idx"] = range(1, len(df0) + 1)
    df1 = df0.set_index("idx")
    df2 = df1.pivot_table(
        index="TRIAL", columns="MSG", values=["START", "END"], aggfunc=make_list
    )

    df3 = df1.pivot_table(
        index="TRIAL",
        columns="MSG",
        values="VALUE",
        aggfunc=lambda x: x if x.size == 1 else x.iloc[0],
    )
    df4 = pd.concat([df2, df3], axis=1, sort=False)

    columns_to_drop = [
        item
        for item in df4.columns
        if isinstance(item, tuple)
        and (item[1].startswith("Tup") or item[1].startswith("_Transition"))
    ]
    df4.drop(columns=columns_to_drop, inplace=True)

    columns_to_drop2 = [
        col
        for col in df4.columns
        if isinstance(col, str)
        and (col.startswith("Tup") or col.startswith("_Transition"))
    ]
    df4.drop(columns=columns_to_drop2, inplace=True)

    df4.columns = [
        item[1] + "_" + item[0] if isinstance(item, tuple) else item
        for item in df4.columns
    ]

    df4.replace("", np.nan, inplace=True)
    df4.dropna(subset=["TRIAL_END"], inplace=True)
    df4["trial"] = range(1, len(df4) + 1)

    list_of_columns = df4.columns

    start_list = [item for item in list_of_columns if item.endswith("_START")]
    end_list = [item for item in list_of_columns if item.endswith("_END")]
    other_list = [
        item
        for item in list_of_columns
        if item not in start_list and item not in end_list
    ]

    states_list = []
    for item in start_list:
        states_list.append(item)
        for item2 in end_list:
            if item2.startswith(item[:-5]):
                states_list.append(item2)

    new_list = [
        "date",
        "trial",
        "subject",
        "task",
        "system_name",
        "TRIAL_START",
        "TRIAL_END",
    ]
    new_list += states_list + other_list
    new_list = pd.Series(new_list).drop_duplicates().tolist()

    df4 = df4[new_list]

    return df4


def same_disk(path: str | Path, other: str | Path) -> bool:
    """Whether `path` is on the same disk (filesystem) as `other`.

    `path` does not need to exist yet: its nearest existing parent is used, so
    a backup path on an external drive that is not mounted is correctly found
    to be on the same disk as the data (the microSD card).

    Args:
        path (str | Path): The path to check, e.g. a backup destination.
        other (str | Path): An existing path, e.g. the data directory.

    Returns:
        bool: True if both are on the same filesystem.
    """
    existing = Path(path)
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    return existing.stat().st_dev == Path(other).stat().st_dev


def setup_logging(logs_subdirectory: str) -> tuple[str, logging.FileHandler]:
    """Configure the logging system to write to a timestamped file.
    Creates the log directory if needed, resets existing handlers, and suppresses
    verbose logs from external libraries (urllib3, telegram, etc.).

    Args:
        logs_subdirectory (str): The name of the subdirectory in the system folder
            where logs should be stored.

    Returns:
        tuple[str, logging.FileHandler]: A tuple containing the log filename and
            the created FileHandler instance.
    """
    data_dir = settings.get("SYSTEM_DIRECTORY")
    logs_dir = Path(data_dir, logs_subdirectory)

    # Create logs directory if it doesn't exist
    logs_dir.mkdir(parents=True, exist_ok=True)

    # Setup logging with timestamp
    timestamp = time_utils.now_string_for_filename()
    log_filename = str(logs_dir / f"{timestamp}.log")

    # Reset root logger to prevent duplicate logs
    for handler in logging.root.handlers[:]:
        logging.root.removeHandler(handler)

    # Create File Handler
    file_handler = logging.FileHandler(log_filename)
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    )

    # Configure root logger
    logger = logging.getLogger()
    logger.setLevel(logging.INFO)
    logger.addHandler(file_handler)

    # Suppress unwanted logs from external modules
    for unwanted_logger in [
        "urllib3",
        "requests",
        "telegram",
        "telegram.request",
        "telegram.request.BaseRequest",
        "telegram.request.HTTPXRequest",
        "telegram.ext",
        "httpx",
    ]:
        log = logging.getLogger(unwanted_logger)
        log.setLevel(logging.WARNING)
        log.propagate = False  # Prevents logs from bubbling up to the root logger

    return log_filename, file_handler


def has_low_disk_space(threshold_gb=10) -> bool:
    """Checks if the root partition has low disk space.

    Args:
        threshold_gb (int, optional): The threshold in GB. Defaults to 10.

    Returns:
        bool: True if free space is below the threshold, False otherwise.
    """
    total, used, free = shutil.disk_usage("/")
    free_gb = free / (1024**3)
    return free_gb < threshold_gb


def interpolate(x: Any, y: Any, points: int = 100) -> tuple[np.ndarray, np.ndarray]:
    """Perform PCHIP interpolation on specific data points.

    Sorts the data, averages y-values for duplicate x-values, and generates
    interpolated points.

    Args:
        x (Any): Input x coordinates (array-like).
        y (Any): Input y coordinates (array-like).
        points (int, optional): Number of interpolated points to generate. Default: 100.

    Returns:
        tuple[np.ndarray, np.ndarray]: A tuple (x_fit, y_fit) of interpolated arrays,
        or (None, None) if insufficient data points.
    """
    x = np.asarray(x)
    y = np.asarray(y)

    order = np.argsort(x)
    x_sorted = x[order]
    y_sorted = y[order]

    x_unique, indices = np.unique(x_sorted, return_inverse=True)
    y_avg = np.zeros_like(x_unique, dtype=float)

    for i in range(len(x_unique)):
        y_avg[i] = y_sorted[indices == i].mean()

    if len(x_unique) < 2:
        return None, None

    f = PchipInterpolator(x_unique, y_avg)

    x_fit = np.linspace(min(x_unique), max(x_unique), points)
    y_fit = f(x_fit)

    return x_fit, y_fit


def get_x_value_interp(x: Any, y: Any, y_target: float) -> float | None:
    """Find the x-value corresponding to a target y-value using interpolation.

    Useful for finding thresholds (e.g., x value where y crosses 50%).

    Args:
        x (Any): Input x coordinates.
        y (Any): Input y coordinates.
        y_target (float): The target y value to search for.

    Returns:
        float | None: The estimated x value, or None if the target is out of range
        or interpolation fails.
    """

    if y_target < np.min(y) or y_target > np.max(y):
        return None

    x_fit, y_fit = interpolate(x, y, points=1000)

    if x_fit is None:
        return None

    if y_target < np.min(y_fit) or y_target > np.max(y_fit):
        return None

    diffs = np.abs(y_fit - y_target)
    best_idx = int(np.argmin(diffs))

    return round(float(x_fit[best_idx]), 5)


def create_pixmap(fig: Figure) -> QPixmap:
    """Creates a QPixmap from a matplotlib Figure.

    Args:
        fig (Figure): The matplotlib figure.

    Returns:
        QPixmap: The generated QPixmap, or an empty QPixmap if an error occurs.
    """
    try:
        buf = BytesIO()
        fig.savefig(buf, format="png")
        buf.seek(0)
        pixmap = QPixmap()
        pixmap.loadFromData(buf.getvalue())
        plt.close(fig)
        return pixmap
    except Exception:
        return QPixmap()
