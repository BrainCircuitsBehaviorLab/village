from pathlib import Path

import pandas as pd

from village.scripts.safe_write import write_csv_atomic

# The first columns of the global CSV of a subject, in this order; the rest
# follow in alphabetical order.
PRIORITY_COLUMNS = [
    "session",
    "date",
    "trial",
    "subject",
    "task",
    "system_name",
    "run_mode",
]


def order_subject_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Orders the columns of the global CSV of a subject.

    Used both when a session is added to it (TaskBase) and when it is rebuilt
    from the sessions (main below), so both give the same file.

    Args:
        df (pd.DataFrame): The data of the subject.

    Returns:
        pd.DataFrame: The same data, with the PRIORITY_COLUMNS first (those
        present) and then the others in alphabetical order.
    """
    first = [col for col in PRIORITY_COLUMNS if col in df.columns]
    rest = sorted(col for col in df.columns if col not in PRIORITY_COLUMNS)
    return df[first + rest]


def session_datetime(filename: str) -> str:
    """Extracts the date and time from a session filename.

    The filename is {subject}_{task}_{YYYYMMDD}_{HHMMSS}.csv: the date and
    time are taken from the end, so a subject or task name with underscores
    (e.g. the task S4_1) does not move them.

    Args:
        filename (str): The session filename.

    Returns:
        str: The date and time, YYYYMMDDHHMMSS.

    Raises:
        ValueError: If the filename does not end with a date and a time.
    """
    parts = Path(filename).stem.rsplit("_", 2)
    if len(parts) != 3 or not (
        len(parts[1]) == 8
        and parts[1].isdigit()
        and len(parts[2]) == 6
        and parts[2].isdigit()
    ):
        raise ValueError("Not a session filename: " + filename)
    return parts[1] + parts[2]


def main(
    subject: str, sessions_directory: str, deleted_sessions: list[str] | None = None
) -> list[str]:
    """Rebuilds the global CSV of a subject ({subject}.csv) from its session
    CSVs, leaving out the deleted sessions.

    The sessions are numbered in order of date. If no session is left, the
    global CSV is removed: the subject is then like one without sessions, and
    its next session is number 1.

    Args:
        subject (str): The name of the subject.
        sessions_directory (str): The directory with a directory per subject.
        deleted_sessions (list[str]): Session filenames to leave out.

    Returns:
        list[str]: The session files that could not be read, left out.
    """
    deleted = set(deleted_sessions or [])
    subject_directory = Path(sessions_directory, subject)
    final_name = subject + ".csv"
    final_path = subject_directory / final_name

    sessions: list[tuple[str, str]] = []  # (datetime, filename)
    if subject_directory.is_dir():
        for entry in subject_directory.iterdir():
            file = entry.name
            if (
                file in deleted
                or file == final_name
                or file.endswith("_RAW.csv")
                or not file.endswith(".csv")
            ):
                continue
            try:
                sessions.append((session_datetime(file), file))
            except ValueError:
                pass  # not a session file
    sessions.sort()

    dfs: list[pd.DataFrame] = []
    unreadable: list[str] = []
    for _, file in sessions:
        try:
            df = pd.read_csv(subject_directory / file, sep=";", low_memory=False)
        except Exception:
            unreadable.append(file)
            continue
        if df.empty:
            unreadable.append(file)
            continue
        df["session"] = len(dfs) + 1
        dfs.append(df)

    if not dfs:
        final_path.unlink(missing_ok=True)
        return unreadable

    final_df = order_subject_columns(pd.concat(dfs, sort=True))
    write_csv_atomic(final_df, final_path, header=True, index=False, sep=";")
    return unreadable


if __name__ == "__main__":
    import fire

    fire.Fire(main)
