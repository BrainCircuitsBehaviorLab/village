from __future__ import annotations

import copy
import json
import traceback
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import cv2
import numpy as np
import pandas as pd
from pandas import DataFrame
from PyQt5.QtCore import (
    QAbstractTableModel,
    QEvent,
    QModelIndex,
    Qt,
    QTimer,
    QVariant,
    pyqtSignal,
)
from PyQt5.QtGui import QBrush, QColor, QFont, QImage, QPixmap
from PyQt5.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QAbstractScrollArea,
    QApplication,
    QCheckBox,
    QDateTimeEdit,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedLayout,
    QTableView,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from village.classes.collection import Collection
from village.classes.enums import DataTable, State
from village.custom_classes.calibration_base import CalibrationBase
from village.custom_classes.training_protocol_base import TrainingProtocolBase
from village.gui.layout import Layout
from village.manager import manager
from village.plots.temperatures_plot import temperatures_plot
from village.plots.weights_plot import weights_plot
from village.scripts import utils
from village.scripts.global_csv_for_subject import main as global_csv_for_subject_script
from village.scripts.log import log
from village.scripts.multi_box_sync import deleted_sessions_of_all_boxes
from village.scripts.time_utils import time_utils
from village.settings import settings

if TYPE_CHECKING:
    from village.gui.gui_window import GuiWindow

# When jumping to a moment in a video, start this many seconds before it, to
# see what led to it.
EVENT_VIDEO_CONTEXT_S = 5
SESSION_VIDEO_CONTEXT_S = 5


def frame_from_video_csv(video_path: str, timestamp: float) -> int | None:
    """Finds the frame of a video recorded at a given time.

    Every recorded frame has one row, with its timestamp, in the CSV saved
    next to the video (same name, .csv), so the row number is the frame number
    in the video. Unlike seconds * fps, this is not thrown off by dropped
    frames, camera restarts, the video starting before the first trial or the
    fps the file declares.

    Args:
        video_path (str): The path to the video.
        timestamp (float): The time to find (same clock as the CSV timestamps).

    Returns:
        int | None: The frame number, or None if the CSV is missing or does not
        cover that time.
    """
    try:
        timestamps = pd.read_csv(
            Path(video_path).with_suffix(".csv"), sep=";", usecols=["timestamp"]
        )["timestamp"].to_numpy(dtype=float)
    except Exception:
        return None
    if len(timestamps) == 0 or timestamp > timestamps[-1] + 1:
        return None
    index = int(np.searchsorted(timestamps, timestamp))
    return min(index, len(timestamps) - 1)


class _Edit:
    """The edit of the tables in progress (only one at a time: its windows are
    modal, and a cell edited in place closes as soon as the focus leaves it)."""

    open = False
    subjects: list[str] = []  # the subjects of the edited row
    closed_by_state = False  # closed because the state stopped allowing it


def _names_problem(df: pd.DataFrame) -> str:
    """What is wrong with the names of the subjects table, or "" if nothing:
    the table cannot be left like that (by hand; it is left when the GUI
    returns to Main after a time without activity, and it was saved like
    that)."""
    if df["name"].duplicated().any():
        return "There are repeated names in the subjects table."
    if df["name"].str.strip().eq("").any():
        return "There are empty names in the subjects table."
    return ""


def _row_subjects(row: pd.Series | None) -> list[str]:
    """Returns the subject a row of the current table belongs to, as a list
    (empty for the tables that are not about a subject)."""
    if row is None:
        return []
    if manager.table == DataTable.SUBJECTS:
        column = "name"
    elif manager.table == DataTable.SESSIONS_SUMMARY:
        column = "subject"
    else:
        return []
    value = row.get(column)
    if value is None or pd.isna(value) or str(value).strip() == "":
        return []
    return [str(value)]


def _row_at(df: pd.DataFrame, position: int) -> pd.Series:
    """Returns a row keeping each value's own type (df.iloc would turn the ints
    into floats in a table with only numeric columns), so it can be found
    again in the collection by its content (see Collection.replace_row)."""
    return pd.Series(
        {col: df.iat[position, i] for i, col in enumerate(df.columns)}, dtype=object
    )


def _edit_blocked_reason(subjects: list[str]) -> str:
    """Returns why the current table cannot be edited now, or "" if it can.

    In WAIT (MANUAL_MODE while the edit is open) everything can be edited.
    While a session is running (see State.can_edit_data_in_session), the
    subjects and sessions tables, except the rows of the subject in the box.

    Args:
        subjects (list[str]): The subjects of the edited row.
    """
    state = manager.state
    if state.can_edit_data() or state == State.MANUAL_MODE:
        return ""  # MANUAL_MODE: the edit started in WAIT
    if not state.can_edit_data_in_session():
        return (
            "Wait until the session is saved or the synchronization is complete"
            + " before editing the tables."
        )
    if manager.table not in (DataTable.SUBJECTS, DataTable.SESSIONS_SUMMARY):
        return (
            "While a session is running, only the subjects and the sessions can"
            + " be edited."
        )
    current = manager.subject.name
    if current in subjects:
        return (
            current + " is in the box: its data cannot be edited until it is back home."
        )
    return ""


def _begin_edit(parent: QWidget | None, subjects: list[str]) -> bool:
    """Starts an edit of the current table, if the state allows it.

    In WAIT the state changes to MANUAL_MODE, so no session can start while
    the edit is open. While a session is running the state is not changed: the
    edit is closed if the session starts to be saved (see
    DfLayout.close_edit_if_not_allowed).

    Args:
        parent (QWidget | None): The parent of the message if it is not allowed.
        subjects (list[str]): The subjects of the edited row.

    Returns:
        bool: True if the edit can start. Every edit started must call
        _end_edit when it finishes.
    """
    reason = _edit_blocked_reason(subjects)
    if reason:
        QMessageBox.information(parent, "EDIT", reason)
        return False
    if manager.state == State.WAIT:
        manager.state = State.MANUAL_MODE
    _Edit.open = True
    _Edit.subjects = subjects
    _Edit.closed_by_state = False
    return True


def _end_edit() -> None:
    """Ends the edit of the tables (saved, cancelled or closed).

    Goes back to WAIT only from MANUAL_MODE: any other state is left alone, so
    it never overwrites a session.
    """
    if not _Edit.open:
        return
    _Edit.open = False
    if manager.state == State.MANUAL_MODE:
        manager.state = State.WAIT
    if _Edit.closed_by_state:
        _Edit.closed_by_state = False
        # Shown once the edit window is closed, not from inside its closing
        QTimer.singleShot(
            0,
            lambda: QMessageBox.information(
                None,
                "EDIT",
                "The session is being saved: the edit was closed and the change"
                + " was not saved.",
            ),
        )


def _table_collection() -> tuple[Collection | None, TrainingProtocolBase | None]:
    """Returns the collection of the current table, and the training protocol
    used to format it when it is saved."""
    match manager.table:
        case DataTable.SUBJECTS:
            return manager.subjects, manager.training
        case DataTable.SESSIONS_SUMMARY:
            return manager.sessions_summary, None
        case DataTable.TEMPERATURES:
            return manager.temperatures, None
        case str():
            return _get_calibration_by_name(manager.table), None
    return None, None


def _commit_row(
    old_row: pd.Series | None, new_row: pd.Series | None, subjects: list[str]
) -> str:
    """Saves an edit of one row of the current table (see
    Collection.replace_row), checking again under the lock that the state still
    allows it: a session cannot start to be saved halfway through, and nothing
    is changed if it already started.

    Args:
        old_row (pd.Series | None): The row as it was, or None to add new_row.
        new_row (pd.Series | None): The row as it must be, or None to delete it.
        subjects (list[str]): The subjects of the row (before and after).

    Returns:
        str: Empty if the change was saved, otherwise the reason why not.
    """
    collection, training = _table_collection()
    if collection is None:
        return "This table cannot be edited."
    try:
        return collection.replace_row(
            old_row, new_row, training, check=lambda: _edit_blocked_reason(subjects)
        )
    except Exception:
        log.error(
            "Error saving the changes in the table", exception=traceback.format_exc()
        )
        return "Error saving the changes in the table."


def _warn_not_saved(parent: QWidget | None, reason: str) -> None:
    QMessageBox.warning(parent, "EDIT", reason + "\n\nThe change was not saved.")


def _training_for_editing() -> TrainingProtocolBase:
    """Returns a copy of the training protocol with its own settings, to edit
    the next settings of a subject. manager.training must not be used: during
    a session its settings are the very object the task is using."""
    training = copy.copy(manager.training)
    training.settings = copy.deepcopy(manager.training.default_settings)
    return training


def _get_calibration_by_name(name: str) -> CalibrationBase | None:
    for cal in vars(manager.calibrations).values():
        if isinstance(cal, CalibrationBase) and cal.display_name == name:
            return cal
    return None


