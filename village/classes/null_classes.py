import threading
from collections.abc import Callable
from typing import Any

import pandas as pd
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QWidget

from village.custom_classes.training_protocol_base import TrainingProtocolBase


class NullBpod:
    def __init__(self) -> None:
        self._current_trial = None
        self.skip_all_trials = False

    def close(self) -> None:
        pass

    def send_state_machine(self, sma: Any) -> None:
        pass

    def run_state_machine(self, sma: Any) -> None:
        pass

    def register_value(self, name: str, value: Any) -> None:
        pass

    def manual_override(
        self,
        channel_type: Any,
        channel_name: Any,
        channel_number: Any,
        value: Any,
    ) -> None:
        pass


class NullStateMachine:
    def add_state(
        self,
        state_name: Any,
        state_timer: float = 0,
        state_change_conditions: Any = None,
        output_actions: Any = (),
    ) -> None:
        if state_change_conditions is None:
            state_change_conditions = {}
        raise RuntimeError("Trying to add a state but Bpod is not connected.")

    def set_global_timer(
        self,
        timer_id: Any,
        timer_duration: Any,
        on_set_delay: int = 0,
        channel: Any | None = None,
        on_message: int = 1,
        off_message: int = 0,
        loop_mode: int = 0,
        loop_intervals: int = 0,
        send_events: int = 1,
        oneset_triggers: Any | None = None,
    ) -> None:
        pass

    def set_condition(
        self, condition_number: Any, condition_channel: Any, channel_value: Any
    ) -> None:
        pass

    def set_global_counter(
        self, counter_number: Any, target_event: Any, threshold: Any
    ) -> None:
        pass


class NullSoftCodeToBpod:
    def send(self, idx: int) -> None:
        pass

    def kill(self) -> None:
        pass


class NullTelegramBot:
    error: str = ""
    pending: dict[int, str] = {}

    def alarm(self, message: str, repeat: bool = False, report: bool = False) -> None:
        """Sends an alarm message.

        Args:
            message (str): The alarm message.
            repeat (bool, optional): If True, the alarm is resent in telegram until
                acknowledged. Defaults to False.
            report (bool, optional): If True, this is a daily report, sent
                without the alarm emoji. Defaults to False.
        """
        return

    def acknowledge(self, first_line: str, by: str) -> None:
        """Clears pending alarms matching a first line, leaving others intact.

        Args:
            first_line (str): The first line of the alarm message(s) to clear.
            by (str): Name to attribute the acknowledgment to.
        """
        return

    def acknowledge_all(self, by: str) -> None:
        """Acknowledges every pending alarm, attributing it to `by`.

        Args:
            by (str): Name to attribute the acknowledgment to.
        """
        return

    def register_custom(self, commands: list) -> None:
        """Registers custom commands collected from the project code directory.

        Args:
            commands (list): TelegramCommandBase instances.
        """
        return


class NullScale:
    error: str = ""
    trigger: Any = None
    last_weight: float = 0.0

    def start(self) -> None:
        """Starts the reader thread."""
        return

    def stop(self) -> None:
        """Stops the reader thread."""
        return

    def tare(self) -> None:
        """Tares the scale."""
        return

    def calibrate(self, weight: float) -> None:
        """Calibrates the scale using a known weight.

        Args:
            weight (float): The known weight.
        """
        return

    def get_weight(self) -> float:
        """Gets the current weight.

        Returns:
            float: The weight reading (default 0.0).
        """
        return 0.0

    def real_weight_inference(self) -> tuple[bool, float]:
        """Determines if a sequence of weight measurements represents a stable weight.

        Conditions to call it a real weight:
        - standard deviation of the last 5 measurements is
            smaller than 10% of the threshold

        Returns:
            tuple[bool, float]: (True, median_weight) if stable, else (False, 0.0).
        """

        return (False, 0.0)


class NullTempSensor:
    error: str = ""

    def start(self) -> None:
        """Starts the sensor."""
        return

    def get_temperature(self) -> tuple[float, float, str]:
        """Gets temperature and humidity.

        Returns:
            tuple[float, float, str]: Temperature, humidity, and formatted string.
        """
        return 0.0, 0.0, "0.0"


