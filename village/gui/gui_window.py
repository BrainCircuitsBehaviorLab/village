from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt5.QtCore import QEvent, QObjectCleanupHandler, QTimer
from PyQt5.QtWidgets import QApplication, QDialog, QWidget

from village.gui.calibration_layout import CalibrationLayout
from village.gui.data_layout import DataLayout, SubjectsLayout
from village.gui.idle import return_to_main_if_idle
from village.gui.main_layout import MainLayout
from village.gui.monitor_layout import MonitorLayout
from village.gui.settings_layout import SettingsLayout
from village.gui.tasks_layout import TasksLayout
from village.scripts import utils
from village.scripts.time_utils import time_utils
from village.settings import settings

if TYPE_CHECKING:
    from village.gui.gui import Gui
    from village.gui.layout import Layout


class GuiWindow(QWidget):
    """The main window widget for the Village application.

    Handles the switching between different layouts (Main, Monitor, Tasks, Data,
    Calibration, Settings) and manages the main update loop via a QTimer.
    """

    def __init__(self, gui: Gui) -> None:
        """Initializes the GuiWindow.

        Args:
            gui (Gui): The parent Gui controller instance.
        """
        super().__init__()
        self.gui = gui
        self.window_width: int = gui.geometry.width()
        self.window_height: int = gui.geometry.height() - 33
        self.setGeometry(0, 0, self.window_width, self.window_height)
        self.setFixedSize(self.window_width, self.window_height)
        self.setWindowTitle("Village")
        self.layout: Layout = MainLayout(self, first_draw=True)
        self.setLayout(self.layout)
        self.screensave_time: int = int(settings.get("SCREENSAVE_TIME"))
        self.update_chrono = time_utils.Chrono()
        self.update_timer = QTimer()
        self.update_timer.setInterval(settings.get("UPDATE_TIME_TABLE") * 1000)
        self.update_timer.timeout.connect(self.update_gui)
        self.update_timer.start()
        self.gui.q_app.installEventFilter(self)
        self.show()

    def eventFilter(self, source, event) -> bool:
        """Filters events to detect user activity and reset the screensaver timer.
        A dialog that opens counts too: one opened by the system (an error
        message) is closed only after the whole time without activity, not as
        soon as it opens because nobody was there before.

        Args:
            source: The object that triggered the event.
            event: The event object.

        Returns:
            bool: True if event is handled, False otherwise.
        """
        if event.type() in (QEvent.MouseButtonPress, QEvent.KeyPress, QEvent.Wheel) or (
            event.type() == QEvent.Show and isinstance(source, QDialog)
        ):
            self.update_chrono.reset()
        return super().eventFilter(source, event)

    def create_main_layout(self) -> None:
        """Switches the current view to the Main Layout."""
        self.layout.on_close()
        utils.delete_all_elements_from_layout(self.layout)
        QObjectCleanupHandler().add(self.layout)
        self.layout = MainLayout(self)
        self.setLayout(self.layout)

    def create_monitor_layout(self) -> None:
        """Switches the current view to the Monitor Layout."""
        self.layout.on_close()
        utils.delete_all_elements_from_layout(self.layout)
        QObjectCleanupHandler().add(self.layout)
        self.layout = MonitorLayout(self)
        self.setLayout(self.layout)

    def create_subjects_layout(self) -> None:
        """Switches the current view to the Subjects Layout."""
        self.layout.on_close()
        utils.delete_all_elements_from_layout(self.layout)
        QObjectCleanupHandler().add(self.layout)
        self.layout = SubjectsLayout(self)
        self.setLayout(self.layout)

    def create_tasks_layout(self) -> None:
        """Switches the current view to the Tasks Layout."""
        self.layout.on_close()
        utils.delete_all_elements_from_layout(self.layout)
        QObjectCleanupHandler().add(self.layout)
        self.layout = TasksLayout(self)
        self.setLayout(self.layout)

    def create_data_layout(self) -> None:
        """Switches the current view to the Data Layout."""
        self.layout.on_close()
        utils.delete_all_elements_from_layout(self.layout)
        QObjectCleanupHandler().add(self.layout)
        self.layout = DataLayout(self)
        self.setLayout(self.layout)

    def create_calibration_layout(self) -> None:
        """Switches the current view to the Calibration Layout."""
        self.layout.on_close()
        utils.delete_all_elements_from_layout(self.layout)
        QObjectCleanupHandler().add(self.layout)
        self.layout = CalibrationLayout(self)
        self.setLayout(self.layout)

    def create_settings_layout(self) -> None:
        """Switches the current view to the Settings Layout."""
        self.layout.on_close()
        utils.delete_all_elements_from_layout(self.layout)
        QObjectCleanupHandler().add(self.layout)
        self.layout = SettingsLayout(self)
        self.setLayout(self.layout)

    def exit_app(self) -> None:
        """Requests application exit from the parent controller."""
        self.gui.exit_app()

    def reload_app(self) -> None:
        """Requests application reload from the parent controller."""
        self.gui.reload_app()

    def update_gui(self) -> None:
        """Periodic update method called by the timer.

        Updates the current layout and checks the screensaver timer.
        """
        self.layout.check_errors()
        self.layout.update_gui()
        self.check_update_chrono()

    def check_update_chrono(self) -> None:
        """Returns to Main after a time without using the mouse or the
        keyboard, from every view, discarding what is being changed in it: see
        village/gui/idle.py.

        The time is SCREENSAVE_TIME, and 3 times longer in Tasks, Calibration
        and Settings and while a table is being edited. A dialog or popup open
        is closed first, as if cancelled; Main is opened on a later update, so
        the layout is not torn down under it.
        """
        return_to_main_if_idle(
            self.update_chrono.get_seconds(),
            self.screensave_time,
            self.layout,
            isinstance(self.layout, MainLayout),
            close_dialogs,
        )


def close_dialogs() -> bool:
    """Closes the popup and the dialog open, if any, as if cancelled: a
    question is answered with none of its buttons, so nothing is saved or
    done.

    Returns:
        bool: True if one was open.
    """
    closed = False
    popup = QApplication.activePopupWidget()
    if popup is not None:
        popup.close()
        closed = True
    modal = QApplication.activeModalWidget()
    if modal is not None:
        if isinstance(modal, QDialog):
            modal.reject()
        else:
            modal.close()
        closed = True
    return closed
