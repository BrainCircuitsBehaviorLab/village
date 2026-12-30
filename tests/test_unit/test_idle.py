"""The return of the GUI to Main after a time without activity
(village/gui/idle.py), with a fake view instead of a Qt layout."""

from village.gui.idle import LONG_WORK_FACTOR, idle_limit, return_to_main_if_idle

SCREENSAVE = 300


class FakeView:
    def __init__(
        self, more_time: bool = False, busy: bool = False, windows: int = 0
    ) -> None:
        self.more_time = more_time
        self.busy = busy
        self.windows = windows  # edit windows closed by discard_changes
        self.discarded = 0
        self.left = 0

    def needs_more_time(self) -> bool:
        return self.more_time

    def is_busy(self) -> bool:
        return self.busy

    def discard_changes(self) -> bool:
        self.discarded += 1
        if self.windows:
            self.windows -= 1
            return True
        return False

    def main_button_clicked(self) -> None:
        self.left += 1


class Dialogs:
    """The dialogs open: each call closes one."""

    def __init__(self, open_dialogs: int = 0) -> None:
        self.open = open_dialogs

    def __call__(self) -> bool:
        if self.open:
            self.open -= 1
            return True
        return False


def step(seconds: float, view: FakeView, dialogs: Dialogs, in_main=False) -> str:
    return return_to_main_if_idle(seconds, SCREENSAVE, view, in_main, dialogs)


def test_the_limit_is_longer_where_the_work_takes_longer() -> None:
    assert idle_limit(SCREENSAVE, FakeView()) == SCREENSAVE
    assert idle_limit(SCREENSAVE, FakeView(more_time=True)) == 3 * SCREENSAVE
    assert LONG_WORK_FACTOR == 3


def test_nothing_before_the_limit() -> None:
    view = FakeView()
    assert step(SCREENSAVE, view, Dialogs(1)) == ""
    long_view = FakeView(more_time=True)
    assert step(3 * SCREENSAVE - 1, long_view, Dialogs()) == ""
    assert view.left == long_view.left == 0


def test_after_the_limit_it_returns_to_main() -> None:
    view = FakeView()
    assert step(SCREENSAVE + 1, view, Dialogs()) == "main"
    assert view.discarded == 1 and view.left == 1
    long_view = FakeView(more_time=True)
    assert step(3 * SCREENSAVE + 1, long_view, Dialogs()) == "main"


def test_it_waits_while_the_view_is_busy() -> None:
    view = FakeView(busy=True)
    assert step(10 * SCREENSAVE, view, Dialogs(1)) == ""
    view.busy = False  # the video or the calibration ended
    assert step(10 * SCREENSAVE, view, Dialogs()) == "main"


def test_one_step_per_update() -> None:
    """Two dialogs open (a question over an edit window), then the edit
    window closed by discard_changes, then Main: an update each."""
    view = FakeView(windows=1)
    dialogs = Dialogs(2)
    steps = [step(SCREENSAVE + 1, view, dialogs) for _ in range(5)]
    assert steps == ["dialogs", "dialogs", "discarded", "main", "main"]
    assert view.left == 2  # the last one, already in Main in the real GUI


def test_in_main_only_the_dialogs_are_closed() -> None:
    """The question of EXIT (QUIT_APP) is closed, as if answered No."""
    view = FakeView()
    dialogs = Dialogs(1)
    assert step(SCREENSAVE + 1, view, dialogs, in_main=True) == "dialogs"
    assert step(SCREENSAVE + 1, view, dialogs, in_main=True) == ""
    assert view.discarded == view.left == 0
