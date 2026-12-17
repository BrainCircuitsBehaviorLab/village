import datetime
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from threading import Thread, current_thread
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
import requests  # type: ignore

from village.classes.calibrations import Calibrations
from village.classes.enums import (
    Actions,
    Active,
    ControllerEnum,
    Cycle,
    CycleDay,
    DataTable,
    Info,
    OldVersion,
    Save,
    State,
    SyncType,
)
from village.classes.null_classes import NullCamera, NullHeadFixed, NullTouch
from village.classes.subject import Subject
from village.controllers.bpod_controller import bpod
from village.custom_classes.after_session_base import AfterSessionBase
from village.custom_classes.auto_no_mouse_base import AutoNoMouseBase
from village.custom_classes.camera_area_base import CameraAreaBase
from village.custom_classes.camera_draw_base import CameraDrawBase
from village.custom_classes.camera_trigger_base import CameraTriggerBase
from village.custom_classes.change_cycle_base import ChangeCycleBase
from village.custom_classes.direct_functions_base import DirectFunctionsBase
from village.custom_classes.gpio_trigger_base import GpioTriggerBase
from village.custom_classes.online_plot_base import OnlinePlotBase
from village.custom_classes.scale_trigger_base import ScaleTriggerBase
from village.custom_classes.session_plot_base import SessionPlotBase
from village.custom_classes.subject_plot_base import SubjectPlotBase
from village.custom_classes.task_base import TaskBase
from village.custom_classes.telegram_command_base import TelegramCommandBase
from village.custom_classes.touch_trigger_base import TouchTriggerBase
from village.custom_classes.training_protocol_base import TrainingProtocolBase
from village.data import data
from village.devices.chip import (
    ir_light_box,
    ir_light_corridor,
    visible_light_box,
    visible_light_corridor,
)
from village.devices.external_camera import external_camera
from village.devices.gpio import gpio
from village.devices.scale import scale_box
from village.devices.screen import screen
from village.devices.sound_device import sound_device
from village.devices.temp_sensor import temp_sensor
from village.scripts import multi_box_sync, utils
from village.scripts.csv_tail import CsvTail
from village.scripts.log import log
from village.scripts.time_utils import time_utils
from village.settings import settings

if TYPE_CHECKING:
    from village.devices.camera import Camera
    from village.devices.head_fixed import HeadFixed
    from village.devices.touch import Touch

# MULTI_BOX_PROJECT: a box that has no sessions also takes the data of its
# subjects from the other boxes this often (seconds), so a subject moved to it
# from another box starts with its history and training state up to date.
MULTI_BOX_PERIOD_S = 3600

# Seconds to wait for the task thread to stop when a session ends, before
# saving anyway (see Manager.stop_task_thread).
TASK_STOP_TIMEOUT = 5