class TableView(QTableView):
    """Custom QTableView with enhanced event handling."""

    def __init__(self, model: Table | None = None) -> None:
        """Initializes the TableView.

        Args:
            model (Table | None, optional): The data model for the table.
                Defaults to None.
        """
        super().__init__()
        if model is not None:
            self.setModel(model)
        self.setEditTriggers(QAbstractItemView.DoubleClicked)

    def closeEditor(self, editor, hint) -> None:
        """Ends the edit of a cell edited in place (accepted or cancelled).

        The edit stays open (MANUAL_MODE if it started in WAIT) while the cell
        editor is open.
        """
        super().closeEditor(editor, hint)
        _end_edit()

    def _model(self) -> Table:
        """Returns the casted Table model.

        Raises:
            RuntimeError: If the model is not an instance of Table.

        Returns:
            Table: The table model.
        """
        m = self.model()
        if not isinstance(m, Table):
            raise RuntimeError("TableView requires a Table model")
        return cast(Table, m)

    def show_text_dialog(self, text: str) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("")
        layout = QVBoxLayout(dialog)

        text_edit = QTextEdit()
        text_edit.setReadOnly(True)
        text_edit.setPlainText(text)
        layout.addWidget(text_edit)

        btn = QPushButton("OK")
        btn.clicked.connect(dialog.accept)
        layout.addWidget(btn)

        dialog.resize(500, 400)
        dialog.exec_()

    def mousePressEvent(self, event) -> None:
        """Clear selection when clicking on empty space in the table."""
        index = self.indexAt(event.pos())
        if not index.isValid():
            sel_model = self.selectionModel()
            if sel_model is not None:
                sel_model.clearSelection()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        index: QModelIndex = self.indexAt(event.pos())
        if not index.isValid():
            super().mouseDoubleClickEvent(event)
            return

        model = self._model()
        editable = bool(model.flags(index) & Qt.ItemIsEditable)
        column_name = model.headerData(index.column(), Qt.Horizontal, Qt.DisplayRole)

        if manager.table == DataTable.SUBJECTS and editable:
            self.edit_subject_cell(index, column_name, event)
        elif manager.table == DataTable.SESSIONS_SUMMARY and editable:
            if column_name == "settings":
                self.edit_session_observations(index)
            else:
                text = str(index.data())
                text = text.replace("  |  ", "\n")
                QMessageBox.information(self, "", text)
        elif manager.table == DataTable.SUBJECTS:
            super().mouseDoubleClickEvent(event)
        else:
            row = index.row()
            lines = []
            for col in range(model.columnCount()):
                header = model.headerData(col, Qt.Horizontal, Qt.DisplayRole)
                value = str(model.data(model.index(row, col), Qt.DisplayRole))
                value = value.replace("  |  ", "\n  ")
                lines.append(f"{header}: {value}")
            self.show_text_dialog("\n".join(lines))
            try:
                self.clearSelection()
            except RuntimeError:
                return

    def edit_subject_cell(self, index: QModelIndex, column_name: str, event) -> None:
        """Edits a cell of the subjects table: with a dialog (next_settings,
        next_session_time, active) or in place (the other columns)."""
        model = self._model()
        subjects = _row_subjects(_row_at(model.df, index.row()))
        if not _begin_edit(self, subjects):
            return
        current_value = cast(str, model.data(index, Qt.DisplayRole))

        if column_name in ("next_settings", "next_session_time", "active"):
            try:
                new_value: str | None
                if column_name == "next_settings":
                    new_value = model.layout_parent.edit_next_settings(current_value)
                elif column_name == "next_session_time":
                    new_value = model.layout_parent.edit_next_session_time(
                        current_value
                    )
                else:
                    new_value = self.select_days(current_value)
                if new_value is not None and new_value != current_value:
                    model.setData(index, new_value, Qt.EditRole)
            finally:
                _end_edit()
            return

        old_value = current_value.strip()
        if old_value not in ("", "nan", "0", "0.0"):
            text = (
                "If this subject already has recorded sessions, "
                + "modifying this value may lead to inconsistencies in "
                + "the data. Are you sure you want to modify this value?"
            )
            reply = QMessageBox.question(
                self,
                "Confirm edit",
                text,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                _end_edit()
                return
        # Opens the cell editor and returns at once: the change is saved when
        # it is accepted (Table.setData), and the edit ends when the editor
        # closes (closeEditor)
        try:
            super().mouseDoubleClickEvent(event)
        except RuntimeError:
            _end_edit()
            return
        if self.state() != QAbstractItemView.EditingState:
            _end_edit()  # no editor was opened

    def edit_session_observations(self, index: QModelIndex) -> None:
        """Edits the observations of a session (in its settings), in the
        sessions table and in the session's json file."""
        model = self._model()
        row = _row_at(model.df, index.row())
        if not _begin_edit(self, _row_subjects(row)):
            return
        try:
            parent = model.layout_parent
            current_value = cast(str, model.data(index, Qt.DisplayRole))
            new_value = parent.edit_task_settings(current_value, True)
            if new_value == current_value or not model.setData(
                index, new_value, Qt.EditRole
            ):
                return
            # new_value is already a JSON string: written as is, like the
            # task writes it
            json_path = parent.get_paths_from_sessions_summary_row(row)[2]
            try:
                with Path(json_path).open("w") as file:
                    file.write(new_value)
            except Exception:
                log.error(
                    "Error trying to modify the json file",
                    exception=traceback.format_exc(),
                )
        finally:
            _end_edit()

    def select_days(self, current_value: str) -> str | None:
        """Opens the dialog to select the active days and hours.

        Returns:
            str | None: The selection, or None if it was cancelled.
        """
        dialog = DaysSelectionDialog(self, current_value)
        if dialog.exec_() == QDialog.Accepted:
            return dialog.getSelection() or None
        return None


class DaysSelectionDialog(QDialog):
    """Dialog for selecting active days with hourly resolution."""

    DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    DAY_LABELS = [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ]
    _BTN_W, _BTN_H = 24, 22
    _DAY_COL_WIDTH = 85
    # Alternating backgrounds / active colors (even / odd hour)
    _GROUP_BG = ["#e0e0e0", "#d0d0d0"]
    _GROUP_ACTIVE = ["#6ab0f0", "#5ba0e0"]
    _GROUP_ACTIVE_BORDER = ["#4a90d0", "#3a80c0"]

    def __init__(self, parent=None, current_value=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Select Active Days and Hours")

        main_layout = QVBoxLayout(self)

        self.days_checkboxes: dict[str, QCheckBox] = {}
        self.hour_buttons: dict[str, list[QPushButton]] = {}

        grid = QGridLayout()
        grid.setHorizontalSpacing(1)
        grid.setVerticalSpacing(3)

        # Header row: labels 0–23
        corner = QLabel("")
        corner.setFixedWidth(self._DAY_COL_WIDTH)
        grid.addWidget(corner, 0, 0)
        for hour in range(24):
            lbl = QLabel(str(hour))
            lbl.setFixedWidth(self._BTN_W)
            lbl.setAlignment(Qt.AlignCenter)
            grid.addWidget(lbl, 0, hour + 1)

        # Day rows
        for row_idx, (day, label) in enumerate(
            zip(self.DAYS, self.DAY_LABELS, strict=False)
        ):
            day_cb = QCheckBox(label)
            day_cb.setFixedWidth(self._DAY_COL_WIDTH)
            grid.addWidget(day_cb, row_idx + 1, 0)

            buttons: list[QPushButton] = []
            for hour in range(24):
                idx = hour % 2
                bg = self._GROUP_BG[idx]
                active_bg = self._GROUP_ACTIVE[idx]
                active_border = self._GROUP_ACTIVE_BORDER[idx]
                btn = QPushButton()
                btn.setCheckable(True)
                btn.setChecked(False)
                btn.setFixedSize(self._BTN_W, self._BTN_H)
                btn.setToolTip(f"{hour}:00")
                btn.setStyleSheet(
                    f"QPushButton:checked"
                    f"{{ background-color:{active_bg};"
                    f" border:1px solid {active_border}; }}"
                    f"QPushButton:!checked"
                    f"{{ background-color:{bg}; border:1px solid #aaaaaa; }}"
                )
                grid.addWidget(btn, row_idx + 1, hour + 1)
                buttons.append(btn)
                btn.clicked.connect(lambda checked, d=day: self._on_hour_clicked(d))

            self.days_checkboxes[day] = day_cb
            self.hour_buttons[day] = buttons
            day_cb.toggled.connect(
                lambda checked, d=day: self._on_day_toggled(d, checked)
            )

        main_layout.addLayout(grid)

        self.on_checkbox = QCheckBox("ON")
        self.off_checkbox = QCheckBox("OFF")
        main_layout.addWidget(self.on_checkbox)
        main_layout.addWidget(self.off_checkbox)

        self.on_checkbox.toggled.connect(self.toggle_on)
        self.off_checkbox.toggled.connect(self.toggle_off)

        if current_value:
            self.set_initial_values(current_value)
        else:
            self.off_checkbox.setChecked(True)

        btns_layout = QHBoxLayout()
        self.btn_ok = QPushButton("SAVE")
        self.btn_cancel = QPushButton("CANCEL")
        btns_layout.addWidget(self.btn_ok)
        btns_layout.addWidget(self.btn_cancel)
        main_layout.addLayout(btns_layout)

        self.btn_ok.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)

    def _block_global(self, block: bool) -> None:
        self.on_checkbox.blockSignals(block)
        self.off_checkbox.blockSignals(block)
        for cb in self.days_checkboxes.values():
            cb.blockSignals(block)

    def _exit_global_mode(self) -> None:
        """Uncheck ON/OFF when entering custom schedule mode."""
        self.on_checkbox.blockSignals(True)
        self.off_checkbox.blockSignals(True)
        self.on_checkbox.setChecked(False)
        self.off_checkbox.setChecked(False)
        self.on_checkbox.blockSignals(False)
        self.off_checkbox.blockSignals(False)

    def _on_hour_clicked(self, day: str) -> None:
        self._exit_global_mode()
        any_active = any(btn.isChecked() for btn in self.hour_buttons[day])
        self.days_checkboxes[day].blockSignals(True)
        self.days_checkboxes[day].setChecked(any_active)
        self.days_checkboxes[day].blockSignals(False)

    def _set_day_hours(self, day: str, active_hours: frozenset[int]) -> None:
        for hour, btn in enumerate(self.hour_buttons[day]):
            btn.setChecked(hour in active_hours)

    def _on_day_toggled(self, day: str, checked: bool) -> None:
        self._exit_global_mode()
        hours = utils._ALL_HOURS if checked else frozenset()
        self._set_day_hours(day, hours)

    def _set_all_hours(self, active: bool) -> None:
        hours = utils._ALL_HOURS if active else frozenset()
        for day in self.DAYS:
            self._set_day_hours(day, hours)

    def toggle_on(self) -> None:
        self._block_global(True)
        if self.on_checkbox.isChecked():
            self.off_checkbox.setChecked(False)
            for cb in self.days_checkboxes.values():
                cb.setChecked(True)
            self._set_all_hours(True)
        self._block_global(False)

    def toggle_off(self) -> None:
        self._block_global(True)
        if self.off_checkbox.isChecked():
            self.on_checkbox.setChecked(False)
            for cb in self.days_checkboxes.values():
                cb.setChecked(False)
            self._set_all_hours(False)
        self._block_global(False)

    def set_initial_values(self, value: str) -> None:
        if value == "ON":
            self.on_checkbox.setChecked(True)
            for cb in self.days_checkboxes.values():
                cb.setChecked(True)
            self._set_all_hours(True)
        elif value == "OFF" or value == "":
            self.off_checkbox.setChecked(True)
        else:
            self._block_global(True)
            schedule = utils._parse_schedule(value)
            for day in self.DAYS:
                active_hours = schedule.get(day, frozenset())
                self._set_day_hours(day, active_hours)
                self.days_checkboxes[day].setChecked(bool(active_hours))
            self._block_global(False)

    def getSelection(self) -> str | None:
        if self.on_checkbox.isChecked():
            return "ON"
        if self.off_checkbox.isChecked():
            return "OFF"

        parts = []
        for day in self.DAYS:
            active = frozenset(
                h for h, btn in enumerate(self.hour_buttons[day]) if btn.isChecked()
            )
            if not active:
                continue
            spec = utils._hours_set_to_spec(active)
            parts.append(day if spec is None else f"{day}:{spec}")

        return "|".join(parts) if parts else None

    def accept(self) -> None:
        super().accept()


class Table(QAbstractTableModel):
    """Custom data model for handling pandas DataFrames in QTableView."""

    def __init__(
        self,
        df: pd.DataFrame,
        complete_df: pd.DataFrame,
        layout_parent: DfLayout,
        editable: bool = False,
    ) -> None:
        """Initializes the Table model.

        Args:
            df (pd.DataFrame): The DataFrame to display (potentially filtered).
            complete_df (pd.DataFrame): The full DataFrame.
            layout_parent (DfLayout): The parent layout managing this table.
            editable (bool, optional): Whether the table is editable. Defaults to False.
        """
        super().__init__()
        self.df = df
        self.complete_df = complete_df
        self.editable = editable
        self.layout_parent = layout_parent
        self.table_view: TableView | None = None

    def rowCount(self, parent: QModelIndex | None = None) -> int:
        """Returns the number of rows in the table.

        Args:
            parent (QModelIndex, optional): The parent index. Defaults to QModelIndex().

        Returns:
            int: number of rows.
        """
        return self.df.shape[0]

    def columnCount(self, parent: QModelIndex | None = None) -> int:
        """Returns the number of columns in the table.

        Args:
            parent (QModelIndex, optional): The parent index. Defaults to QModelIndex().

        Returns:
            int: number of columns.
        """
        return self.df.shape[1]

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        """Returns the data stored under the given role for the item
        referred to by the index.

        Args:
            index (QModelIndex): The index of the item.
            role (int, optional): The role for which data is requested.
                Defaults to Qt.DisplayRole.

        Returns:
            Any: The data for the given role.
        """
        if not index.isValid():
            return QVariant()

        row = index.row()
        col = index.column()

        if role in (Qt.DisplayRole, Qt.EditRole):
            try:
                return utils.cell_text(self.df.iat[row, col])
            except Exception:
                return QVariant()

        if role == Qt.BackgroundRole:
            try:
                if manager.table == DataTable.EVENTS and "type" in self.df.columns:
                    type_val = str(self.df.at[self.df.index[row], "type"]).upper()
                    if type_val in ("ERROR", "ALARM"):
                        return QBrush(QColor("#ffe6e6"))
                    elif type_val in ("START", "END"):
                        return QBrush(QColor("#e6f2ff"))
                    elif type_val == "INFO":
                        return QVariant()
            except Exception:
                return QVariant()
        return QVariant()

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole
    ) -> Any:
        """Returns the data for the given role and section in the header
        with the specified orientation.

        Args:
            section (int): The section number (row or column index).
            orientation (Qt.Orientation): The orientation of the header
                (Horizontal or Vertical).
            role (int, optional): The role for which data is requested.
                Defaults to Qt.DisplayRole.

        Returns:
            Any: The header data.
        """
        if role != Qt.DisplayRole:
            return None

        try:
            if orientation == Qt.Horizontal:
                return str(self.df.columns[section])
            elif orientation == Qt.Vertical:
                if section < len(self.df.index):
                    return str(self.df.index[section])
                else:
                    return None
            else:
                return None
        except Exception:
            return None

    def setData(self, index: QModelIndex, value: Any, role: int = Qt.EditRole) -> bool:
        if role != Qt.EditRole:
            return False

        column_name = self.df.columns[index.column()]
        if manager.table == DataTable.SUBJECTS and column_name == "name":
            error = utils.validate_subject_name(str(value))
            if error:
                QMessageBox.warning(None, "Invalid name", error)
                return False

        column_dtype = self.df.dtypes.iloc[index.column()]
        try:
            if column_dtype in ("int64", "Int64"):
                value = int(value)
            elif column_dtype in ("float64", "float32"):
                value = float(value)
            elif column_dtype == "bool":
                value = bool(value)
            elif column_dtype in ("object", "string"):
                value = str(value)
            elif str(column_dtype) == "datetime64[ns]":
                value = pd.to_datetime(value)
            elif str(column_dtype) == "timedelta64[ns]":
                value = pd.to_timedelta(value)
        except (ValueError, TypeError):
            return False

        # Saved at once, only this cell, on the current data of the collection
        old_row = _row_at(self.df, index.row())
        new_row = old_row.copy()
        new_row[column_name] = value
        subjects = _row_subjects(old_row) + _row_subjects(new_row)
        reason = _commit_row(old_row, new_row, subjects)
        if reason:
            _warn_not_saved(None, reason)
            return False

        self.df.iat[index.row(), index.column()] = value
        self.dataChanged.emit(index, index, [Qt.DisplayRole])

        if manager.table == DataTable.SUBJECTS and column_name == "active":
            try:
                name_col = self.df.columns.get_loc("name")
                subject_name = str(self.df.iat[index.row(), name_col])
                log.active_changed(subject_name, str(value))
            except Exception:
                pass

        # Shows the row as it was saved (the collection formats some values),
        # once the cell editor, if any, is closed
        QTimer.singleShot(0, self.layout_parent.reload_table)
        return True

    def flags(self, index: QModelIndex) -> Qt.ItemFlags:
        """Returns the item flags for the given index.

        Args:
            index (QModelIndex): The index of the item.

        Returns:
            Qt.ItemFlags: The item flags.
        """
        flags = super().flags(index)
        if self.editable:
            flags |= Qt.ItemIsEditable
        return flags

    def sort(self, column: int, order: Qt.SortOrder) -> None:
        """Sorts the model by column and order.

        Args:
            column (int): The column index to sort by.
            order (Qt.SortOrder): The sort order (Ascending or Descending).
        """
        self.layoutAboutToBeChanged.emit()
        col_name = self.df.columns[column]
        ascending = order == Qt.AscendingOrder
        self.df.sort_values(by=col_name, ascending=ascending, inplace=True)
        self.df.reset_index(drop=True, inplace=True)
        self.layoutChanged.emit()

    def add_rows(self, new_df: pd.DataFrame) -> None:
        """Adds rows to the table model from a DataFrame.

        Args:
            new_df (pd.DataFrame): The DataFrame containing rows to add.
        """
        if self.table_view is None:
            self.df = new_df
            return
        scroll_position = self.table_view.verticalScrollBar().value()
        scroll_max = self.table_view.verticalScrollBar().maximum()
        rows_before = self.rowCount()
        move_to_bottom = bool(scroll_position == scroll_max)
        self.df = new_df
        if self.rowCount() > rows_before:
            self.beginInsertRows(QModelIndex(), rows_before, self.rowCount() - 1)
            self.endInsertRows()
        if move_to_bottom:
            self.table_view.scrollToBottom()


