from __future__ import annotations

import csv
import sys
import threading
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from village.custom_classes.training_protocol_base import TrainingProtocolBase
from village.scripts.log import log
from village.scripts.safe_write import write_csv_atomic
from village.scripts.time_utils import time_utils
from village.settings import settings

_WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def convert_active(value: str) -> str:
    """Normalise an 'active' schedule value for storage.

    Accepts the new pipe-separated hour format, legacy hyphen-separated day
    format, ON/OFF variants, and empty strings.
    """
    value = value.strip()
    if not value:
        return "ON"
    if value in ("ON", "On", "on"):
        return "ON"
    if value in ("OFF", "Off", "off"):
        return "OFF"
    if "|" in value:
        return value
    days = [day.strip() for day in value.split("-")]
    if all(day in _WEEKDAYS for day in days):
        return "-".join(days)
    return "OFF"


class Collection:
    """Manages a collection of data entries stored in a CSV file and a pandas DataFrame.

    Attributes:
        name (str): Name of the collection.
        columns (list[str]): List of column names.
        types (list[Type]): List of column data types.
        dict (dict): Dictionary mapping columns to types.
        path (Path): Path to the CSV file.
        df (pd.DataFrame): The data, as a fresh copy on every access (see the
            df property) -- safe to filter/sort/mutate without affecting the
            collection's own data. Internal methods on this class read and
            write the real data through self._df instead.
    """

    # Serializes every change to the collections: the log (events.csv) is
    # written from several threads at once (the main loop, the GUI, the scale,
    # the touchscreen, the sound...). Reentrant: add_entry calls
    # check_split_csv. One lock for all the collections, since writes are rare
    # and short.
    _lock = threading.RLock()

    def __init__(self) -> None:
        """Initializes the Collection."""
        pass

    @property
    def df(self) -> pd.DataFrame:
        """A fresh copy of the underlying DataFrame.

        Always returns a copy, so callers (e.g. a plotting function doing
        `df = collection.df; df = df[df["x"] > 0]`) can never accidentally
        mutate the collection's own data.
        """
        return self._df.copy()

    @df.setter
    def df(self, value: pd.DataFrame) -> None:
        """Replaces the underlying DataFrame with a copy of `value`, so the
        collection is likewise insulated from later changes the caller makes
        to the object they passed in."""
        self._df = value.copy()

    def create_data_collection(
        self, name: str, columns: list[str], types: list[type]
    ) -> None:
        self.name: str = name
        self.columns: list[str] = columns
        self.types: list[type] = types
        self.dict = dict(zip(self.columns, self.types, strict=False))
        filename = name if name.endswith(".csv") else name + ".csv"
        self.path: Path = Path(settings.get("SYSTEM_DIRECTORY")) / filename
        self._df = pd.DataFrame()

        if name != "":
            if not self.path.exists():
                with self.path.open("w", encoding="utf-8") as file:
                    columns_str: str = ";".join(self.columns) + "\n"
                    file.write(columns_str)
            try:
                self._df = pd.read_csv(self.path, dtype=self.dict, sep=";")
            except Exception:
                log.error(
                    "error reading from: " + str(self.path),
                    exception=traceback.format_exc(),
                )
                sys.exit()

    def add_entry(self, entry: list) -> None:
        """Adds a new entry to the collection.

        Args:
            entry (list): The list of values for the new row.
        """
        entry_str = [
            "" if isinstance(e, float) and np.isnan(e) else str(e) for e in entry
        ]
        new_row = pd.DataFrame([entry_str], columns=self.columns)
        new_row = self.convert_df_to_types(new_row)
        with self._lock:
            self._df = pd.concat([self._df, new_row], ignore_index=True)
            with self.path.open("a", encoding="utf-8", newline="") as file:
                csv.writer(file, delimiter=";", lineterminator="\n").writerow(entry_str)
            self.check_split_csv()

    @staticmethod
    def convert_with_default(value, target_type: Any) -> Any:
        """Converts a value to a target type, using defaults for failures.

        Args:
            value: The value to convert.
            target_type (Any): The target type.

        Returns:
            Any: The converted value or a default.
        """
        try:
            return target_type(value)
        except (ValueError, TypeError):
            if target_type is int or target_type is float:
                return 0
            elif target_type is bool:
                return False
            elif target_type is str:
                return ""
            else:
                return value

    def convert_df_to_types(self, df: pd.DataFrame) -> pd.DataFrame:
        """Converts DataFrame columns to the specified types.

        Args:
            df (pd.DataFrame): The DataFrame to convert.

        Returns:
            pd.DataFrame: The converted DataFrame.
        """
        for col, item_type in zip(df.columns, self.types, strict=False):
            df[col] = df[col].apply(
                lambda x, item_type=item_type: self.convert_with_default(x, item_type)
            )
        return df

    def check_split_csv(self) -> None:
        """Checks if the CSV file is too large and splits it if necessary."""
        max_size = 50000
        file_size = 40000
        if len(self._df) > max_size:
            first_rows: pd.DataFrame = self._df.head(file_size)
            date_str: str = time_utils.now_string_for_filename()
            new_filename: str = self.path.stem + "_" + date_str + ".csv"
            directory = Path(settings.get("SYSTEM_DIRECTORY"), "old_events")
            new_path = Path(directory, new_filename)
            directory.mkdir(parents=True, exist_ok=True)
            first_rows.to_csv(new_path, index=False, sep=";")
            last: pd.DataFrame = self._df.tail(len(self._df) - file_size)
            write_csv_atomic(last, self.path, index=False, sep=";")
            self._df = last

    def get_last_entry(self, column: str, value: str) -> pd.Series | None:
        """Gets the last entry matching a specific value in a column.

        Args:
            column (str): The column to search.
            value (str): The value to match.

        Returns:
            Union[pd.Series, None]: The last matching row, or None.
        """
        column_df: pd.DataFrame = self._df[self._df[column].astype(str) == value]
        if not column_df.empty:
            return column_df.iloc[-1]
        return None

    def get_last_entry_name(self, column: str, value: str) -> str | None:
        """Gets the 'name' field of the last entry matching a condition.

        Args:
            column (str): The column to search.
            value (str): The value to match.

        Returns:
            str | None: The name, or None.
        """
        column_df: pd.DataFrame = self._df[self._df[column].astype(str) == value]
        name = None
        if not column_df.empty:
            row = column_df.iloc[-1]
            if row is not None:
                try:
                    name = row["name"]
                except Exception:
                    pass
        return name

    def get_first_entry(self, column: str, value: str) -> pd.Series | None:
        """Gets the first entry matching a specific value in a column.

        Args:
            column (str): The column to search.
            value (str): The value to match.

        Returns:
            Union[pd.Series, None]: The first matching row, or None.
        """
        column_df: pd.DataFrame = self._df[self._df[column].astype(str) == value]
        if not column_df.empty:
            return column_df.iloc[0]
        return None

    def change_last_entry(self, column: str, value: Any) -> None:
        """Updates a value in the last entry of the DataFrame and saves.

        Args:
            column (str): The column to update.
            value (Any): The new value.
        """
        with self._lock:
            self._df.loc[self._df.index[-1], column] = value
            self.save_from_df()

    def update_where(
        self,
        where: dict[str, Any],
        updates: dict[str, Any],
        training: TrainingProtocolBase | None = None,
    ) -> None:
        """Sets `updates` in the rows that have the values in `where`, and saves.

        Done on the current data under the lock, so it never overwrites a
        change made at the same time from another thread (e.g. an edit of the
        tables in the GUI while a session is being saved).

        Args:
            where (dict[str, Any]): The value of each column used to find the
                rows to change.
            updates (dict[str, Any]): The new value of each column to change.
            training (TrainingProtocolBase): Protocol for formatting specific
                fields.
        """
        with self._lock:
            mask = pd.Series(True, index=self._df.index)
            for col, value in where.items():
                mask &= self._df[col] == value
            for col, new_value in updates.items():
                self._df.loc[mask, col] = new_value
            self.save_from_df(training)

    def replace_row(
        self,
        old_row: pd.Series | None,
        new_row: pd.Series | None,
        training: TrainingProtocolBase | None = None,
        check: Callable[[], str] | None = None,
    ) -> str:
        """Replaces, adds or deletes one row, and saves.

        Used by the edits of the tables in the GUI. They are applied to the
        current data under the lock, never by saving the GUI's copy of the
        table, which can be out of date: that would undo what other threads
        saved in the meantime (e.g. the row of a session that just ended).

        Only the cells that differ between old_row and new_row are written. The
        row is found by its content (all its values as they were when the edit
        started), not by its position.

        Args:
            old_row (pd.Series | None): The row as it was, or None to add
                new_row at the end.
            new_row (pd.Series | None): The row as it must be, or None to
                delete old_row.
            training (TrainingProtocolBase): Protocol for formatting specific
                fields.
            check (Callable[[], str] | None): Called under the lock before the
                change: if it returns a reason, nothing is changed.

        Returns:
            str: Empty if the change was saved, otherwise the reason why not.
        """
        with self._lock:
            if check is not None:
                reason = check()
                if reason:
                    return reason
            df = self._df.copy()
            if old_row is None:
                if new_row is None:
                    return ""
                added = new_row.reindex(df.columns).to_frame().T
                df = pd.concat([df, added], ignore_index=True)
            else:
                idx = self._find_row(df, old_row)
                if idx is None:
                    return "The row was changed or deleted in the meantime."
                if new_row is None:
                    df = df.drop(idx).reset_index(drop=True)
                else:
                    for col in df.columns:
                        if col in new_row.index and str(new_row[col]) != str(
                            old_row.get(col)
                        ):
                            df.at[idx, col] = new_row[col]
            if training is None:
                training = TrainingProtocolBase()
            new_df = self.df_from_df(df, training)
            write_csv_atomic(new_df, self.path, index=False, sep=";")
            self._df = new_df
        return ""

    @staticmethod
    def _find_row(df: pd.DataFrame, row: pd.Series) -> Any | None:
        """Returns the index of the first row of df equal to row, or None.

        Compared as text: the row comes from a copy of the same data, so equal
        values have the same text. Each value is converted with str() on both
        sides, so an empty value is "nan" in both: df.astype(str) would leave
        it as NaN (pandas >= 3), and the row would never be found.
        """
        target = [str(row.get(col)) for col in df.columns]
        texts = df.apply(lambda column: column.map(str))
        matches = df.index[(texts == target).all(axis=1)]
        return matches[0] if len(matches) else None

    def save_from_df(self, training: TrainingProtocolBase | None = None) -> None:
        """Saves values from the current DataFrame to the CSV file,
        processing formatting.

        Args:
            training (TrainingProtocolBase): Protocol for formatting specific fields.
        """
        if training is None:
            training = TrainingProtocolBase()
        with self._lock:
            new_df = self.df_from_df(self._df, training)
            write_csv_atomic(new_df, self.path, index=False, sep=";")
            self._df = new_df

    def df_from_df(
        self, df: pd.DataFrame, training: TrainingProtocolBase
    ) -> pd.DataFrame:
        """Processes a DataFrame for saving (formatting dates, enums, etc).

        Args:
            df (pd.DataFrame): The input DataFrame.
            training (TrainingProtocolBase): The training protocol for
                custom formatting.

        Returns:
            pd.DataFrame: The processed DataFrame.
        """
        new_df = self.convert_df_to_types(df)

        if "next_session_time" in new_df.columns:
            new_df["next_session_time"] = pd.to_datetime(
                new_df["next_session_time"], format="mixed", errors="coerce"
            )
            new_df["next_session_time"] = new_df["next_session_time"].fillna(
                time_utils.now().replace(microsecond=0)
            )

        for col in new_df.columns:
            if pd.api.types.is_datetime64_any_dtype(new_df[col]):
                new_df[col] = new_df[col].dt.strftime("%Y-%m-%d %H:%M:%S")

        if "active" in new_df.columns:
            new_df["active"] = new_df["active"].apply(convert_active)

        if "next_settings" in new_df.columns:
            new_df["next_settings"] = new_df["next_settings"].apply(
                training.get_jsonstring_from_jsonstring
            )

        return new_df