class NullChip:
    error: str = ""

    def set_pwm(self, channel: int, on: int, off: int) -> None:
        """Sets the cycle.

        Args:
            channel (int): The PWM channel.
            on (int): The on time in ticks.
            off (int): The off time in ticks.
        """
        return


class NullMotor:
    error: str = ""
    open_angle: int = 0
    close_angle: int = 0
    time_open: int = 0
    time_close: int = 0
    hold: bool = True
    current_angle: int = 0

    # Signatures mirror Motor's exactly, keywords included: this is what
    # get_motor_if_active returns for a motor switched OFF, so task code
    # written against the real API (move(), or open(hold=False)) has to be a
    # no-op here rather than a TypeError/AttributeError.
    def open(self, hold: bool | None = None, settle_ms: int = 0) -> None:
        """Opens the motor/device."""
        return

    def close(self, hold: bool | None = None, settle_ms: int = 0) -> None:
        """Closes the motor/device."""
        return

    def move(
        self,
        angle: int,
        total_ms: int = 0,
        hold: bool | None = None,
        settle_ms: int = 0,
    ) -> None:
        """Moves the motor/device to an angle."""
        return

    def disable(self) -> None:
        """Releases holding torque."""
        return


class NullSoundDevice:
    samplerate: int = 44100
    error: str = ""
    recorder: Any = None

    def load(self, load: Any, right: Any) -> None:
        """Loads sound data.

        Args:
            load (Any): Left channel data or similar.
            right (Any): Right channel data.
        """
        return

    def play(self) -> None:
        """Plays the loaded sound."""
        return

    def stop(self) -> None:
        """Stops sound playback."""
        return

    def shutdown(self) -> None:
        """No device to shut down."""
        return


class NullCollection:
    df = pd.DataFrame()

    def save_from_df(self, training: TrainingProtocolBase | None = None) -> None:
        return

    def add_entry(self, entry: list) -> None:
        return


class NullCalibrationBase(NullCollection):
    def draw(self) -> None:
        """Draws the calibration UI. Override in subclasses."""
        pass

    def change_layout(self) -> bool:
        """Called before switching away from this calibration.

        Return False to prevent the switch (e.g. unsaved changes).
        """
        return True

    def update_status_label_buttons(self) -> None:
        """Delegates status bar update to the parent CalibrationLayout."""
        return

    def update_gui(self) -> None:
        """Called periodically to refresh the UI."""
        return


class NullCamera:
    area1: list[int] = []
    area2: list[int] = []
    area3: list[int] = []
    area4: list[int] = []
    areas: list[list[int]] = []
    area1_is_triggered: bool = False
    area2_is_triggered: bool = False
    area3_is_triggered: bool = False
    area4_is_triggered: bool = False
    change: bool = False
    annotation: str = ""
    path_picture: str = ""
    error: str = ""
    trial: int = -1
    is_recording: bool = False
    timing: int = 0
    x_position: int = -1
    y_position: int = -1
    trigger_event = threading.Event()
    items_to_draw: dict[str, Any]
    # camera values and corridor exposure control, shown in the GUI
    exposure_us: int = 0
    analogue_gain: float = 0.0
    lens_position: float | None = None
    background_level: float | None = None
    exposure_target: float = 0.0
    detection_paused: bool = False

    def start_camera(self) -> None:
        """Starts the camera."""
        return

    def stop_camera(self) -> None:
        """Stops the camera."""
        return

    def close(self) -> None:
        """Stops and releases the camera."""
        return

    def start_preview_window(self) -> QWidget:
        """Starts the preview window.

        Returns:
            QWidget: A QWidget for the preview.
        """
        return QWidget()

    def stop_preview_window(self) -> None:
        """Stops the preview window."""
        return

    def start_recording(self, path_video: str = "", path_csv: str = "") -> None:
        """Starts recording.

        Args:
            path_video (str): Path for video file.
            path_csv (str): Path for CSV data.
        """
        return

    def stop_recording(self) -> None:
        """Stops recording."""
        return

    def check_hourly_occupation(self) -> None:
        """No-op for null camera."""
        return

    def check_area_extra_occupation(self) -> None:
        """No-op for null camera."""
        return

    def exposure_housekeeping(self) -> None:
        """No-op for null camera."""
        return

    def print_info_about_config(self) -> None:
        """Prints camera configuration info."""
        return

    def pre_process(self, request) -> None:
        """Preprocessing callback for frames.

        Args:
            request: The request object.
        """
        return

    def write_text(self, text: str) -> None:
        """Writes text annotation to the frame.

        Args:
            text (str): The text to write.
        """
        return

    def has_image(self) -> bool:
        """Whether the camera is giving a real image.

        Returns:
            bool: Always True.
        """
        return True

    def areas_corridor_ok(self) -> bool:
        """Checks corridor areas status.

        Returns:
            bool: True if OK.
        """
        return True

    def area_1_empty(self) -> bool:
        """Checks if area 1 is empty.

        Returns:
            bool: True if empty.
        """
        return True

    def area_2_empty(self) -> bool:
        """Checks if area 2 is empty.

        Returns:
            bool: True if empty.
        """
        return True

    def area_3_empty(self) -> bool:
        """Checks if area 3 is empty.

        Returns:
            bool: True if empty.
        """
        return True

    def area_4_empty(self) -> bool:
        """Checks if area 4 is empty.

        Returns:
            bool: True if empty.
        """
        return True

    def take_picture(self) -> None:
        """Takes a picture."""
        return