class DataLayout(Layout):
    """Layout for interacting with data (tables, videos, plots)."""

    # Returning to Main after a time without activity (discard_changes): the
    # names of the subjects are not checked
    leaving_without_asking = False

    def __init__(self, window: GuiWindow) -> None:
        """Initializes the DataLayout.

        Args:
            window (GuiWindow): The parent window.
        """
        super().__init__(window)
        self._highlight_nav_button(self.data_button)
        self.draw()

    def draw(self) -> None:
        self.data_button.setDisabled(True)
        if manager.table == DataTable.SUBJECTS:
            manager.table = DataTable.EVENTS

        self.central_layout = QStackedLayout()
        self.addLayout(self.central_layout, 5, 0, 45, 199)
        self.page1 = QWidget()
        self.page1.setStyleSheet("background-color:white")
        self.page1Layout = DfLayout(self.window, 45, 199)
        self.page1.setLayout(self.page1Layout)
        self.page2 = QWidget()
        self.page2.setStyleSheet("background-color:white")
        self.page2Layout = VideoLayout(self.window, 45, 199)
        self.page2.setLayout(self.page2Layout)
        self.page3 = QWidget()
        self.page3.setStyleSheet("background-color:white")
        self.page3Layout = PlotLayout(self.window, 45, 199)
        self.page3.setLayout(self.page3Layout)

        self.central_layout.addWidget(self.page1)
        self.central_layout.addWidget(self.page2)
        self.central_layout.addWidget(self.page3)

        self.central_layout.setCurrentWidget(self.page1)

        self.page1Layout.video_change_requested.connect(self.change_to_video)
        self.page1Layout.plot_change_requested.connect(self.change_to_plot)
        self.page2Layout.data_from_video_change_requested.connect(self.change_to_df)
        self.page3Layout.data_from_plot_change_requested.connect(self.change_to_df)

        self.update_data()

    def change_to_video(self, path: str, seconds: int, frame: int) -> None:
        self.central_layout.setCurrentWidget(self.page2)
        if Path(path).exists():
            self.page2Layout.start_video(path, seconds, frame)
        else:
            t = "The file could not be found. It might be too old and already deleted."
            QMessageBox.information(self.window, "WARNING", t)

    def change_to_plot(self, signal: str) -> None:
        if manager.table == DataTable.SUBJECTS:
            if self.page1Layout.df["name"].duplicated().any():
                text = "There are repeated names in the subjects table."
                QMessageBox.information(self.window, "WARNING", text)
                return
            elif self.page1Layout.df["name"].str.strip().eq("").any():
                text = "There are empty names in the subjects table."
                QMessageBox.information(self.window, "WARNING", text)
                return

        self.central_layout.setCurrentWidget(self.page3)
        pixmap = QPixmap()

        dpi = int(settings.get("MATPLOTLIB_DPI"))
        width = 200 * self.column_width / dpi
        height = 45 * self.row_height / dpi

        if manager.table == DataTable.SESSIONS_SUMMARY:
            if signal == "weights":
                try:
                    df = manager.sessions_summary.df
                    figure = weights_plot(df, width, height)
                    pixmap = utils.create_pixmap(figure)
                except Exception:
                    log.error(
                        "Can not create weights plot", exception=traceback.format_exc()
                    )
            else:
                try:
                    is_row = self.page1Layout.get_selected_row_series()
                    row = cast(pd.Series, is_row)
                    paths = self.page1Layout.get_paths_from_sessions_summary_row(row)
                    weight = row["weight"]
                    df = pd.read_csv(paths[0], sep=";")
                    figure = manager.session_plot.create_plot(df, weight, width, height)
                    pixmap = utils.create_pixmap(figure)
                except Exception:
                    log.error(
                        "Can not create session plot", exception=traceback.format_exc()
                    )
        elif manager.table == DataTable.SUBJECTS:
            if signal == "weights":
                try:
                    df = manager.sessions_summary.df
                    figure = weights_plot(df, width, height)
                    pixmap = utils.create_pixmap(figure)
                except Exception:
                    log.error(
                        "Can not create weights plot", exception=traceback.format_exc()
                    )
            else:
                path = self.page1Layout.get_path_from_subjects_row(
                    cast(pd.Series, self.page1Layout.get_selected_row_series())
                )
                try:
                    df = pd.read_csv(path, sep=";")
                    name = cast(pd.Series, self.page1Layout.get_selected_row_series())[
                        "name"
                    ]
                    summary_df = manager.sessions_summary.df.loc[
                        manager.sessions_summary.df["subject"] == name
                    ]
                    figure = manager.subject_plot.create_plot(
                        df, summary_df, width, height
                    )
                    pixmap = utils.create_pixmap(figure)
                except Exception:
                    log.error(
                        "Can not create plot for file: " + path,
                        exception=traceback.format_exc(),
                    )
        elif isinstance(manager.table, str):
            cal = _get_calibration_by_name(manager.table)
            if cal is not None:
                try:
                    df = cal.get_last_calibration_df()
                    figure = cal.create_plot(df, width, height, None)
                    if figure is not None:
                        pixmap = utils.create_pixmap(figure)
                except Exception:
                    log.error(
                        "Can not create calibration plot",
                        exception=traceback.format_exc(),
                    )
        elif manager.table == DataTable.TEMPERATURES:
            try:
                figure = temperatures_plot(manager.temperatures.df, width, height)
                pixmap = utils.create_pixmap(figure)
            except Exception:
                log.error(
                    "Can not create temperatures plot",
                    exception=traceback.format_exc(),
                )
        elif manager.table in (DataTable.OLD_SESSION, DataTable.OLD_SESSION_RAW):
            try:
                figure = manager.session_plot.create_plot(
                    manager.old_session_df, self.page1Layout.weight, width, height
                )
                pixmap = utils.create_pixmap(figure)
            except Exception:
                log.error(
                    "Can not create session plot",
                    exception=traceback.format_exc(),
                )
        if not pixmap.isNull():
            self.page3Layout.plot_label.setPixmap(pixmap)
        else:
            self.page3Layout.plot_label.setText(
                "Plot could not be generated. Check events file."
            )

    def change_to_df(self) -> None:
        self.central_layout.setCurrentWidget(self.page1)

    def update_data(self) -> None:
        """Updates the data displayed in the current layout based on
        the selected table."""
        if self.central_layout.currentIndex() == 0:
            self.page1Layout.update_data()
            self.page1Layout.create_table()
        elif self.central_layout.currentIndex() == 1:
            self.page2Layout.update_data()
        elif self.central_layout.currentIndex() == 2:
            self.page3Layout.update_data()

    def update_gui(self) -> None:
        """Updates the GUI elements of the current layout."""
        self.update_status_label_buttons()
        if self.central_layout.currentIndex() == 0:
            self.page1Layout.update_gui()
        elif self.central_layout.currentIndex() == 1:
            self.page2Layout.update_gui()
        elif self.central_layout.currentIndex() == 2:
            self.page3Layout.update_gui()

    def change_layout(self) -> bool:
        """Checks if the layout can be changed based on current data validity:
        the subjects table cannot be left with repeated or empty names, except
        when the GUI returns to Main by itself (leaving_without_asking).

        Returns:
            bool: True if the layout can be changed, False otherwise.
        """
        if manager.table == DataTable.SUBJECTS and not self.leaving_without_asking:
            problem = _names_problem(self.page1Layout.df)
            if problem:
                QMessageBox.information(self.window, "WARNING", problem)
                return False
        return True

    def needs_more_time(self) -> bool:
        return _Edit.open

    def discard_changes(self) -> bool:
        self.leaving_without_asking = True
        return self.cancel_edit()

    def on_close(self) -> None:
        """Leaving DATA: the video must not keep playing in the background."""
        self.page2Layout.stop_button_clicked()

    def is_busy(self) -> bool:
        """True while a video is playing: then the GUI does not return to MAIN
        until it ends."""
        return (
            self.central_layout.currentWidget() is self.page2
            and self.page2Layout.is_playing()
        )

    def cancel_edit(self) -> bool:
        """Closes the edit in progress, if any, without saving it and without
        telling (see GuiWindow.check_update_chrono).

        Returns:
            bool: True if there was an edit to close.
        """
        if not _Edit.open:
            return False
        self.page1Layout.close_edit(notify=False)
        return True