class Manager:
    """
    Data class manages the state and operations related to the village data.

    Attributes:
        subject (Subject): Instance of Subject class.
        task (TaskBase): Instance of TaskBase class.
        training (Training): Instance of Training class.
        bpod (BpodController): Instance of BpodController class.
        state (State): Current state of the system.
        table (DataTable): Data table type.
        rfid_reader (Active): RFID reader settings.
        info (Info): Information settings.
        actions (Actions): Actions settings.
        visible_box_cycle (Cycle): Visible light cycle of the box.
        ir_box_cycle (Cycle): Infrared light cycle of the box.
        status_parts (list[str]): The 8 pieces of the status bar text, each
            shown in its own label, laid out as a 4x2 grid (row-major): top
            row is system name/task/RFID/state, bottom row is project/
            subject/cycle/state description.
        day (bool): Indicates if it's day.
        changing_settings (bool): Indicates if settings are being changed.
        tasks (dict[str, type]): Dictionary of tasks.
        errors (str): Error messages.
        events (Collection): Collection of events.
        sessions_summary (Collection): Collection of session summaries.
        subjects (Collection): Collection of subjects.
        temperatures (Collection): Collection of temperature data.
        process (Thread): Thread for running tasks.
    """

    def __init__(self) -> None:
        """Initializes the Manager's state from the settings.

        Nothing here touches the disk, the log or the hardware, so importing
        village has no side effects (the API docs, tests, scripts). That is
        done by start(), which main.py calls once, at startup.
        """
        self.subject = Subject()
        self.task = TaskBase()
        self.training: TrainingProtocolBase = TrainingProtocolBase()
        self.subject_plot: SubjectPlotBase = SubjectPlotBase()
        self.session_plot: SessionPlotBase = SessionPlotBase()
        self.online_plot: OnlinePlotBase = OnlinePlotBase()
        self.after_session: AfterSessionBase = AfterSessionBase()
        self.change_cycle: ChangeCycleBase = ChangeCycleBase()
        self.camera_trigger: CameraTriggerBase = CameraTriggerBase()
        self.camera_draw: CameraDrawBase = CameraDrawBase()
        # BOX area index (1-4) -> CustomAreaBase overriding that area's shape.
        self.custom_areas: dict[int, CameraAreaBase] = {}
        # Project-provided WaterCalibrationTaskBase subclass, used by the
        # Water Calibration panel instead of the built-in Bpod one when the
        # project's controller isn't Bpod. None if not provided.
        self.water_calibration_task_class: type | None = None
        self.custom_telegram_commands: list[TelegramCommandBase] = []
        self.touch_trigger: TouchTriggerBase = TouchTriggerBase()
        self.gpio = gpio
        self.gpio_trigger: GpioTriggerBase = GpioTriggerBase()
        self.scale_box = scale_box
        self.scale_trigger: ScaleTriggerBase = ScaleTriggerBase()
        self._auto_no_mouse_instances: dict[str, AutoNoMouseBase] = {
            "": AutoNoMouseBase()
        }
        self._state: State = State.WAIT
        # monotonic time when the system last left a heavy-work state (see
        # State.is_heavy_work and camera_gap_expected)
        self.heavy_work_end: float = 0.0
        self.previous_state_wait: bool = True
        self.calibrating: bool = False
        self.table: DataTable | str = DataTable.EVENTS
        self.rfid_reader: Active = settings.get("RFID_READER")
        self.visible_box_cycle: Cycle = settings.get("VISIBLE_BOX")
        self.ir_box_cycle: Cycle = settings.get("IR_BOX")
        self.info: Info = settings.get("INFO")
        self.actions: Actions = settings.get("ACTIONS")
        self.status_parts: list[str] = []
        self.weight: float = np.nan
        # Columns that identify the row of the last session saved in
        # sessions_summary (None if it was not saved)
        self.summary_row: dict[str, str] | None = None
        self.changing_settings: bool = False
        self.tasks: dict[str, type] = {}
        self.errors: str = ""
        self.max_time_counter: int = 1
        self.functions: list[Callable] = [lambda: None for _ in range(99)]
        self.raw_session_df = pd.DataFrame()
        self.old_session_df = pd.DataFrame()
        self.old_session_raw_df = pd.DataFrame()
        self.rt_session_path = str(
            Path(settings.get("SESSIONS_DIRECTORY"), "session.csv")
        )
        self.raw_session_reader = CsvTail(self.rt_session_path)

        # init
        self.cycle_change_detector = time_utils.CycleChangeDetector(
            settings.get("DAYTIME") or "08:00", settings.get("NIGHTTIME") or "20:00"
        )
        self.controller_type = settings.get("BEHAVIOR_CONTROLLER")
        self.use_of_corridor: bool = settings.get("USE_CORRIDOR") == Active.ON
        self.use_of_box_chip: bool = settings.get("USE_BOX_BOARD") == Active.ON
        self.old_version_rfid: bool = settings.get("OLD_VERSION") == OldVersion.V01
        self.old_version_motor: bool = settings.get("OLD_VERSION") != OldVersion.OFF
        if self.controller_type == ControllerEnum.BPOD:
            self.bpod = bpod
        self.detections = time_utils.TimestampTracker(
            hours=int(settings.get("NO_DETECTION_HOURS") or 6)
        )
        self.sessions = time_utils.TimestampTracker(
            hours=int(settings.get("NO_SESSION_HOURS") or 6)
        )
        self.hour_change_detector = time_utils.HourChangeDetector()
        self.mice_alarm_sent_for: str = ""
        self.detection_change = True
        self.error_in_manual_task = False
        self.rfid_changed = False
        self.change_cycle_flag = False
        self.after_session_flag = False
        # MULTI_BOX_PROJECT: time of the last pass (monotonic); -inf so the
        # first one is done as soon as the system is waiting
        self.multi_box_last_pass = float("-inf")
        self.getting_weights = False
        self.log_weight = False
        self.taring_scale = False
        self.taring_scale_box = False

        self.healthchecks_url = settings.get("HEALTHCHECKS_URL")

        self.cam_box: Camera | NullCamera = NullCamera()
        self.touch: Touch | NullTouch = NullTouch()
        # Set by main.py once the board is connected (it is not imported here:
        # the manager is imported before the log starts)
        self.head_fixed: HeadFixed | NullHeadFixed = NullHeadFixed()
        self.direct_functions: DirectFunctionsBase = DirectFunctionsBase()
        self.calibrations: Calibrations = Calibrations()
        self.task.calibrations = self.calibrations

    def start(self) -> None:
        """Prepares the system at startup: the project's directories, the
        example project (the first time), the data collections (events,
        sessions...), the log, and the Bpod connection check.

        Called once by main.py, before the devices are imported, so the
        startup messages they log are recorded in the events too.
        """
        utils.change_system_directory_settings()
        utils.copy_demo_project()
        utils.create_directories()
        self.create_collections()
        log.event = self.events
        log.temp = self.temperatures
        log.active_history = self.active_history
        log.start("VILLAGE")
        if self.controller_type == ControllerEnum.BPOD:
            self.bpod.check_connection()

    @property
    def state(self) -> State:
        """The current state of the system."""
        return self._state

    @state.setter
    def state(self, value: State) -> None:
        if self._state.is_heavy_work() and not value.is_heavy_work():
            self.heavy_work_end = time.monotonic()
        self._state = value

    def triggers_active(self) -> bool:
        """Whether the project's camera and touch triggers are called: while a
        task is running and its start() has finished (so they can use what
        start() defines), but not in a calibration, which also runs as a
        manual task but has nothing the project's triggers expect."""
        return (
            self.state.task_is_running() and self.task.started and not self.calibrating
        )

    def camera_gap_expected(self, grace_s: float = 10.0) -> bool:
        """Whether the cameras may be missing frames because of heavy work.

        True while in a heavy-work state (saving or syncing data) and for
        grace_s seconds after leaving it. The camera watchdog does not count
        a lack of frames in that window as a camera failure.

        Args:
            grace_s (float): Seconds after the heavy work still tolerated.

        Returns:
            bool: True if a lack of frames is expected now.
        """
        return (
            self._state.is_heavy_work()
            or time.monotonic() - self.heavy_work_end < grace_s
        )

    @property
    def auto_no_mouse(self) -> AutoNoMouseBase:
        """Return the AutoNoMouse instance for the current task, or the generic one."""
        task_name = getattr(self.task, "name", "")
        return self._auto_no_mouse_instances.get(
            task_name
        ) or self._auto_no_mouse_instances.get("", AutoNoMouseBase())

    def create_collections(self) -> None:
        """Loads the project's data collections (see village.data.Data,
        which needs SYSTEM_DIRECTORY set up first -- this runs right after
        that) and aliases them here so existing manager.events/
        manager.sessions_summary/etc. call sites keep working unchanged."""
        data.load()
        self.data = data
        self.events = data.events
        self.sessions_summary = data.sessions_summary
        self.subjects = data.subjects
        self.temperatures = data.temperatures
        self.deleted_sessions = data.deleted_sessions
        self.active_history = data.active_history

    def get_subject_from_tag(self, tag: str) -> bool:
        """Retrieves a subject based on their RFID tag.

        Args:
            tag (str): The RFID tag string.

        Returns:
            bool: True if subject found, False otherwise.
        """
        subject_series = self.subjects.get_last_entry(column="tag", value=tag)

        if subject_series is None:
            log.error("Subject with tag: " + tag + " not found")
            return False
        else:
            self.subject.subject_series = subject_series
            return True

    def update_text(self) -> None:
        """Updates the status text with the system name and the current
        state, subject, task, cycle and project name info."""
        system_name = settings.get("SYSTEM_NAME")
        state_name = self.state.name
        state_description = self.state.description
        subject_name = self.subject.name
        task_name = self.task.name
        rfid_reader_name = self.rfid_reader.name
        mode = settings.get("CORRIDOR_CYCLE_MODE")
        if mode == CycleDay.DAY:
            cycle_name = "DAY (MANUAL)"
        elif mode == CycleDay.NIGHT:
            cycle_name = "NIGHT (MANUAL)"
        else:
            cycle_name = "DAY (AUTO)" if self.corridor_cycle_is_day else "NIGHT (AUTO)"
        try:
            project_text = settings.get("PROJECT_DIRECTORY")
            project_text = Path(project_text).name
        except Exception:
            project_text = ""

        # Laid out as a 4-column x 2-row grid (row-major): top row is
        # SYSTEM_NAME/TASK/RFID/STATE, bottom row is PROJECT/SUBJECT/CYCLE/description.
        self.status_parts = [
            "SYSTEM_NAME: " + system_name,
            "TASK: " + task_name,
            "RFID: " + rfid_reader_name,
            "STATE: " + state_name,
            "PROJECT: " + project_text,
            "SUBJECT: " + subject_name,
            "CYCLE: " + cycle_name,
            "(" + state_description + ")",
        ]

    def multiple_detections(self, multiple: bool) -> bool:
        """Checks if multiple RFID tags were detected.

        Args:
            multiple (bool): The multiple detection flag from the RFID reader.

        Returns:
            bool: True if multiple tags detected, False otherwise.
        """
        if multiple:
            log.info(
                "Multiple tags detected in the last seconds",
                subject=self.subject.name,
            )
            return True
        return False

    def launch_task_manual(self) -> bool:
        """Launches a task in manual mode.

        Returns:
            bool: True if launched successfully, False otherwise.
        """
        # Fresh clock reference, so the whole session uses the current wall clock
        time_utils.sync()
        try:
            self.task.create_paths()
            self.task.cam_box = self.cam_box
            self.task.custom_areas = self.custom_areas
            if self.subject.name != "None":
                self.task.cam_box.start_recording(
                    self.task.video_path, self.task.video_data_path
                )
                external_camera.start(self.task.filename, self.subject.name)
            self.weight = np.nan
            self.task.controller_type = self.controller_type
            self.task.calibrations = self.calibrations
            self.task.functions = self.functions
            self.direct_functions.task = self.task
            self.camera_trigger.task = self.task
            self.touch_trigger.task = self.task
            self.gpio_trigger.task = self.task
            self.gpio.trigger = self.gpio_trigger
            self.task.gpio = self.gpio
            self.task.head_fixed = self.head_fixed
            self.gpio.start()
            self.scale_trigger.task = self.task
            self.scale_box.trigger = self.scale_trigger
            self.scale_box.start()
            log.start(task=self.task.name, subject=self.subject.name)
            self.run_task_in_thread()
            return True
        except Exception:
            log.error(
                "Error running task " + self.task.name,
                subject=self.subject.name,
                exception=traceback.format_exc(),
            )
            self.error_in_manual_task = True
            # The task will not run: stop the box video if it was started (a
            # camera that is not recording does nothing here)
            try:
                self.cam_box.stop_recording()
            except Exception:
                pass
            external_camera.stop()
            return False

    def launch_task_calibration(self) -> None:
        """Launches a calibration task in manual mode."""
        self.task.cam_box = self.cam_box
        self.task.custom_areas = self.custom_areas
        self.task.calibrations = self.calibrations
        self.task.settings.maximum_duration = 1000
        self.calibrating = True
        self.weight = np.nan
        self.task.controller_type = self.controller_type
        self.task.functions = self.functions
        self.direct_functions.task = self.task
        self.camera_trigger.task = self.task
        self.touch_trigger.task = self.task
        self.task.gpio = self.gpio
        self.task.head_fixed = self.head_fixed
        # The project's triggers are for its tasks: the GPIO and scale ones are
        # not started in a calibration, and the camera and touch ones are not
        # called (see triggers_active)
        log.start(task=self.task.name, subject="None")
        self.run_task_in_thread()

    def launch_task_auto(self) -> bool:
        """Launches a task in automatic mode based on training protocol.

        Returns:
            bool: True if launched successfully, False otherwise.
        """
        try:
            self.weight = np.nan
            self.training.load_settings_from_jsonstring(self.subject.next_settings)
            task_name = self.training.settings.next_task
            cls = self.tasks.get(task_name)
            if cls is None:
                log.alarm(
                    "Error running task: "
                    + task_name
                    + " not found. Opening door2 and disconnecting RFID reader.",
                    subject=self.subject.name,
                    repeat=True,
                )
                return False
            elif issubclass(cls, TaskBase):
                self.task = cls()
                self.task.subject = self.subject.name
                self.task.settings = self.training.settings
                self.task.training = self.training
                # Fresh clock reference, so the whole session uses the current
                # wall clock
                time_utils.sync()
                self.task.create_paths()
                self.task.cam_box = self.cam_box
                self.task.custom_areas = self.custom_areas
                self.task.cam_box.start_recording(
                    self.task.video_path, self.task.video_data_path
                )
                external_camera.start(self.task.filename, self.subject.name)
                self.task.run_mode = "Auto"
                self.task.calibrations = self.calibrations
                self.task.controller_type = self.controller_type
                self.task.functions = self.functions
                self.direct_functions.task = self.task
                self.camera_trigger.task = self.task
                self.touch_trigger.task = self.task
                self.gpio_trigger.task = self.task
                self.gpio.trigger = self.gpio_trigger
                self.task.gpio = self.gpio
                self.task.head_fixed = self.head_fixed
                self.gpio.start()
                self.scale_trigger.task = self.task
                self.scale_box.trigger = self.scale_trigger
                self.scale_box.start()
                log.start(task=task_name, subject=self.subject.name)
                self.run_task_in_thread()
                return True
            else:
                log.alarm(
                    "Error running task: "
                    + task_name
                    + " is not a subclass of TaskBase."
                    + " Opening door2 and disconnecting RFID reader.",
                    subject=self.subject.name,
                    repeat=True,
                )
                return False
        except Exception:
            log.alarm(
                "Error running task: "
                + task_name
                + " Opening door2 and disconnecting RFID reader.",
                subject=self.subject.name,
                exception=traceback.format_exc(),
                repeat=True,
            )
            external_camera.stop()  # if it was started
            return False

    def run_task_in_thread(self) -> None:
        """Starts the task execution in a separate thread."""
        self.process = Thread(target=self.run_task, daemon=True)
        self.process.start()

    def run_task(self) -> None:
        """Executes the task logic and handles exceptions/errors during execution."""
        try:
            if self.controller_type == ControllerEnum.BPOD:
                self.task.bpod = self.bpod
                self.task.bpod.connect(self.task.execute_function)
                self.task.recorder = self.bpod.recorder
            sound_device.recorder = self.task.recorder
            screen.recorder = self.task.recorder
            self.task.run()
        except Exception:
            if self.state.manual_task_running():
                log.error(
                    "Error running task " + self.task.name,
                    subject=self.subject.name,
                    exception=traceback.format_exc(),
                )
                self.error_in_manual_task = True
                self.state = State.SAVE_MANUAL
            elif self.state.auto_task_running():
                log.alarm(
                    "Error running task "
                    + self.task.name
                    + " Opening door2 and disconnecting RFID reader.",
                    subject=self.subject.name,
                    exception=traceback.format_exc(),
                    repeat=True,
                )
                self.state = State.OPEN_DOOR2_STOP
                log.info("Going to OPEN_DOOR2_STOP State")

    def reset_subject_task_training(self) -> None:
        """Resets the subject, task, and training attributes to default states."""
        self.task = TaskBase()
        self.task.calibrations = self.calibrations
        self.subject = Subject()
        self.training.restore()
        self.max_time_counter = 1
        self.raw_session_reader.reset()
        self.raw_session_df = pd.DataFrame()
        self.calibrating = False
        self.previous_state_wait = True

    def update_raw_session_df(self) -> pd.DataFrame:
        """Updates and returns the raw data of the current session
        (session.csv), read as text.

        Only the lines added since the previous call are read (see CsvTail):
        the table in DATA is refreshed every second and the file grows during
        the whole session.

        Returns:
            pd.DataFrame: The raw data of the session.
        """
        self.raw_session_df = self.raw_session_reader.read()
        return self.raw_session_df

    def get_both_sessions_dfs(self) -> list[pd.DataFrame]:
        """Retrieves both the raw session DataFrame from disk and the current
        in-memory session DataFrame.

        Returns:
            list[pd.DataFrame]: A list containing [raw_session_df, task.session_df].
        """
        raw_df = self.update_raw_session_df()
        return [raw_df, self.task.session_df]

    def disconnect_and_save(self, run_mode: str) -> None:
        """Disconnects devices and saves session data.

        Args:
            run_mode (str): The mode in which the task was run (e.g., "Auto", "Manual").
        """
        self.stop_task_thread()
        screen.load_draw_function(None)
        screen.stop_drawing()
        sound_device.stop()  # cut any sound still playing at session end
        self.gpio.stop()  # stop the GPIO reader thread at session end
        self.scale_box.stop()  # stop the box scale reader thread at session end
        # Stop routing device events into a recorder whose task is ending.
        sound_device.recorder = None
        screen.recorder = None
        self.summary_row = None
        save, duration, trials, water, settings_str = self.task.disconnect_and_save(
            run_mode
        )
        if save != Save.NO:
            self.save_to_sessions_summary(duration, trials, water, settings_str)
            if save == Save.YES:
                try:
                    self.save_to_subjects()
                    log.info("Session and video data saved.", subject=self.subject.name)
                except Exception:
                    log.alarm(
                        "Error updating the training settings for task: "
                        + self.task.name,
                        subject=self.subject.name,
                        exception=traceback.format_exc(),
                    )
            else:
                try:
                    self.save_refractory_to_subjects()
                except Exception:
                    log.alarm(
                        "Error updating the training settings for task: "
                        + self.task.name,
                        subject=self.subject.name,
                        exception=traceback.format_exc(),
                    )

        log.end(task=self.task.name, subject=self.subject.name)
        self.sessions.add_timestamp()
        self.after_session_flag = True

    def stop_task_thread(self) -> None:
        """Stops the task thread and waits for it, so that nothing changes the
        session data while it is being saved.

        should_stop becomes True (stop_requested), so the run loop and the
        task's own waiting loops exit, and the trial running at that moment is
        not saved. With Bpod, the state machine is stopped too: pybpodapi ends
        the thread as soon as it receives the kill. The Bpod connection stays
        open, so that the task's close() can still use it; the task closes it
        after close() (TaskBase.disconnect_and_save).
        """
        self.task.stop_requested = True
        if self.task.controller_type == ControllerEnum.BPOD:
            self.bpod.stop()
        process = getattr(self, "process", None)
        if process is None or process is current_thread():
            return
        process.join(timeout=TASK_STOP_TIMEOUT)
        if process.is_alive():
            log.error(
                "The task did not stop in "
                + str(TASK_STOP_TIMEOUT)
                + " seconds: check that its waiting loops check self.should_stop."
                + " Saving the session anyway.",
                subject=self.subject.name,
            )

    def save_to_subjects(self) -> None:
        """Updates subject data, including next session time and training settings,
        after a successful session."""
        self.training.settings = self.task.settings
        next_settings = self.training.get_jsonstring(exclude=["observations"])
        time_val = time_utils.time_in_future_seconds(
            int(self.training.settings.refractory_period)
        )
        time_str = time_utils.string_from_date(time_val)
        # On the current data, under the lock: the tables can be edited in the
        # GUI while a session is running
        self.subjects.update_where(
            {"name": self.subject.name},
            {"next_settings": next_settings, "next_session_time": time_str},
            self.training,
        )

    def save_refractory_to_subjects(self) -> None:
        """Updates the subject's next session time based on the refractory period
        (without full save)."""
        time_val = time_utils.time_in_future_seconds(
            int(self.training.settings.refractory_period)
        )
        time_str = time_utils.string_from_date(time_val)
        self.subjects.update_where(
            {"name": self.subject.name}, {"next_session_time": time_str}, self.training
        )

    def multi_box_is_on(self) -> bool:
        """Whether the project is used in more than one box (MULTI_BOX_PROJECT)
        and there is a place where the boxes share their data (SYNC_TYPE)."""
        return (
            settings.get("MULTI_BOX_PROJECT") == Active.ON
            and settings.get("SYNC_TYPE") != SyncType.OFF
        )

    def multi_box_pass_is_due(self) -> bool:
        """Whether it is time for a pass when no session has done one: when
        the system starts, and then every MULTI_BOX_PERIOD_S."""
        return (
            self.multi_box_is_on()
            and time.monotonic() - self.multi_box_last_pass >= MULTI_BOX_PERIOD_S
        )

    def sync_other_boxes(self) -> None:
        """Takes from the sync destination the data of the subjects from the
        other boxes of the project (see village/scripts/multi_box_sync.py).

        Only in the SYNC state, before the usual synchronization: no task is
        running and no subject is in the box. If something changed, the usual
        synchronization is done afterwards, so the destination gets it too.
        """
        if not self.multi_box_is_on():
            return
        self.multi_box_last_pass = time.monotonic()
        try:
            port_text = str(settings.get("SERVER_PORT")).strip()
            if settings.get("SYNC_TYPE") == SyncType.SERVER:
                destination = multi_box_sync.Destination(
                    directory=settings.get("SYNC_DIRECTORY"),
                    user=settings.get("SERVER_USER"),
                    host=settings.get("SERVER_HOST"),
                    port=int(port_text) if port_text else None,
                )
            else:
                destination = multi_box_sync.Destination(
                    directory=settings.get("SYNC_DIRECTORY")
                )
            subjects = [
                str(name)
                for name in self.subjects.df["name"].dropna()
                if utils.validate_subject_name(str(name)) is None
            ]

            def update_subject(name: str, values: dict[str, str]) -> None:
                self.subjects.update_where({"name": name}, values, self.training)

            result = multi_box_sync.run_pass(
                destination=destination,
                sessions_directory=settings.get("SESSIONS_DIRECTORY"),
                data_directory=settings.get("DATA_DIRECTORY"),
                project_directory=settings.get("PROJECT_DIRECTORY"),
                system_name=settings.get("SYSTEM_NAME"),
                subjects=subjects,
                own_deleted=self.deleted_sessions.df["filename"].tolist(),
                update_subject=update_subject,
            )
        except Exception:
            log.error(
                "Could not sync the data of the other boxes",
                exception=traceback.format_exc(),
            )
            return
        if result.unreadable:
            log.error(
                "Sync with other boxes: session files that could not be read: "
                + ", ".join(result.unreadable)
            )
        if result.changed:
            log.info(result.text())
            self.after_session_flag = True

    def save_to_sessions_summary(
        self, duration: float, trials: int, water: int, settings_used_str: str
    ) -> None:
        """Saves a summary of the session to the sessions_summary collection.

        Args:
            duration (float): The duration of the session in seconds.
            trials (int): The number of trials completed.
            water (int): The amount of water delivered.
            settings_used_str (str): The settings string used for the session.
        """
        self.sessions_summary.add_entry(
            [
                self.task.date,
                self.subject.name,
                self.subject.tag,
                self.weight,
                self.task.name,
                duration,
                trials,
                water,
                settings_used_str,
            ]
        )
        self.summary_row = {"date": self.task.date, "subject": self.subject.name}

    def save_weight_to_sessions_summary(self) -> None:
        """Saves the weight measured when the subject left the box after its
        session was saved (EXIT_SAVED) in the row of that session.

        The row is found by its date and subject, not as the last row: nothing
        is written if the session was not saved (it would go to the previous
        session, maybe of another subject), and a row added or deleted in the
        meantime from the GUI does not matter.
        """
        if self.summary_row is None:
            return
        self.sessions_summary.update_where(self.summary_row, {"weight": self.weight})

    @property
    def corridor_cycle_is_day(self) -> bool:
        mode = settings.get("CORRIDOR_CYCLE_MODE")
        if mode == CycleDay.DAY:
            return True
        if mode == CycleDay.NIGHT:
            return False
        return self.cycle_change_detector.is_day

    def check_corridor_lights(self) -> None:
        """Sets the corridor lights based on day/night: visible light on and IR
        off during the day, visible light off and IR on at night. Follows the
        same CORRIDOR_CYCLE_MODE override as the camera exposure (via
        corridor_cycle_is_day): DAY/NIGHT force it, AUTO follows the real cycle."""
        if self.corridor_cycle_is_day:
            visible_light_corridor.on()
            ir_light_corridor.off()
        else:
            visible_light_corridor.off()
            ir_light_corridor.on()

    def check_box_lights(self) -> None:
        """Checks the state of the box lights and sets them based
        on the current state."""
        box_in_use = self.state.box_in_use()

        if self.visible_box_cycle == Cycle.ON:
            visible_light_box.on()
        elif self.visible_box_cycle == Cycle.OFF:
            visible_light_box.off()
        elif box_in_use:
            visible_light_box.on()
        else:
            visible_light_box.off()

        if self.ir_box_cycle == Cycle.ON:
            ir_light_box.on()
        elif self.ir_box_cycle == Cycle.OFF:
            ir_light_box.off()
        elif box_in_use:
            ir_light_box.on()
        else:
            ir_light_box.off()

    def turn_off_all_lights(self) -> None:
        """Turns off all corridor and box lights."""
        visible_light_corridor.off()
        ir_light_corridor.off()
        visible_light_box.off()
        ir_light_box.off()

    def cycle_checks(self) -> None:
        """Performs daily cycle checks and logs alarms for missing detections,
        sessions, or syncs."""
        text, non_det_subs, non_ses_subs, low_water_subs, sync = self.create_report(24)
        if self.use_of_corridor:
            self.check_corridor_lights()
            log.alarm(text, report=True)
            if (
                len(non_det_subs) > 0
                and settings.get("NO_DETECTION_SUBJECT_24H") == Active.ON
            ):
                log.alarm(
                    "Subjects not detected in the last 24 hours: "
                    + ", ".join(non_det_subs),
                    repeat=True,
                )
            if (
                len(non_ses_subs) > 0
                and settings.get("NO_SESSION_SUBJECT_24H") == Active.ON
            ):
                log.alarm(
                    "Subjects with no sessions in the last 24 hours: "
                    + ", ".join(non_ses_subs),
                    repeat=True,
                )
            if len(low_water_subs) > 0:
                log.alarm(
                    "Subjects with low water intake in the last 24 hours: "
                    + ", ".join(low_water_subs),
                    repeat=True,
                )
        if not sync and settings.get("SYNC_TYPE") != SyncType.OFF:
            log.alarm("No data sync in the last 24 hours.")
        self.change_cycle_flag = True

    def create_report(
        self, hours: int
    ) -> tuple[str, list[str], list[str], list[str], bool]:
        """Generates a report of system activity and subject status for the
        last N hours.

        Args:
            hours (int): The number of hours to report on.

        Returns:
            tuple: A tuple containing the report text, list of non-detected subjects,
                   non-session subjects, low water subjects, and sync status boolean.
        """
        minimum_water = float(settings.get("MINIMUM_WATER_SUBJECT_24H"))
        events = self.events.df
        subjects = self.subjects.df
        sessions_summary = self.sessions_summary.df

        events["date"] = pd.to_datetime(events["date"], errors="coerce")
        sessions_summary["date"] = pd.to_datetime(
            sessions_summary["date"], errors="coerce"
        )

        time_hours_ago = time_utils.hours_ago(hours)

        detections = events[
            (
                events["description"].str.startswith(
                    ("Subject not", "Detection in", "Large", "Multiple")
                )
                | (events["type"] == "START")
            )
            & (events["date"] >= time_hours_ago)
        ]

        sessions = events[
            (events["type"] == "START") & (events["date"] >= time_hours_ago)
        ]
        syncs = events[
            (events["description"] == "Sync completed successfully")
            & (events["date"] >= time_hours_ago)
        ]
        sync = True
        if len(syncs) == 0 and len(sessions) > 0:
            sync = False

        sessions_summary = sessions_summary[sessions_summary["date"] >= time_hours_ago]

        subject_detections = detections.groupby("subject").size().to_dict()
        subject_sessions = sessions.groupby("subject").size().to_dict()
        subject_water = sessions_summary.groupby("subject")["water"].sum().to_dict()
        subject_weight = sessions_summary.groupby("subject")["weight"].mean().to_dict()

        active_subjects = subjects.loc[
            subjects["active"].apply(utils.is_active), "name"
        ].tolist()
        active_changes = utils.build_active_changes(self.active_history.df)
        active_24h = {
            row["name"]: utils.subject_active_every_hour(
                active_changes.get(row["name"], []), row["active"], 24
            )
            for _, row in subjects.iterrows()
        }

        report_text = "REPORT last " + str(hours) + "h\n\n"
        report_text += "state: " + self.state.name + ", subject: " + self.subject.name
        report_text += "\n\n"
        report_text += "subject, detections, sessions, water, weight\n"

        non_detected_subjects = []
        non_session_subjects = []
        low_water_subjects = []

        for sub in active_subjects:
            try:
                detections_str = str(subject_detections[sub])
            except KeyError:
                detections_str = "0"
                if active_24h.get(sub, False):
                    non_detected_subjects.append(sub)
            try:
                sessions_str = str(subject_sessions[sub])
            except KeyError:
                sessions_str = "0"
                if active_24h.get(sub, False):
                    non_session_subjects.append(sub)
            try:
                water = subject_water[sub]
                water_str = str(int(water))
            except KeyError:
                water = 0
                water_str = "0"
            if active_24h.get(sub, False) and water < minimum_water:
                low_water_subjects.append(sub)
            try:
                weight_str = str(round(subject_weight[sub], 2))
            except KeyError:
                weight_str = "0"
            report_text += (
                sub
                + ", "
                + detections_str
                + ", "
                + sessions_str
                + ", "
                + water_str
                + ", "
                + weight_str
                + "\n"
            )
        return (
            report_text,
            non_detected_subjects,
            non_session_subjects,
            low_water_subjects,
            sync,
        )

    def mice_checked(self, who: str) -> None:
        """Confirms that the mice have been checked, until the reset time.

        Args:
            who (str): Who checked them, shown in the GUI and in the log.
        """
        settings.set("MICE_CHECKED_AT", time_utils.now_string())
        settings.set("MICE_CHECKED_BY", who)
        settings.sync()  # save in case of reboot
        log.info("Mice checked by " + who)

    def mice_check_done(self) -> bool:
        """Whether the mice have been checked since the last reset time.

        Returns:
            bool: True if someone confirmed the check.
        """
        reset = datetime.time(0, 0)
        try:
            checked = time_utils.date_from_string(settings.get("MICE_CHECKED_AT"))
        except (ValueError, TypeError):
            return False
        return checked >= time_utils.previous_init_time(reset)

    def check_mice_deadline(self) -> None:
        """Alarms once a day if nobody has confirmed the check of the mice.

        Called from the manager background checks, it only triggers after
        CHECK_MICE_TIME, and only once for each day.
        """
        reset = datetime.time(0, 0)
        expired = time_utils.previous_init_time(reset)
        sent_for = time_utils.string_from_date(expired)
        if self.mice_alarm_sent_for == sent_for or self.mice_check_done():
            return  # already sent or already done
        deadline = time_utils.time_from_setting_string(settings.get("CHECK_MICE_TIME"))
        if time_utils.previous_init_time(deadline) < expired:
            return  # the deadline not reached yet today
        self.mice_alarm_sent_for = sent_for
        log.alarm("Nobody has checked the mice today", repeat=True)

    def send_heartbeat(self) -> None:
        """Sends a heartbeat signal to the healthcheck URL if configured."""
        if self.healthchecks_url == "":
            return
        try:
            requests.get(self.healthchecks_url, timeout=10)
        except Exception:
            pass

    def _some_subject_active_every_hour(self, hours: int) -> bool:
        """True if, for every one of the last `hours` hours, at least one
        subject's *actual* schedule at that hour had it active

        Used to gate the "No sessions in the last N hours" alarm: if some
        hour in the window had nobody scheduled active at all (everyone
        OFF, or off by schedule -- e.g. a Sunday), the lack of sessions is
        expected, not a problem, so the alarm should stay quiet. Unlike
        "No detections in the last N hours", which intentionally stays
        schedule-blind (a subject not being detected while it should be in
        the corridor is worth flagging regardless).
        """
        active_changes = utils.build_active_changes(self.active_history.df)
        now = time_utils.now()
        for delta in range(hours):
            hour_end = now - datetime.timedelta(hours=delta)
            hour_start = hour_end - datetime.timedelta(hours=1)
            any_active = False
            for _, row in self.subjects.df.iterrows():
                changes = active_changes.get(row["name"], [])
                if utils.is_subject_active_during_hour(
                    changes, hour_start, hour_end, row["active"]
                ):
                    any_active = True
                    break
            if not any_active:
                return False
        return True

    def hourly_checks(self) -> None:
        """Performs hourly system health checks including temperature, disk space,
        and recent activity."""
        if self.use_of_corridor:
            temp, _, temp_string = temp_sensor.get_temperature()
            if temp > float(settings.get("MAXIMUM_TEMPERATURE")):
                log.alarm("High temperature: " + temp_string)
            elif temp < float(settings.get("MINIMUM_TEMPERATURE")):
                log.alarm("Low temperature: " + temp_string)

            if self.detections.trigger_empty():
                value = str(self.detections.hours)
                log.alarm("No detections in the last " + value + " hours", repeat=True)

            if self.sessions.trigger_empty() and self._some_subject_active_every_hour(
                self.sessions.hours
            ):
                value = str(self.sessions.hours)
                log.alarm("No sessions in the last " + value + " hours", repeat=True)

        if utils.has_low_disk_space():
            log.alarm("Low disk space (less than 10GB)")

        self.send_heartbeat()


manager = Manager()
