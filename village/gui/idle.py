"""The return of the GUI to Main after a time without using the mouse or the
keyboard (see GuiWindow.check_update_chrono). Without Qt, so it can be tested.

From every view, so the system never stays where no subject can be detected:
Tasks, Calibration and Settings, and an edit of a table, keep it in
MANUAL_MODE, and the question of EXIT in QUIT_APP. What is being changed is
discarded.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

# The time without activity is this many times SCREENSAVE_TIME in the views
# whose work can take long (Layout.needs_more_time)
LONG_WORK_FACTOR = 3


class View(Protocol):
    """What return_to_main_if_idle uses of a Layout."""

    def needs_more_time(self) -> bool: ...

    def is_busy(self) -> bool: ...

    def discard_changes(self) -> bool: ...

    def main_button_clicked(self) -> None: ...


def idle_limit(screensave_time: int, view: View) -> int:
    """The seconds without activity after which the GUI returns to Main from
    this view: SCREENSAVE_TIME, or LONG_WORK_FACTOR times longer if its work
    can take long."""
    if view.needs_more_time():
        return LONG_WORK_FACTOR * screensave_time
    return screensave_time


def return_to_main_if_idle(
    idle_seconds: float,
    screensave_time: int,
    view: View,
    in_main: bool,
    close_dialogs: Callable[[], bool],
) -> str:
    """Called on every update of the GUI. Once the time without activity is
    over, and the view is not busy (it waits until a video or a calibration
    ends), it takes one step per update, so a window being closed is not torn
    down with its layout in the same update:

    1. it closes the dialog or popup open, as if cancelled;
    2. it discards what is being changed in the view (closing an edit window
       takes an update too);
    3. it opens Main.

    In Main, only the first step.

    Returns:
        str: The step taken: "dialogs", "discarded", "main", or "" (none).
    """
    if idle_seconds <= idle_limit(screensave_time, view) or view.is_busy():
        return ""
    if close_dialogs():
        return "dialogs"
    if in_main:
        return ""
    if view.discard_changes():
        return "discarded"
    view.main_button_clicked()
    return "main"