class DfLayout(Layout):
    """Layout for displaying and searching data tables."""

    plot_change_requested = pyqtSignal(str)
    video_change_requested = pyqtSignal((str, int, int))

    def __init__(
        self, window: GuiWindow, rows: int, columns: int, subjects_only: bool = False
    ) -> None:
        """Initializes the DfLayout.

        Args:
            window (GuiWindow): The parent window.
            rows (int): Number of rows.
            columns (int): Number of columns.
            subjects_only (bool): When True, hides the left menu and shows only
                the SUBJECTS table at full width.
        """
        self._subjects_only = subjects_only
        super().__init__(window, stacked=True, rows=rows, columns=columns)
        self.df = DataFrame()
        self.complete_df = DataFrame()
        self.video_selected_path: str = ""
        self.weight = 0.0
        self.weights = False
        self.draw()

        app = QApplication.instance()
        if app is not None:
            self.window.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        """Filters events for the table view to clear selection on outside click."""
        try:
            if (
                event.type() == QEvent.MouseButtonPress
                and hasattr(self, "table_view")
                and self.table_view is not None
            ):
                global_pos = event.globalPos()
                table_pos = self.table_view.mapFromGlobal(global_pos)
                if not self.table_view.rect().contains(table_pos):
                    sel_model = self.table_view.selectionModel()
                    if sel_model is not None:
                        sel_model.clearSelection()
                        self.update_buttons()
        except Exception:
            pass
        return super().eventFilter(obj, event)

    def draw(self) -> None:
        """Draws the UI elements for the DfLayout."""
        self.searching = ""
        self.previous_searching = ""

        if self._subjects_only:
            self._menu_items_list = []
        else:
            base_values = DataTable.values()[:-3]
            cal_names = [
                cal.display_name
                for cal in vars(manager.calibrations).values()
                if isinstance(cal, CalibrationBase)
                and cal.is_active()
                and hasattr(cal, "df")
            ]
            self._menu_items_list = base_values + cal_names
            self._draw_menu()

        C = 0 if self._subjects_only else 30
        D = 26 if self._subjects_only else 30

        self.back_button = self.create_and_add_button(
            "<-- BACK", 1, C, 22, 2, self.back_button_clicked, "back"
        )
        self.back_button.hide()

        self.search_label = self.create_and_add_label("search", 1, C + 2, 6, 2, "black")
        self.search_edit = self.create_and_add_line_edit(
            "", 1, C + 8, 22, 2, self.search
        )
        self.search_edit.setClearButtonEnabled(True)

        self.first_button = self.create_and_add_button(
            "FIRST", 1, D + 30, 10, 2, self.button_clicked, "first"
        )
        self.second_button = self.create_and_add_button(
            "SECOND", 1, D + 40, 10, 2, self.button_clicked, "second"
        )
        self.third_button = self.create_and_add_button(
            "THIRD", 1, D + 77, 18, 2, self.button_clicked, "third"
        )
        self.fourth_button = self.create_and_add_button(
            "FOURTH", 1, D + 95, 18, 2, self.button_clicked, "fourth"
        )
        self.fifth_button = self.create_and_add_button(
            "FIFTH", 1, D + 113, 18, 2, self.button_clicked, "fifth"
        )
        self.sixth_button = self.create_and_add_button(
            "SIXTH", 1, D + 131, 18, 2, self.button_clicked, "sixth"
        )
        self.seventh_button = self.create_and_add_button(
            "SEVENTH", 1, D + 149, 18, 2, self.button_clicked, "seventh"
        )

        self.table_view = TableView(None)
        vh = self.table_view.verticalHeader()
        vh.setSectionResizeMode(QHeaderView.Fixed)
        vh.setDefaultSectionSize(24)
        self.table_view.setWordWrap(False)
        self.table_view.setSizeAdjustPolicy(QAbstractScrollArea.AdjustIgnored)
        self.table_view.setAlternatingRowColors(False)
        self.table_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.table_view.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.table_view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table_view.setSelectionBehavior(QTableView.SelectRows)
        self.table_view.setSelectionMode(QTableView.SingleSelection)
        self.table_view.viewport().setAutoFillBackground(True)

        self.addWidget(self.table_view, 4, C, 42, 200 - C)

    def _draw_menu(self) -> None:
        menu_font = QFont("DejaVu Sans Condensed", 9)
        menu_font.setBold(True)
        self.menu_list = QListWidget()
        self.menu_list.setFont(menu_font)
        self.menu_list.setStyleSheet(
            "QListWidget { background: #e8e8e8; border: none; outline: none; }"
            "QListWidget::item {"
            " background: #d0d0d0; color: black;"
            " padding: 6px 8px; margin-bottom: 2px;"
            " border: 1px solid #aaaaaa;"
            " border-radius: 3px; }"
            "QListWidget::item:selected { background: steelblue; color: white;"
            " border-color: steelblue; }"
            "QListWidget::item:hover { background: #b0c4de; border-color: #b0c4de; }"
            "QToolTip { background-color: white; color: black;"
            " font-size: 10pt; padding: 4px }"
        )
        self.menu_list.setSpacing(1)
        for name in self._menu_items_list:
            self.menu_list.addItem(QListWidgetItem(name))
        self.menu_list.currentRowChanged.connect(self._on_menu_changed)
        self.addWidget(self.menu_list, 1, 1, 41, 26)

    def _on_menu_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._menu_items_list):
            return
        self.change_data_table(self._menu_items_list[row], "")

    def _sync_menu_selection(self) -> None:
        if self._subjects_only:
            return
        self.menu_list.blockSignals(True)
        if isinstance(manager.table, DataTable):
            target = manager.table.value
        else:
            target = manager.table
        try:
            idx = self._menu_items_list.index(target)
            self.menu_list.setCurrentRow(idx)
        except ValueError:
            self.menu_list.setCurrentRow(-1)
        self.menu_list.blockSignals(False)

    def update_data(self) -> None:
        """Updates the DataFrame based on the currently selected DataTable."""
        self.back_button.hide()
        self.search_label.show()
        self.search_edit.show()
        _W = 160  # available table columns
        match manager.table:
            case DataTable.EVENTS:
                self.complete_df = manager.events.df
                self.widths = [20, 10, 10, _W - 40]
            case DataTable.SESSIONS_SUMMARY:
                self.complete_df = manager.sessions_summary.df
                self.widths = [20, 15, 15, 15, 15, 15, 15, 15, _W - 125]
            case DataTable.SUBJECTS:
                self.complete_df = manager.subjects.df
                self.widths = [15, 15, 15, 15, 15, _W - 75]
            case DataTable.TEMPERATURES:
                self.complete_df = manager.temperatures.df
                self.widths = [20, 20, 20]
            case DataTable.SESSION:
                self.complete_df = manager.task.session_df
                self.widths = [20, 20, 20, 20, 20]
            case DataTable.SESSION_RAW:
                self.complete_df = manager.update_raw_session_df()
                self.widths = [20, 20, 20, 40, _W - 100]
            case DataTable.OLD_SESSION:
                self.complete_df = manager.old_session_df
                self.widths = [20, 20, 20, 20, 20, 20]
                self.back_button.show()
                self.search_label.hide()
                self.search_edit.hide()
            case DataTable.OLD_SESSION_RAW:
                self.complete_df = manager.old_session_raw_df
                self.widths = [20, 20, 20, 40, _W - 100]
                self.back_button.show()
                self.search_label.hide()
                self.search_edit.hide()
            case str():
                cal = _get_calibration_by_name(manager.table)
                if cal is not None:
                    n = len(cal.df.columns)
                    self.complete_df = cal.df
                    self.widths = [20] * n
        self._sync_menu_selection()
        self.df = self.obtain_searched_df()

    def back_button_clicked(self) -> None:
        """Handles the back button click, returning to the SESSIONS_SUMMARY table."""
        self.back_button.hide()
        self.search_label.show()
        self.search_edit.show()
        self.change_data_table(DataTable.SESSIONS_SUMMARY.value, "")

    def create_table(self) -> None:
        """Creates and sets up the QTableView with the current DataFrame."""
        editable = manager.table in (DataTable.SUBJECTS, DataTable.SESSIONS_SUMMARY)
        self.model = self.create_and_add_table(
            self.df,
            self.complete_df,
            5,
            0,
            200,
            42,
            widths=self.widths,
            editable=editable,
        )

        sel_model = self.table_view.selectionModel()
        if sel_model is not None:
            sel_model.selectionChanged.connect(self.update_buttons)

        self.update_buttons()

    def create_and_add_table(
        self,
        df: pd.DataFrame,
        complete_df: pd.DataFrame,
        row: int,
        column: int,
        width: int,
        height: int,
        widths: list[int],
        editable: bool,
    ) -> Table:
        """Creates a Table model and sets it to the QTableView.

        Args:
            df (pd.DataFrame): The DataFrame to display.
            complete_df (pd.DataFrame): The complete DataFrame.
            row (int): The starting row for the table in the layout.
            column (int): The starting column for the table in the layout.
            width (int): The width span for the table.
            height (int): The height span for the table.
            widths (list[int]): A list of column widths.
            editable (bool): Whether the table should be editable.

        Returns:
            Table: The created Table model.
        """

        model = Table(df, complete_df, self, editable)

        try:
            sm = self.table_view.selectionModel()
            if sm is not None:
                sm.selectionChanged.disconnect(self.update_buttons)
        except Exception:
            pass

        self.table_view.setUpdatesEnabled(False)
        self.table_view.setModel(model)
        self.table_view.clearSelection()

        for i, w in enumerate(widths):
            self.table_view.setColumnWidth(i, w * self.column_width)

        self.table_view.setUpdatesEnabled(True)
        self.table_view.viewport().update()
        self.table_view.scrollToBottom()

        model.table_view = self.table_view
        return model

    def change_data_table(self, value: str, key: str) -> None:
        """Changes the currently displayed data table.

        Args:
            value (str): The value of the new DataTable to display.
            key (str): The key associated with the change (unused).
        """
        if manager.table == DataTable.SUBJECTS:
            if self.df["name"].duplicated().any():
                text = "There are repeated names in the subjects table."
                QMessageBox.information(self.window, "WARNING", text)
                self._sync_menu_selection()
                return
            elif self.df["name"].str.strip().eq("").any():
                text = "There are empty names in the subjects table."
                QMessageBox.information(self.window, "WARNING", text)
                self._sync_menu_selection()
                return

        if value != "":
            cal_names = [
                cal.display_name
                for cal in vars(manager.calibrations).values()
                if isinstance(cal, CalibrationBase)
                and cal.is_active()
                and hasattr(cal, "df")
            ]
            if value in cal_names:
                new_table: DataTable | str = value
            else:
                try:
                    new_table = DataTable(value)
                except ValueError:
                    return
            if manager.table != new_table:
                manager.table = new_table
                self.searching = ""
                self.search_edit.setText("")
                self.update_data()
                self.create_table()

    def obtain_searched_df(self) -> DataFrame:
        """Filters the complete DataFrame based on the current search term.

        Returns:
            DataFrame: The filtered DataFrame.
        """
        term = self.searching
        df = self.complete_df.copy()
        if not term:
            return df
        masks = []
        for col in df.columns:
            s = df[col].astype(str)
            masks.append(s.str.contains(term, case=False, na=False, regex=False))
        mask_any = (
            np.logical_or.reduce(masks) if masks else np.zeros(len(df), dtype=bool)
        )
        return df.loc[mask_any]

    def update_gui(self) -> None:
        """Updates the GUI elements, including refreshing the table data."""
        self.close_edit_if_not_allowed()
        self.update_data()
        if self.searching == self.previous_searching:
            same_columns = self.df.columns.equals(self.model.df.columns)
            if same_columns and len(self.df) >= len(self.model.df):
                # add_rows only refreshes model.df; keep model.complete_df
                # pointing at the current data object too, so it never goes
                # stale (e.g. a new session adds a row to sessions_summary)
                self.model.complete_df = self.complete_df
                self.model.add_rows(self.df)
            else:
                # add_rows can only add rows, so the table is created again, as
                # when it is opened, if the columns changed or there are fewer
                # rows: the session in progress has no columns until its first
                # trial ends, a trial can add a column (an event that had not
                # happened yet) and a new session starts with no rows
                self.create_table()
        else:
            self.previous_searching = self.searching
            self.create_table()

    def close_edit_if_not_allowed(self) -> None:
        """Closes the edit in progress, without saving it, if the state no
        longer allows it (a session started to be saved, or the subject of the
        edited row entered the box).

        Called on every update of the GUI, which also runs while a modal edit
        window is open. Closing it is not what keeps the data safe (an edit is
        checked again when it is saved, see _commit_row), but it avoids keeping
        open an edit that cannot be saved.
        """
        if _Edit.open and _edit_blocked_reason(_Edit.subjects):
            self.close_edit(notify=True)

    def close_edit(self, notify: bool) -> None:
        """Closes the edit in progress without saving it: the cell editor, or
        the edit window (and any message open inside the edit).

        Args:
            notify (bool): Whether to tell that the edit was closed (when the
                session starts to be saved; not when it is closed for being left
                open without activity).
        """
        _Edit.closed_by_state = notify
        view = self.table_view
        if view.state() == QAbstractItemView.EditingState:
            editor = view.indexWidget(view.currentIndex())
            if editor is not None:
                view.closeEditor(editor, QAbstractItemDelegate.RevertModelCache)
        widget = QApplication.activeModalWidget()
        if isinstance(widget, QDialog):
            widget.reject()

    def reload_table(self) -> None:
        """Reloads the table from its collection after an edit, keeping the
        scroll position."""
        try:
            bar = self.table_view.verticalScrollBar()
            position = bar.value()
            self.update_data()
            self.model.beginResetModel()
            self.model.complete_df = self.complete_df
            self.model.df = self.df
            self.model.endResetModel()
            bar.setValue(position)
            self.update_buttons()
        except RuntimeError:
            pass  # the layout was closed

    def connect_button_to_delete(self, button: QPushButton) -> None:
        """Connects a button to the delete action."""
        try:
            button.clicked.disconnect()
        except TypeError:
            pass
        button.clicked.connect(self.delete_button_clicked)
        button.setText("DELETE")
        button.setToolTip("Delete the selected row")
        button.show()

    def connect_button_to_data_raw(self, button: QPushButton) -> None:
        """Connects a button to show raw data.

        Args:
            button (QPushButton): The button to connect.
        """
        try:
            button.clicked.disconnect()
        except TypeError:
            pass
        button.clicked.connect(self.data_raw_button_clicked)
        button.setText("DATA RAW")
        button.setToolTip("Show the raw data")
        button.show()

    def connect_button_to_data(self, button: QPushButton) -> None:
        """Connects a button to show data.

        Args:
            button (QPushButton): The button to connect.
        """
        try:
            button.clicked.disconnect()
        except TypeError:
            pass
        button.clicked.connect(self.data_button_clicked)
        button.setText("DATA")
        button.setToolTip("Show the data")
        button.show()

    def connect_button_to_video(self, button: QPushButton) -> None:
        """Connects a button to show video.

        Args:
            button (QPushButton): The button to connect.
        """
        try:
            button.clicked.disconnect()
        except TypeError:
            pass
        button.clicked.connect(self.video_button_clicked)
        button.setText("VIDEO")
        button.setToolTip("Watch the video")
        button.show()

    def connect_button_to_plot(self, button: QPushButton, text: str, info: str) -> None:
        """Connects a button to show a plot.

        Args:
            button (QPushButton): The button to connect.
            text (str): The text to display on the button.
            info (str): The tooltip text.
        """
        try:
            button.clicked.disconnect()
        except TypeError:
            pass
        button.clicked.connect(self.plot_button_clicked)
        button.setText(text)
        button.setToolTip(info)
        button.show()

    def connect_button_to_plot_weights(
        self, button: QPushButton, text: str, info: str
    ) -> None:
        """Connects a button to show weights plot.

        Args:
            button (QPushButton): The button to connect.
            text (str): The text to display on the button.
            info (str): The tooltip text.
        """
        try:
            button.clicked.disconnect()
        except TypeError:
            pass
        button.clicked.connect(self.plot_weights_button_clicked)
        button.setText(text)
        button.setToolTip(info)
        button.show()

    def connect_button_to_add(self, button: QPushButton) -> None:
        """Connects a button to add a new subject.

        Args:
            button (QPushButton): The button to connect.
        """
        try:
            button.clicked.disconnect()
        except TypeError:
            pass
        button.clicked.connect(self.add_button_clicked)
        button.setText("ADD")
        button.setToolTip("Add a new subject")
        button.show()

    def update_buttons(self) -> None:
        """Updates the state and visibility of action buttons based on selection
        and table type."""
        _tt = (
            "QToolTip {background-color: white; color: black;"
            " font-size: 10pt; padding: 4px}"
        )
        sel_model = self.table_view.selectionModel()
        selected_indexes = sel_model.selectedRows() if sel_model else []
        match manager.table:
            case DataTable.EVENTS:
                self.first_button.hide()
                self.second_button.hide()
                self.third_button.hide()
                self.fourth_button.hide()
                self.fifth_button.hide()
                self.sixth_button.hide()
                self.connect_button_to_video(self.seventh_button)
                self.seventh_button.setEnabled(bool(selected_indexes))
            case DataTable.SESSIONS_SUMMARY:
                self.connect_button_to_delete(self.first_button)
                self.first_button.setStyleSheet(
                    "QPushButton {background-color: lightcoral; font-weight: bold}"
                    + _tt
                )
                self.second_button.hide()
                self.connect_button_to_data_raw(self.third_button)
                self.connect_button_to_data(self.fourth_button)
                self.connect_button_to_video(self.fifth_button)
                self.connect_button_to_plot(
                    self.sixth_button, "PLOT SESSION", "Plot the selected session"
                )
                self.connect_button_to_plot_weights(
                    self.seventh_button,
                    "PLOT WEIGHTS",
                    "Plot the weights of all subjects",
                )
                enabled = bool(selected_indexes)
                self.first_button.setEnabled(enabled)
                self.third_button.setEnabled(enabled)
                self.fourth_button.setEnabled(enabled)
                self.fifth_button.setEnabled(enabled)
                self.sixth_button.setEnabled(enabled)
                self.seventh_button.setEnabled(True)
            case DataTable.SUBJECTS:
                self.connect_button_to_add(self.first_button)
                self.first_button.setStyleSheet(
                    "QPushButton {background-color: powderblue; font-weight: bold}"
                    + _tt
                )
                self.connect_button_to_delete(self.second_button)
                self.second_button.setStyleSheet(
                    "QPushButton {background-color: lightcoral; font-weight: bold}"
                    + _tt
                )
                self.third_button.hide()
                self.fourth_button.hide()
                self.fifth_button.hide()
                self.connect_button_to_plot(
                    self.sixth_button, "PLOT SUBJECT", "Plot the selected subject"
                )
                self.connect_button_to_plot_weights(
                    self.seventh_button,
                    "PLOT WEIGHTS",
                    "Plot the weights of all subjects",
                )
                enabled = bool(selected_indexes)
                self.first_button.setEnabled(True)
                self.second_button.setEnabled(enabled)
                self.sixth_button.setEnabled(enabled)
                self.seventh_button.setEnabled(True)
            case DataTable.TEMPERATURES:
                self.connect_button_to_delete(self.first_button)
                self.first_button.setStyleSheet(
                    "QPushButton {background-color: lightcoral; font-weight: bold}"
                    + _tt
                )
                self.second_button.hide()
                self.third_button.hide()
                self.fourth_button.hide()
                self.fifth_button.hide()
                self.sixth_button.hide()
                self.connect_button_to_plot(
                    self.seventh_button, "PLOT", "Plot the data"
                )
                enabled = bool(selected_indexes)
                self.first_button.setEnabled(enabled)
                self.seventh_button.setEnabled(True)
            case str():
                self.connect_button_to_delete(self.first_button)
                self.first_button.setStyleSheet(
                    "QPushButton {background-color: lightcoral; font-weight: bold}"
                    + _tt
                )
                self.second_button.hide()
                self.third_button.hide()
                self.fourth_button.hide()
                self.fifth_button.hide()
                self.sixth_button.hide()
                self.connect_button_to_plot(
                    self.seventh_button, "PLOT", "Plot the data"
                )
                enabled = bool(selected_indexes)
                self.first_button.setEnabled(enabled)
                self.seventh_button.setEnabled(True)
            case DataTable.SESSION | DataTable.SESSION_RAW:
                self.first_button.hide()
                self.second_button.hide()
                self.third_button.hide()
                self.fourth_button.hide()
                self.fifth_button.hide()
                self.sixth_button.hide()
                self.seventh_button.hide()
            case DataTable.OLD_SESSION | DataTable.OLD_SESSION_RAW:
                self.first_button.hide()
                self.second_button.hide()
                self.third_button.hide()
                self.fourth_button.hide()
                self.fifth_button.hide()
                self.connect_button_to_video(self.sixth_button)
                self.connect_button_to_plot(
                    self.seventh_button, "PLOT SESSION", "Plot the selected session"
                )
                self.sixth_button.setEnabled(True)
                self.seventh_button.setEnabled(True)

    def search(self, value: str) -> None:
        """Sets the search term.

        Args:
            value (str): The search term.
        """
        self.searching = value

    def button_clicked(self) -> None:
        """Placeholder for button click event."""
        pass

    def data_button_clicked(self) -> None:
        """Actions to take when the DATA button is clicked."""
        series = self.get_selected_row_series()
        if series is None:
            return
        self.weight = series["weight"]
        paths = self.get_paths_from_sessions_summary_row(series)
        p0, p1, _, p3, _ = paths
        self.video_selected_path = p3
        message = "Can not read file: " + p0
        try:
            manager.old_session_df = pd.read_csv(p0, sep=";")
            message = "Can not read file: " + p1
            manager.old_session_raw_df = pd.read_csv(p1, sep=";")
            self.change_data_table("OLD_SESSION", "")
        except Exception:
            log.error(message, exception=traceback.format_exc())

    def data_raw_button_clicked(self) -> None:
        """Actions to take when the DATA RAW button is clicked."""
        series = self.get_selected_row_series()
        if series is None:
            return
        self.weight = series["weight"]
        paths = self.get_paths_from_sessions_summary_row(series)
        p0, p1, _, p3, _ = paths
        self.video_selected_path = p3
        message = "Can not read file: " + p0
        try:
            manager.old_session_df = pd.read_csv(p0, sep=";")
            message = "Can not read file: " + p1
            manager.old_session_raw_df = pd.read_csv(p1, sep=";")
            self.change_data_table("OLD_SESSION_RAW", "")
        except Exception:
            log.error(message, exception=traceback.format_exc())

    def get_selected_row_series(self) -> pd.Series | None:
        """Returns the selected row as a Series.

        Returns:
            pd.Series | None: The selected row, or None if no row is selected.
        """
        sel_model = self.table_view.selectionModel()
        if not sel_model:
            return None
        selected = sel_model.selectedRows()
        if not selected:
            return None
        index = selected[0]
        return self.model.df.iloc[index.row()]

    def get_session_row_times(self) -> tuple[float, float] | None:
        """Gets the start time of the selected row and of the session.

        Returns:
            tuple[float, float] | None: (row time, session start time), as
            absolute timestamps, or None if not available.
        """
        try:
            sel_model = self.table_view.selectionModel()
            if not sel_model:
                return None
            selected = sel_model.selectedRows()
            if not selected:
                return None
            index = selected[0].row()
            if "TRIAL_START" in self.model.df.columns:
                init_time = self.model.df.iloc[0]["TRIAL_START"]
                row_time = self.model.df.iloc[index]["TRIAL_START"]
                return float(row_time), float(init_time)
            else:
                init_time = self.model.df.iloc[0]["START"]
                while index >= 0:
                    row = self.model.df.iloc[index]
                    if not pd.isna(row["START"]):
                        return float(row["START"]), float(init_time)
                    index -= 1
                return None
        except Exception:
            return None

    def get_path_and_seconds_from_events_row(
        self, row: pd.Series
    ) -> tuple[str, int, int]:
        """Finds the corresponding video path and position for an event row.

        Args:
            row (pd.Series): The event row.

        Returns:
            tuple[str, int, int]: The video path, the position in seconds
            (approximate, from the video file name) and the exact frame from
            the video's CSV (-1 if not available), both EVENT_VIDEO_CONTEXT_S
            before the event.
        """
        date_str = row["date"]
        date = time_utils.date_from_string(date_str)
        tsec = time_utils.seconds_since_start(date)
        if tsec < settings.get("CORRIDOR_VIDEO_DURATION"):
            text = "The event is very recent. You may not be able to view the video "
            text += "because it is currently being recorded. "
            text += "You can close and reopen the application to force the recording "
            text += "of a new video, which will allow you to view the previous one."
            QMessageBox.information(self.window, "EDIT", text)
        video_directory = settings.get("VIDEOS_DIRECTORY")
        path, seconds = time_utils.find_closest_file_and_seconds(
            video_directory, "CORRIDOR", date
        )
        frame = None
        if path:
            frame = frame_from_video_csv(path, date.timestamp() - EVENT_VIDEO_CONTEXT_S)
        return path, seconds, -1 if frame is None else frame

    def get_path_from_subjects_row(self, row: pd.Series) -> str:
        """Constructs the path to the subject's CSV file.

        Args:
            row (pd.Series): The subject row.

        Returns:
            str: The path to the CSV file.
        """
        subject = row["name"]
        sessions_directory = settings.get("SESSIONS_DIRECTORY")
        path = str(Path(sessions_directory, subject, subject + ".csv"))
        return path

    def get_filename_from_sessions_summary_row(self, row: pd.Series) -> str:
        """Constructs the session filename from a row.

        Args:
            row (pd.Series): The session summary row.

        Returns:
            str: The session filename.
        """
        date_str = row["date"]
        task = row["task"]
        subject = row["subject"]
        date = time_utils.date_from_string(date_str)
        date_str = time_utils.filename_string_from_date(date)
        filename = subject + "_" + task + "_" + date_str + ".csv"
        return filename

    def get_paths_from_sessions_summary_row(self, row: pd.Series) -> list[str]:
        """Constructs various file paths associated with a session.

        Args:
            row (pd.Series): The session summary row.

        Returns:
            list[str]: A list containing session paths
            (csv, raw, json, video, video_data).
        """
        date_str = row["date"]
        task = row["task"]
        subject = row["subject"]
        date = time_utils.date_from_string(date_str)
        date_str = time_utils.filename_string_from_date(date)
        filename = subject + "_" + task + "_" + date_str
        sessions_directory = settings.get("SESSIONS_DIRECTORY")
        video_directory = settings.get("VIDEOS_DIRECTORY")
        session_path = str(Path(sessions_directory, subject, filename + ".csv"))
        session_raw_path = str(Path(sessions_directory, subject, filename + "_RAW.csv"))
        session_settings_path = str(
            Path(sessions_directory, subject, filename + ".json")
        )
        video_path = str(Path(video_directory, subject, filename + ".mp4"))
        video_data_path = str(Path(video_directory, subject, filename + ".csv"))

        paths = [
            session_path,
            session_raw_path,
            session_settings_path,
            video_path,
            video_data_path,
        ]

        return paths

    def video_button_clicked(self) -> None:
        """Actions to take when the VIDEO button is clicked."""
        path = ""
        seconds = 0
        frame = -1  # exact frame from the video's CSV; -1: use seconds instead
        selected_row = self.get_selected_row_series()
        if selected_row is not None:
            if manager.table == DataTable.EVENTS:
                path, seconds, frame = self.get_path_and_seconds_from_events_row(
                    selected_row
                )
            elif manager.table == DataTable.SESSIONS_SUMMARY:
                path = self.get_paths_from_sessions_summary_row(selected_row)[3]
            elif (
                manager.table == DataTable.OLD_SESSION
                or manager.table == DataTable.OLD_SESSION_RAW
            ):
                path = self.video_selected_path
                times = self.get_session_row_times()
                if times is not None:
                    row_time, init_time = times
                    seconds = int(row_time - init_time)
                    found = frame_from_video_csv(
                        path, row_time - SESSION_VIDEO_CONTEXT_S
                    )
                    if found is not None:
                        frame = found
        else:
            if manager.table in (DataTable.OLD_SESSION, DataTable.OLD_SESSION_RAW):
                path = self.video_selected_path
        self.video_change_requested.emit(path, seconds, frame)

    def plot_button_clicked(self) -> None:
        """Actions to take when the PLOT button is clicked."""
        selected_row = self.get_selected_row_series()
        if selected_row is not None or (
            manager.table
            in [
                DataTable.OLD_SESSION,
                DataTable.OLD_SESSION_RAW,
                DataTable.TEMPERATURES,
            ]
            or isinstance(manager.table, str)
        ):
            self.plot_change_requested.emit("")

    def plot_weights_button_clicked(self) -> None:
        """Actions to take when the PLOT WEIGHTS button is clicked."""
        self.plot_change_requested.emit("weights")

    def add_button_clicked(self) -> None:
        """Actions to take when the ADD button is clicked (add new subject row)."""
        if not _begin_edit(self.window, []):
            return
        try:
            self.searching = ""
            self.search_edit.setText("")
            # Empty values, formatted by the collection like the new rows always were
            empty_row = pd.Series("", index=self.complete_df.columns, dtype=object)
            reason = _commit_row(None, empty_row, [])
            if reason:
                _warn_not_saved(self.window, reason)
            self.reload_table()
            self.table_view.scrollToBottom()
        finally:
            _end_edit()

    def delete_button_clicked(self) -> None:
        """Actions to take when the DELETE button is clicked."""
        sel_model = self.table_view.selectionModel()
        selected_indexes = sel_model.selectedRows() if sel_model else []
        if not selected_indexes:
            return
        # The row as it is now: the table is refreshed while the question is open
        row = _row_at(self.model.df, selected_indexes[0].row())
        subjects = _row_subjects(row)
        if not _begin_edit(self.window, subjects):
            return
        try:
            if manager.table == DataTable.SUBJECTS:
                text = (
                    "Do you want to delete the selected subject? "
                    + "The data will not be deleted, but the subject will be "
                    + "removed from the subjects.csv file. "
                    + "This action cannot be undone."
                )
            elif manager.table == DataTable.SESSIONS_SUMMARY:
                text = (
                    "Do you want to delete the selected session? "
                    + "The session files and video will not be deleted, but the"
                    + "session data will be removed from the sessions_summary.csv "
                    + "and from the <name_of_subject>.csv file."
                    + "The session name will be added to the "
                    + "deleted_sessions.csv file. "
                    + "This action cannot be undone."
                )
            else:
                text = (
                    "Do you want to delete the selected row? "
                    + "This action cannot be undone."
                )
            reply = QMessageBox.question(
                self.window,
                "Delete",
                text,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
            reason = _commit_row(row, None, subjects)
            if reason:
                _warn_not_saved(self.window, reason)
            elif manager.table == DataTable.SESSIONS_SUMMARY:
                deleted = self.get_filename_from_sessions_summary_row(row)
                manager.deleted_sessions.add_entry([deleted])
                del_sess = manager.deleted_sessions.df["filename"].tolist()
                if manager.multi_box_is_on():  # also those deleted in other boxes
                    del_sess = deleted_sessions_of_all_boxes(
                        del_sess, str(settings.get("PROJECT_DIRECTORY"))
                    )
                directory = str(settings.get("SESSIONS_DIRECTORY"))
                subject_csv = str(row["subject"]) + ".csv"
                try:
                    unreadable = global_csv_for_subject_script(
                        row["subject"], directory, deleted_sessions=del_sess
                    )
                except Exception:
                    log.error(
                        "Could not rebuild " + subject_csv,
                        exception=traceback.format_exc(),
                    )
                    QMessageBox.warning(
                        self.window,
                        "Delete",
                        "The session was deleted, but " + subject_csv + " could "
                        "not be rebuilt: it still has the deleted session. See "
                        "the error in EVENTS.",
                    )
                else:
                    if unreadable:
                        text = (
                            "The session was deleted. These session files could "
                            "not be read and were left out of "
                            + subject_csv
                            + ": "
                            + ", ".join(unreadable)
                        )
                        log.error(text)
                        QMessageBox.warning(self.window, "Delete", text)
            self.reload_table()
        finally:
            _end_edit()
            if sel_model:
                try:
                    sel_model.clearSelection()
                except RuntimeError:
                    pass
            self.update_buttons()

    def edit_task_settings(self, current_value: str, can_edit: bool) -> str:
        """Opens a dialog to edit task settings (JSON string).

        Args:
            current_value (str): The current settings as a JSON string.
            can_edit (bool): Whether the settings are editable.

        Returns:
            str: The updated settings as a JSON string.
        """
        try:
            new_dict = json.loads(current_value)
        except Exception:
            log.error(
                "Error reading settings",
                exception=traceback.format_exc(),
            )
            return current_value

        self.reply = QDialog()
        self.reply.setWindowTitle("Task settings")

        content_widget = QWidget()
        content_layout = QVBoxLayout(content_widget)
        self.line_edits: list[QLineEdit] = []

        for name, value in new_dict.items():
            label = QLabel(name + ":")
            line_edit = QLineEdit()
            line_edit.setReadOnly(True)
            if name == "observations" and can_edit:
                line_edit.setReadOnly(False)
            line_edit.setPlaceholderText(str(value))
            h_layout = QHBoxLayout()
            h_layout.addWidget(label)
            h_layout.addWidget(line_edit)
            content_layout.addLayout(h_layout)
            self.line_edits.append(line_edit)

        btns_layout = QHBoxLayout()
        self.btn_ok = QPushButton("SAVE")
        self.btn_cancel = QPushButton("CANCEL")
        btns_layout.addWidget(self.btn_ok)
        btns_layout.addWidget(self.btn_cancel)
        content_layout.addLayout(btns_layout)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll_area.setWidget(content_widget)

        main_layout = QVBoxLayout(self.reply)
        main_layout.addWidget(scroll_area)

        self.btn_ok.clicked.connect(self.reply.accept)
        self.btn_cancel.clicked.connect(self.reply.reject)

        self.reply.adjustSize()
        current_height = self.reply.sizeHint().height()
        max_width = int(self.window.window_width * 0.5)
        max_height = min(
            current_height + int(self.window.window_height / 10),
            int(self.window.window_height * 0.8),
        )
        self.reply.setFixedWidth(max_width)
        self.reply.setFixedHeight(max_height)

        if not self.reply.exec_():
            return current_value
        for index, line_edit in enumerate(self.line_edits):
            name = list(new_dict.keys())[index]
            if name == "observations":
                value = (
                    line_edit.text()
                    if line_edit.text()
                    else line_edit.placeholderText()
                )
                new_dict[name] = value
        return json.dumps(new_dict)

    def edit_next_settings(self, current_value: str) -> str:
        """Opens a dialog to edit the next session's settings.

        Args:
            current_value (str): The current settings as a JSON string.

        Returns:
            str: The updated settings as a JSON string.
        """
        training = _training_for_editing()
        training.load_settings_from_jsonstring(current_value)
        new_dict = training.get_dict()

        self.reply = QDialog()
        self.reply.setWindowTitle("Next settings")

        content_widget = QWidget()
        content_layout = QVBoxLayout(content_widget)
        self.line_edits = []

        properties = training.get_settings_names()
        for name in properties:
            if name != "observations":
                value = new_dict.get(name, "")
                label = QLabel(name + ":")
                line_edit = QLineEdit()
                line_edit.setPlaceholderText(str(value))
                h_layout = QHBoxLayout()
                h_layout.addWidget(label)
                h_layout.addWidget(line_edit)
                content_layout.addLayout(h_layout)
                self.line_edits.append(line_edit)

        btns_layout = QHBoxLayout()
        self.btn_ok = QPushButton("SAVE")
        self.btn_cancel = QPushButton("CANCEL")
        btns_layout.addWidget(self.btn_ok)
        btns_layout.addWidget(self.btn_cancel)
        content_layout.addLayout(btns_layout)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll_area.setWidget(content_widget)

        main_layout = QVBoxLayout(self.reply)
        main_layout.addWidget(scroll_area)

        self.btn_ok.clicked.connect(self.reply.accept)
        self.btn_cancel.clicked.connect(self.reply.reject)

        self.reply.adjustSize()
        current_height = self.reply.sizeHint().height()
        max_width = int(self.window.window_width * 0.5)
        max_height = min(
            current_height + int(self.window.window_height / 10),
            int(self.window.window_height * 0.8),
        )
        self.reply.setFixedWidth(max_width)
        self.reply.setFixedHeight(max_height)

        if not self.reply.exec_():
            return current_value
        for index, line_edit in enumerate(self.line_edits):
            name = properties[index]
            value = (
                line_edit.text() if line_edit.text() else line_edit.placeholderText()
            )
            new_dict[name] = value
        _, new_dict = training.correct_types_in_dict(new_dict)
        return json.dumps(new_dict)

    def edit_next_session_time(self, current_value: str) -> str:
        """Opens a dialog to select the time for the next session.

        Args:
            current_value (str): The current session time string.

        Returns:
            str: The selected time string.
        """
        self.reply = QDialog()
        self.reply.setWindowTitle("Select Next Session Time")
        layout = QVBoxLayout()

        dateTimeEdit = QDateTimeEdit(self.reply)
        dateTimeEdit.setCalendarPopup(True)
        dateTimeEdit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        try:
            dateTimeEdit.setDateTime(time_utils.date_from_string(current_value))
        except Exception:
            dateTimeEdit.setDateTime(time_utils.now())

        okButton = QPushButton("OK", self.reply)
        okButton.clicked.connect(self.reply.accept)

        layout.addWidget(dateTimeEdit)
        layout.addWidget(okButton)

        self.reply.setLayout(layout)

        if self.reply.exec_():
            return dateTimeEdit.dateTime().toString("yyyy-MM-dd HH:mm:ss")
        else:
            return current_value


class SubjectsLayout(Layout):
    """Standalone layout for the SUBJECTS tab (full-width, no left menu)."""

    # Returning to Main after a time without activity (discard_changes): the
    # names of the subjects are not checked
    leaving_without_asking = False

    def __init__(self, window: GuiWindow) -> None:
        super().__init__(window)
        self._highlight_nav_button(self.subjects_button)
        manager.table = DataTable.SUBJECTS
        self.draw()

    def draw(self) -> None:
        self.subjects_button.setDisabled(True)

        self.central_layout = QStackedLayout()
        self.addLayout(self.central_layout, 5, 2, 45, 196)
        self.page1 = QWidget()
        self.page1.setStyleSheet("background-color:white")
        self.page1Layout = DfLayout(self.window, 45, 196, subjects_only=True)
        self.page1.setLayout(self.page1Layout)
        self.page2 = QWidget()
        self.page2.setStyleSheet("background-color:white")
        self.page2Layout = PlotLayout(self.window, 45, 196)
        self.page2.setLayout(self.page2Layout)

        self.central_layout.addWidget(self.page1)
        self.central_layout.addWidget(self.page2)
        self.central_layout.setCurrentWidget(self.page1)

        self.page1Layout.plot_change_requested.connect(self.change_to_plot)
        self.page2Layout.data_from_plot_change_requested.connect(self.change_to_df)

        self.update_data()

    def change_to_plot(self, signal: str) -> None:
        if self.page1Layout.df["name"].duplicated().any():
            text = "There are repeated names in the subjects table."
            QMessageBox.information(self.window, "WARNING", text)
            return
        elif self.page1Layout.df["name"].str.strip().eq("").any():
            text = "There are empty names in the subjects table."
            QMessageBox.information(self.window, "WARNING", text)
            return

        self.central_layout.setCurrentWidget(self.page2)
        pixmap = QPixmap()
        dpi = int(settings.get("MATPLOTLIB_DPI"))
        width = 200 * self.column_width / dpi
        height = 45 * self.row_height / dpi

        if signal == "weights":
            try:
                df = manager.sessions_summary.df
                figure = weights_plot(df, width, height)
                pixmap = utils.create_pixmap(figure)
            except Exception:
                log.error(
                    "Can not create weights plot", exception=traceback.format_exc()
                )
        else:
            path = self.page1Layout.get_path_from_subjects_row(
                cast(pd.Series, self.page1Layout.get_selected_row_series())
            )
            try:
                df = pd.read_csv(path, sep=";")
                name = cast(pd.Series, self.page1Layout.get_selected_row_series())[
                    "name"
                ]
                summary_df = manager.sessions_summary.df.loc[
                    manager.sessions_summary.df["subject"] == name
                ]
                figure = manager.subject_plot.create_plot(df, summary_df, width, height)
                pixmap = utils.create_pixmap(figure)
            except Exception:
                log.error(
                    "Can not create plot for file: " + path,
                    exception=traceback.format_exc(),
                )
        if not pixmap.isNull():
            self.page2Layout.plot_label.setPixmap(pixmap)
        else:
            self.page2Layout.plot_label.setText(
                "Plot could not be generated. Check events file."
            )

    def change_to_df(self) -> None:
        self.central_layout.setCurrentWidget(self.page1)

    def update_data(self) -> None:
        if self.central_layout.currentIndex() == 0:
            self.page1Layout.update_data()
            self.page1Layout.create_table()
        elif self.central_layout.currentIndex() == 1:
            self.page2Layout.update_data()

    def update_gui(self) -> None:
        self.update_status_label_buttons()
        if self.central_layout.currentIndex() == 0:
            self.page1Layout.update_gui()
        elif self.central_layout.currentIndex() == 1:
            self.page2Layout.update_gui()

    def cancel_edit(self) -> bool:
        """Closes the edit in progress, if any, without saving it and without
        telling (see GuiWindow.check_update_chrono).

        Returns:
            bool: True if there was an edit to close.
        """
        if not _Edit.open:
            return False
        self.page1Layout.close_edit(notify=False)
        return True

    def change_layout(self) -> bool:
        problem = _names_problem(self.page1Layout.df)
        if problem and not self.leaving_without_asking:
            QMessageBox.information(self.window, "WARNING", problem)
            return False
        return True

    def needs_more_time(self) -> bool:
        return _Edit.open

    def discard_changes(self) -> bool:
        self.leaving_without_asking = True
        return self.cancel_edit()


class PlotLayout(Layout):
    """Layout for displaying data plots."""

    data_from_plot_change_requested = pyqtSignal(str)

    def __init__(self, window: GuiWindow, rows: int, columns: int) -> None:
        """Initializes the PlotLayout.

        Args:
            window (GuiWindow): The parent window.
            rows (int): Number of rows.
            columns (int): Number of columns.
        """
        super().__init__(window, stacked=True, rows=rows, columns=columns)
        self.draw()

    def draw(self) -> None:
        """Draws the plot layout UI."""
        self.plot_label = QLabel()
        self.addWidget(self.plot_label, 0, 0, 45, 200)

        self.create_and_add_button("CLOSE", 1, 177, 20, 2, self.close, "Close the plot")

    def update_data(self) -> None:
        """Updates the plot data (placeholder)."""
        pass

    def close(self) -> None:
        """Closes the plot and signals the change."""
        self.data_from_plot_change_requested.emit("")


class VideoLayout(Layout):
    """Layout for playing behavioral videos with playback controls."""

    data_from_video_change_requested = pyqtSignal(str)

    def __init__(self, window: GuiWindow, rows: int, columns: int) -> None:
        """Initializes the VideoLayout.

        Args:
            window (GuiWindow): The parent window.
            rows (int): Number of rows.
            columns (int): Number of columns.
        """
        super().__init__(window, rows=rows, columns=columns)
        self.video_path = ""
        self.ended = False  # the last frame was reached
        self.draw()

    def draw(self) -> None:
        """Draws the video playback UI."""
        self.video_label = QLabel()
        self.addWidget(self.video_label, 0, 0, 45, 200)

        self.speed = 1.0
        self.speed_text = "Speed: x" + str(self.speed)

        self.create_and_add_button(
            "CLOSE", 1, 177, 20, 2, self.close, "Close the video"
        )
        self.create_and_add_button(
            "PLAY/PAUSE", 8, 160, 20, 2, self.play_pause, "Play or pause the video"
        )
        self.speed_label = self.create_and_add_label(
            self.speed_text, 11, 166, 15, 2, "black"
        )
        self.create_and_add_button(
            "SPEED x 2",
            14,
            170,
            15,
            2,
            self.double_speed,
            "Double the video speed",
        )
        self.create_and_add_button(
            "SPEED / 2",
            14,
            155,
            15,
            2,
            self.half_speed,
            "Halve the video speed",
        )
        self.create_and_add_button(
            "1 FRAME >",
            17,
            170,
            15,
            2,
            self.forward_frame,
            "Skip forward 1 frame",
        )
        self.create_and_add_button(
            "< 1 FRAME",
            17,
            155,
            15,
            2,
            self.backward_frame,
            "Skip backward 1 frame",
        )
        self.create_and_add_button(
            "10 SECONDS >>",
            20,
            170,
            15,
            2,
            self.forward_ten_seconds,
            "Skip forward 10 seconds",
        )
        self.create_and_add_button(
            "<< 10 SECONDS",
            20,
            155,
            15,
            2,
            self.backward_ten_seconds,
            "Skip backward 10 seconds",
        )
        self.create_and_add_button(
            "5 MINUTES >>>",
            23,
            170,
            15,
            2,
            self.forward_five_minutes,
            "Skip forward 5 minutes",
        )
        self.create_and_add_button(
            "<<< 5 MINUTES",
            23,
            155,
            15,
            2,
            self.backward_five_minutes,
            "Skip backward 5 minutes",
        )
        self.create_and_add_button(
            "Previous video",
            26,
            155,
            15,
            2,
            self.previous_video,
            "Play the previous video",
        )
        self.create_and_add_button(
            "Next video",
            26,
            170,
            15,
            2,
            self.next_video,
            "Play the next video",
        )

    def next_video(self) -> None:
        path = time_utils.next_video_path(self.video_path)
        if path is not None:
            self.stop_button_clicked()
            self.start_video(path, 0)

    def previous_video(self) -> None:
        path = time_utils.previous_video_path(self.video_path)
        if path is not None:
            self.stop_button_clicked()
            self.start_video(path, 0)

    def start_video(self, path: str, seconds: int, frame: int = -1) -> None:
        """Starts video playback from a specific frame or time.

        Args:
            path (str): The path to the video file.
            seconds (int): The number of seconds to skip, used only if frame
                is not known (approximate: assumes a constant fps).
            frame (int): The exact frame to start at, from the video's CSV
                (see frame_from_video_csv). -1 if not known.
        """
        self.video_path = path
        self.ended = False
        try:
            self.cap = cv2.VideoCapture(path)
            self.fps = int(self.cap.get(cv2.CAP_PROP_FPS))
            self.total_frames = self.cap.get(cv2.CAP_PROP_FRAME_COUNT)
            self.millisecs = int(1000.0 / self.fps / self.speed)

            if frame >= 0:
                if self.total_frames > 0:
                    frame = int(min(frame, self.total_frames - 1))
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, frame)
            elif seconds > 0:
                frames_to_skip = int(self.fps * seconds)
                new_frame_position = min(frames_to_skip, self.total_frames - 60)
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, new_frame_position)

            self.timer = QTimer()
            self.timer.setTimerType(Qt.PreciseTimer)
            self.timer.timeout.connect(self.next_frame_slot)
            self.timer.start(self.millisecs)
        except Exception:
            pass

    def play_pause(self) -> None:
        """Toggles video playback (play/pause)."""
        try:
            if self.timer.isActive():
                self.timer.stop()
            else:
                self.timer.start()
        except Exception:
            pass

    def double_speed(self) -> None:
        """Doubles the video playback speed."""
        try:
            if self.speed < 2:
                self.speed *= 2
            self.millisecs = int(1000.0 / self.fps / self.speed)
            self.speed_text = "Speed: x" + str(self.speed)
            self.timer.setInterval(self.millisecs)
            self.speed_label.setText(self.speed_text)
        except Exception:
            pass

    def half_speed(self) -> None:
        """Halves the video playback speed."""
        try:
            if self.speed > 0.06:
                self.speed /= 2
            self.millisecs = int(1000.0 / self.fps / self.speed)
            self.speed_text = "Speed: x" + str(self.speed)
            self.timer.setInterval(self.millisecs)
            self.speed_label.setText(self.speed_text)
        except Exception:
            pass

    def forward_frame(self) -> None:
        """Moves the video forward by one frame."""
        try:
            if self.timer.isActive():
                self.timer.stop()
            self.next_frame_slot()
        except Exception:
            pass

    def backward_frame(self) -> None:
        """Moves the video backward by one frame."""
        try:
            if self.timer.isActive():
                self.timer.stop()
            if self.cap.isOpened():
                current_frame = self.cap.get(cv2.CAP_PROP_POS_FRAMES)
                new_frame_position = max(0, current_frame - 2)
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, new_frame_position)
                self.next_frame_slot()
        except Exception:
            pass

    def forward_ten_seconds(self) -> None:
        """Skips video forward by 10 seconds."""
        try:
            if self.cap.isOpened():
                current_frame = self.cap.get(cv2.CAP_PROP_POS_FRAMES)
                frames_to_skip = int(self.fps * 10)
                new_frame_position = min(
                    current_frame + frames_to_skip, self.total_frames - 1
                )
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, new_frame_position)
                self.next_frame_slot()
        except Exception:
            pass

    def backward_ten_seconds(self) -> None:
        """Skips video backward by 10 seconds."""
        try:
            if self.cap.isOpened():
                current_frame = self.cap.get(cv2.CAP_PROP_POS_FRAMES)
                frames_to_skip = int(self.fps * 10)
                new_frame_position = max(0, current_frame - frames_to_skip)
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, new_frame_position)
                self.next_frame_slot()
        except Exception:
            pass

    def forward_five_minutes(self) -> None:
        """Skips video forward by 5 minutes."""
        try:
            if self.cap.isOpened():
                current_frame = self.cap.get(cv2.CAP_PROP_POS_FRAMES)
                frames_to_skip = int(self.fps * 60 * 5)
                new_frame_position = min(
                    current_frame + frames_to_skip, self.total_frames - 1
                )
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, new_frame_position)
                self.next_frame_slot()
        except Exception:
            pass

    def backward_five_minutes(self) -> None:
        """Skips video backward by 5 minutes."""
        try:
            if self.cap.isOpened():
                current_frame = self.cap.get(cv2.CAP_PROP_POS_FRAMES)
                frames_to_skip = int(self.fps * 60 * 5)
                new_frame_position = max(0, current_frame - frames_to_skip)
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, new_frame_position)
                self.next_frame_slot()
        except Exception:
            pass

    def stop_button_clicked(self) -> None:
        """Stops the video playback and releases resources."""
        try:
            self.timer.stop()
            self.cap.release()
        except Exception:
            pass

    def close(self) -> None:
        """Closes the video layout and saves playback data."""
        self.stop_button_clicked()
        self.data_from_video_change_requested.emit("")

    def is_playing(self) -> bool:
        """True while the video is playing (not paused, stopped or ended)."""
        try:
            return self.timer.isActive() and not self.ended
        except (AttributeError, RuntimeError):
            return False  # no video started yet

    def next_frame_slot(self) -> None:
        """Handles the next frame timer event to update the video display."""

        ret, frame = self.cap.read()
        self.ended = not ret
        if ret:
            img = QImage(
                frame.data,
                frame.shape[1],
                frame.shape[0],
                frame.strides[0],
                QImage.Format_BGR888,
            )

            pix = QPixmap.fromImage(img)
            self.video_label.setPixmap(pix)

    def update_data(self) -> None:
        """Updates the video data (placeholder)."""
        pass
