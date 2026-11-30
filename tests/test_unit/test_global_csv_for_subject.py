from pathlib import Path

import pandas as pd

from village.scripts.global_csv_for_subject import main, order_subject_columns


def _write_session(directory, filename):
    (directory / (filename + ".csv")).write_text(
        "date;trial;subject;task;system_name\n" + filename + ";1;C_3;x;village01\n"
    )
    (directory / (filename + "_RAW.csv")).write_text("TRIAL;START\n")


def test_sessions_sorted_by_date_with_underscores_in_names(tmp_path):
    subject_directory = tmp_path / "C_3"
    subject_directory.mkdir()
    for filename in [
        "C_3_S4_1_20261107_222055",
        "C_3_Bpod1Habituation_20261105_090000",
        "C_3_S4_1_20261106_120000",
        "C_3_S4_5_third_condition_20261108_080000",
    ]:
        _write_session(subject_directory, filename)
    (subject_directory / "notes.csv").write_text("not a session\n")

    main("C_3", str(tmp_path), deleted_sessions=["C_3_S4_1_20261106_120000.csv"])

    df = pd.read_csv(subject_directory / "C_3.csv", sep=";")
    assert df["session"].tolist() == [1, 2, 3]
    assert df["date"].tolist() == [
        "C_3_Bpod1Habituation_20261105_090000",
        "C_3_S4_1_20261107_222055",
        "C_3_S4_5_third_condition_20261108_080000",
    ]


# --- helpers for the tests below ---------------------------------------------


def session_df(subject: str, system: str, trials: int, **extra) -> pd.DataFrame:
    """The data of a session as TaskBase saves it (without "session")."""
    data = {
        "date": ["2026-01-01 10:00:00"] * trials,
        "trial": list(range(1, trials + 1)),
        "subject": [subject] * trials,
        "task": ["T"] * trials,
        "system_name": [system] * trials,
        "water": [5] * trials,
        **{key: [value] * trials for key, value in extra.items()},
        "run_mode": ["Auto"] * trials,
    }
    return pd.DataFrame(data)


def save_session(directory: Path, filename: str, df: pd.DataFrame) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    df.to_csv(directory / (filename + ".csv"), header=True, index=False, sep=";")


def add_session_as_task_base(subject_path: Path, df: pd.DataFrame) -> None:
    """Adds a session to the global CSV as TaskBase does at the end of each
    session (village/custom_classes/task_base.py)."""
    df = df.copy()
    try:
        subject_df = pd.read_csv(subject_path, sep=";", low_memory=False)
        df["session"] = [int(subject_df["session"].iloc[-1]) + 1] * df.shape[0]
        subject_df = pd.concat([subject_df, df], sort=True)
    except FileNotFoundError:
        df["session"] = [1] * df.shape[0]
        subject_df = df
    subject_df = order_subject_columns(subject_df)
    subject_df.to_csv(subject_path, header=True, index=False, sep=";")


# --- tests -------------------------------------------------------------------


def test_deleting_the_only_session_removes_the_global_csv(tmp_path):
    """With no sessions left, the subject is like a new one: no global CSV,
    so its next session is number 1."""
    directory = tmp_path / "A"
    save_session(directory, "A_T_20260101_100000", session_df("A", "v1", 3))
    main("A", str(tmp_path))
    assert (directory / "A.csv").exists()

    unreadable = main("A", str(tmp_path), deleted_sessions=["A_T_20260101_100000.csv"])

    assert unreadable == []
    assert not (directory / "A.csv").exists()


def test_deleting_all_the_sessions(tmp_path):
    directory = tmp_path / "A"
    names = ["A_T_20260101_100000", "A_T_20260102_100000"]
    for name in names:
        save_session(directory, name, session_df("A", "v1", 2))
    main("A", str(tmp_path))

    main("A", str(tmp_path), deleted_sessions=[n + ".csv" for n in names])

    assert not (directory / "A.csv").exists()


def test_subject_without_directory(tmp_path):
    assert main("NOBODY", str(tmp_path)) == []
    assert not (tmp_path / "NOBODY").exists()


def test_unreadable_session_is_left_out(tmp_path):
    directory = tmp_path / "A"
    save_session(directory, "A_T_20260101_100000", session_df("A", "v1", 2))
    (directory / "A_T_20260102_100000.csv").write_text("")  # empty: unreadable
    save_session(directory, "A_T_20260103_100000", session_df("A", "v1", 3))

    unreadable = main("A", str(tmp_path))

    assert unreadable == ["A_T_20260102_100000.csv"]
    df = pd.read_csv(directory / "A.csv", sep=";")
    assert df["session"].tolist() == [1, 1, 2, 2, 2]


def test_sessions_of_several_boxes_and_deleted_in_several_boxes(tmp_path):
    """Sessions of two boxes are ordered by date, whatever box they come from,
    and the deleted sessions of both boxes are left out."""
    directory = tmp_path / "A"
    save_session(directory, "A_T_20260101_100000", session_df("A", "v1", 1))
    save_session(directory, "A_T_20260102_100000", session_df("A", "v2", 1))
    save_session(directory, "A_T_20260103_100000", session_df("A", "v1", 1))
    save_session(directory, "A_T_20260104_100000", session_df("A", "v2", 1))
    save_session(directory, "A_T_20260105_100000", session_df("A", "v1", 1))
    deleted_v1 = ["A_T_20260103_100000.csv"]
    deleted_v2 = ["A_T_20260104_100000.csv"]

    main("A", str(tmp_path), deleted_sessions=deleted_v1 + deleted_v2)

    df = pd.read_csv(directory / "A.csv", sep=";")
    assert df["session"].tolist() == [1, 2, 3]
    assert df["system_name"].tolist() == ["v1", "v2", "v1"]


def test_rebuilt_csv_is_the_same_as_the_one_built_session_by_session(tmp_path):
    """Rebuilding from the sessions gives the same file as adding the sessions
    one by one at the end of each session, also when the sessions do not have
    the same columns (a task that changed)."""
    built = tmp_path / "built.csv"
    directory = tmp_path / "A"
    sessions = [
        ("A_T_20260101_100000", session_df("A", "v1", 2)),
        ("A_T_20260102_100000", session_df("A", "v1", 3, reward=1, port="L")),
        ("A_T_20260103_100000", session_df("A", "v2", 1, reward=2)),
    ]
    for name, df in sessions:
        save_session(directory, name, df)
        add_session_as_task_base(built, df)

    main("A", str(tmp_path))

    rebuilt = (directory / "A.csv").read_text()
    assert rebuilt == built.read_text()
    columns = rebuilt.splitlines()[0].split(";")
    assert columns[:7] == [
        "session",
        "date",
        "trial",
        "subject",
        "task",
        "system_name",
        "run_mode",
    ]
    assert columns[7:] == sorted(columns[7:])


def test_order_subject_columns_without_some_priority_columns():
    """Old sessions may not have every priority column (e.g. run_mode)."""
    df = pd.DataFrame(columns=["zeta", "trial", "alpha", "session"])
    assert order_subject_columns(df).columns.tolist() == [
        "session",
        "trial",
        "alpha",
        "zeta",
    ]