class NullScreen(QWidget):
    error: str = ""
    recorder: Any = None
    background_color = None
    width_px: int = 0
    height_px: int = 0

    def start_drawing(self) -> None:
        """Starts the drawing mode."""
        return

    def stop_drawing(self) -> None:
        """Stops the drawing mode."""
        return

    def load_draw_function(
        self,
        draw_fn: Callable | None,
        image: str | None = None,
        video: str | None = None,
    ) -> None:
        """Loads a drawing function and media.

        Args:
            draw_fn (Optional[Callable]): The drawing function.
            image (str | None): Image path.
            video (str | None): Video path.
        """
        return

    def load_image(self, file: str) -> None:
        """Loads an image.

        Args:
            file (str): The file path.
        """
        return

    def load_video(self, file: str, volume_gain: float = 0.1) -> None:
        """Loads a video.

        Args:
            file (str): The file path.
            volume_gain (float): Factor applied to the video's audio. Defaults
                to 0.1.
        """
        return

    def get_video_frame(self) -> QImage | None:
        """Gets the current video frame.

        Returns:
            Optional[QImage]: The current frame as a QImage.
        """
        return None


class NullTouch:
    error: str = ""

    def stop(self) -> None:
        return


class NullGpio:
    error: str = ""

    def start(self) -> None:
        return

    def stop(self) -> None:
        return

    def set_on(self) -> None:
        return

    def set_off(self) -> None:
        return


class NullHeadFixed:
    """Stand-in for the head-fixed board when it is not used or not connected:
    every command does nothing."""

    error: str = ""
    name: str = "head_fixed"
    port: str = ""
    magnet_on: bool = False

    def __init__(self) -> None:
        self.lick_count: list[int] = [0, 0]
        self.on_lick: Any = None

    def magnet(self, power: float) -> None:
        return

    def magnet_off(self) -> None:
        return

    def servo(self, angle: float, time_ms: int = 0) -> None:
        return

    def servo_off(self) -> None:
        return

    def status(self, timeout: float = 1.0) -> dict[str, str] | None:
        return None

    def reset_lick_count(self) -> None:
        return

    def close(self) -> None:
        return


class NullLEDStrip:
    """Base class for LED strip"""

    error: str = ""
    num_leds: int = 10

    def set_led_color(
        self, index: int, red: int, green: int, blue: int, white: int = 0
    ) -> None:
        """Set the color of a specific LED"""
        print(f"Dummy LED {index} changed to {(red, green, blue, white)}")

    def fill_strip(
        self, red: int = 0, green: int = 0, blue: int = 0, white: int = 0
    ) -> None:
        """Set every LED to the same color"""
        print(f"Dummy LED strip filled with {(red, green, blue, white)}")

    def update_strip(self, sleep_duration: float | None = None) -> None:
        """Update the LED strip to show changes"""
        print("Dummy LED strip updated")

    def clear_strip(self) -> None:
        """Clear all LEDs"""
        print("Dummy LED strip cleared")
