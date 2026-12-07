import os
import sys
import traceback
from pathlib import Path

from PyQt5.QtGui import QFont, QGuiApplication, QIcon
from PyQt5.QtWidgets import QApplication

from village.devices.camera import cam_box, cam_corridor
from village.devices.external_camera import external_camera
from village.devices.head_fixed import head_fixed
from village.devices.sound_device import sound_device
from village.gui.gui_window import GuiWindow
from village.scripts.log import log
from village.settings import settings

# how long closing the app waits for the external camera to stop recording
EXTERNAL_CAMERA_STOP_WAIT_S = 10


def log_uncaught_exception(exc_type, exc_value, exc_traceback) -> None:
    """Logs an exception not caught in a GUI callback (button, timer...).

    Without a custom sys.excepthook, PyQt5 aborts the whole application on
    any exception not caught in a slot, even with a session running.
    """
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    try:
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
        log.error("Error in the GUI", exception=text)
    except Exception:
        sys.__excepthook__(exc_type, exc_value, exc_traceback)


class Gui:
    """Main GUI application controller.

    Manages the application lifecycle, including initializing the main window,
    handling secondary screens (behavior window), and managing application exit/reload.
    """

    def __init__(self) -> None:
        """Initializes the GUI application."""
        sys.excepthook = log_uncaught_exception
        self.q_app = QApplication.instance()
        self.q_app.setStyle("Fusion")
        QFont.insertSubstitution("DejaVu Sans Condensed", "Cantarell")
        self.q_app.setFont(QFont("DejaVu Sans Condensed", 9))
        self.q_app.setStyleSheet(
            "* { font-family: 'DejaVu Sans Condensed'; font-size: 9pt; }"
            "QLineEdit:disabled { background-color: #f0f0f0; }"
            # Explicit tooltip colors: with the Fusion style and the Raspberry Pi
            # desktop palette, tooltips would otherwise show light text on a light
            # background (e.g. the Hold position tooltip of the motors dialog).
            "QToolTip { background-color: white; color: black;"
            " font-size: 10pt; padding: 4px; }"
        )

        # put a pretty icon
        iconpath = Path(__file__).parent.parent.parent / "resources/favicon.ico"
        self.q_app.setWindowIcon(QIcon(str(iconpath)))  # Set the icon

        # get the resolution of the primary monitor
        primary_screen = QGuiApplication.screens()[0]
        self.geometry = primary_screen.geometry()

        self.gui_window = GuiWindow(self)

    def exit_app(self) -> None:
        """Exits the application gracefully.

        Stops recordings, logs the end of the session, and quits the Qt application.
        """
        log.end("VILLAGE")
        cam_corridor.stop_recording()
        cam_box.stop_recording()
        external_camera.stop()
        external_camera.wait_until_done(EXTERNAL_CAMERA_STOP_WAIT_S)
        cam_corridor.close()
        cam_box.close()
        sound_device.shutdown()
        head_fixed.close()  # switches the electromagnet off
        self.q_app.quit()
        sys.exit()

    def reload_app(self) -> None:
        """Reloads the application by restarting the process.

        Stops recordings, syncs settings, and re-executes the current script.
        This is useful for applying configuration changes that require a restart.
        """
        try:  # can fail if we are changing the system name
            log.end("VILLAGE")
        except Exception:
            pass
        cam_corridor.stop_recording()
        cam_box.stop_recording()
        external_camera.stop()
        external_camera.wait_until_done(EXTERNAL_CAMERA_STOP_WAIT_S)
        sound_device.shutdown()
        # The board keeps its state when Village restarts: switch the
        # electromagnet off before
        head_fixed.close()
        settings.sync()
        self.q_app.quit()
        python = sys.executable
        os.execv(python, [python] + sys.argv)
