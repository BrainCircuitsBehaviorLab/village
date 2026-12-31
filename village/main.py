# This file is part of the Training Village repository.
# Copyright (C) 2024-2025 BRAIN CIRCUITS AND BEHAVIOR LAB
#
# This program is licensed under the GNU General Public License v3 (GPLv3).
# See the LICENSE.md file in the root of this repository for full license text.
# For more details, see <http://www.gnu.org/licenses/>.

import os
import sys
from pathlib import Path

# Run from this file's directory so relative paths (notably lgpio's ".lgd-nfy"
# notification file) land in a writable location. Launched from "/" the GPIO
# backend fails to initialize. Must happen before any gpiozero/lgpio import.
os.chdir(Path(__file__).resolve().parent)

os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "0"
os.environ["QT_SCALE_FACTOR"] = "1"

from PyQt5.QtGui import QSurfaceFormat

fmt = QSurfaceFormat()
fmt.setSwapInterval(1)  # VSync ON (try with 0 no VSync)
fmt.setRenderableType(QSurfaceFormat.OpenGLES)
fmt.setVersion(3, 0)  # GLES 3.0

fmt.setDepthBufferSize(0)
fmt.setStencilBufferSize(0)
fmt.setSamples(0)
fmt.setAlphaBufferSize(0)

fmt.setSwapBehavior(QSurfaceFormat.DoubleBuffer)

QSurfaceFormat.setDefaultFormat(fmt)

from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QApplication

q_app = QApplication.instance() or QApplication(sys.argv)
q_app.setFont(QFont("DejaVu Sans Condensed", 9))

import gc
import queue
import threading
import time

from village.classes.enums import Active, State
from village.controllers.bpod_controller import bpod
from village.manager import manager

# Prepare the project on disk and start the log before the devices below are
# imported, so the startup messages they log are recorded too.
manager.start()

# Suppress libcamera C-level stderr during camera import. libcamera writes
# INFO/WARN messages directly to file descriptor 2 from C++ static initializers,
# so os.environ has no effect once the .so is loaded. Redirecting fd 2 to
# /dev/null for the duration of the import is the only reliable way to silence
# them. fd 2 is restored immediately after so normal stderr still works.
_saved_stderr = os.dup(2)
_devnull = os.open(os.devnull, os.O_WRONLY)
os.dup2(_devnull, 2)
os.close(_devnull)
try:
    from village.devices.camera import cam_box, cam_corridor  # noqa: E402, I001
finally:
    # Restored in a finally, not just after the import, so a real exception
    # during the import (e.g. a broken module) still reaches the console
    # instead of vanishing into /dev/null along with libcamera's noise.
    os.dup2(_saved_stderr, 2)
    os.close(_saved_stderr)
from village.devices.chip import (
    chip_box,
    chip_corridor,
    motor_box1,
    motor_box2,
    motor_corridor1,
    motor_corridor2,
)
from village.devices.external_camera import external_camera
from village.devices.head_fixed import head_fixed
from village.devices.rfid import rfid
from village.devices.scale import scale, scale_box
from village.devices.screen import screen
from village.devices.sound_device import sound_device
from village.devices.telegram_bot import telegram_bot
from village.devices.temp_sensor import temp_sensor
from village.devices.touch import touch
from village.gui.gui import Gui
from village.scripts.error_queue import error_queue
from village.scripts.import_all import import_all
from village.scripts.log import log
from village.scripts.time_utils import time_utils
from village.settings import settings

try:
    os.nice(-20)
except PermissionError:
    print("No permission to change nice value.")
    print("Write this in the terminal:")
    print("sudo setcap cap_sys_nice=eip /usr/bin/python3.13")
    print("Change python3.13 to your python version if needed.")

os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "0"
os.environ["QT_SCALE_FACTOR"] = "1"

# to debug segfaults uncomment the following lines
# import faulthandler
# faulthandler.enable()


log.telegram_bot = telegram_bot
log.cam = cam_corridor
import_all(manager)
# manager.custom_areas (BOX area shape overrides) is only known once
# import_all has run, which happens after cam_box/cam_corridor are created
# above — force a refresh so any override takes effect from the first frame.
cam_box.change = True
telegram_bot.register_custom(manager.custom_telegram_commands)
manager.send_heartbeat()
device_errors = [
    ("cam_corridor", cam_corridor),
    ("cam_box", cam_box),
    ("chip_corridor", chip_corridor),
    ("chip_box", chip_box),
    ("motor_corridor1", motor_corridor1),
    ("motor_corridor2", motor_corridor2),
    ("motor_box1", motor_box1),
    ("motor_box2", motor_box2),
    ("scale", scale),
    # error is only set when USE_BOX_BOARD and SCALE_BOX are both ON
    ("scale_box", scale_box),
    ("temp_sensor", temp_sensor),
    ("touch", touch),
    ("sound_device", sound_device),
    ("telegram_bot", telegram_bot),
    ("screen", screen),
    ("bpod", bpod),
    ("head_fixed", head_fixed),
]
# scale and temp_sensor share the same I2C bus/board as chip_corridor: if the
# corridor chip failed to connect, the board itself is likely disconnected, so
# their errors are just noise on top of the same root cause. Only worth
# reporting them on their own if chip_corridor connected fine.
if chip_corridor.error != "":
    device_errors = [
        (name, device)
        for name, device in device_errors
        if name not in ("scale", "temp_sensor")
    ]
# Same for the box scale, which shares the box board with chip_box.
if chip_box.error != "":
    device_errors = [
        (name, device) for name, device in device_errors if name != "scale_box"
    ]
failed_devices = []
for device_name, device in device_errors:
    if device.error != "":
        log.error(device_name + ": " + device.error)
        failed_devices.append(device_name)
if failed_devices:
    manager.errors += "Error connecting to: " + ", ".join(failed_devices)
manager.touch = touch
manager.head_fixed = head_fixed


# create a secondary thread
def system_run() -> None:
    """Runs the main system control loop in a secondary thread."""
    tag_id = ""
    multiple = False
    checking_subject_requirements = True
    trial = 0
    detection_timer = time_utils.Timer(settings.get("DETECTION_DURATION"))
    # door2 closes once areas 2, 3 and 4 stay empty for DETECTION_DURATION,
    # as door1 does: door2_empty is True while door2_timer is counting
    door2_timer = time_utils.Timer(settings.get("DETECTION_DURATION"))
    door2_empty = False
    tare_timer = time_utils.Timer(settings.get("REPEAT_TARE_TIME"))
    # door2 was opened without taring the corridor scale (OPEN_DOOR2_STOP):
    # tare it as soon as the corridor is empty
    tare_needed = False
    # monotonic time when the task ended with the subject still inside
    # (SAVE_INSIDE), to alarm if it stays too long in WAIT_SUBJECT_EXIT
    task_end_time = time.monotonic()
    plot_timer = time_utils.Timer(settings.get("UPDATE_TIME_TABLE"))
    sound_alarm_timer = time_utils.Timer(3600)
    video_alarm_timer = time_utils.Timer(3600)
    cam_alarm_timer = time_utils.Timer(3600)
    touchscreen_alarm_timer = time_utils.Timer(3600)
    gpio_alarm_timer = time_utils.Timer(3600)
    manager.check_corridor_lights()
    manager.check_box_lights()

    cam_corridor.start_recording()
    external_camera.configure()  # EXTERNAL_CAMERA: for its web view

    corridor_video_duration = float(settings.get("CORRIDOR_VIDEO_DURATION"))

    def background_checks() -> None:
        """Performs periodic background checks for errors, storage,
        and schedule changes."""
        while True:
            time.sleep(1)

            try:
                alarm_timers = {
                    "sound": sound_alarm_timer,
                    "video": video_alarm_timer,
                    "cam": cam_alarm_timer,
                    "touchscreen": touchscreen_alarm_timer,
                    "gpio": gpio_alarm_timer,
                }
                while True:
                    # Producers put a human-readable summary in `description`
                    # (goes to Telegram + events) and the Python traceback, if
                    # any, in `tb` (events only -- kept out of the notification
                    # so a long traceback never floods Telegram).
                    device, description, tb = error_queue.get_nowait()
                    timer = alarm_timers.get(device)
                    if timer is not None and timer.has_elapsed():
                        log.alarm(
                            description,
                            exception=(tb or None),
                            subject=manager.subject.name,
                        )
            except queue.Empty:
                pass

            # corridor exposure control: its log messages and learned values
            cam_corridor.exposure_housekeeping()

            if (
                cam_corridor.timing // 1000 > corridor_video_duration
                and manager.state.can_restart_corridor_video()
            ):
                cam_corridor.stop_recording()
                cam_corridor.start_recording()

            if manager.use_of_corridor:
                manager.check_mice_deadline()

            if manager.hour_change_detector.has_hour_changed():
                cam_corridor.check_hourly_occupation()
                cam_corridor.check_area_extra_occupation()
                manager.hourly_checks()

            if manager.cycle_change_detector.has_cycle_changed():
                # The lights first, then the camera, so the corridor exposure
                # control starts the new period under its lights (the 24 h
                # report of cycle_checks, which also sets them, can take a
                # while)
                if manager.use_of_corridor:
                    manager.check_corridor_lights()
                cam_corridor.change = True
                manager.cycle_checks()

    background_thread = threading.Thread(target=background_checks, daemon=True)
    background_thread.start()

    while True:
        time.sleep(0.1)

        if manager.online_plot.active:
            # With refresh_period, the plot window redraws it itself instead
            if (
                not getattr(manager.online_plot, "refresh_period", None)
                and manager.task.current_trial > trial
                and plot_timer.has_elapsed()
            ):
                trial = manager.task.current_trial
                try:
                    manager.online_plot.update_canvas(manager.task.session_df.copy())
                except Exception:
                    pass
        else:
            trial = 0

        if manager.taring_scale:
            scale.tare()
            manager.taring_scale = False
        elif manager.getting_weights:
            weight = scale.get_weight()
            if manager.log_weight:
                weight_str = f"weight: {weight:.2f} g"
                log.info(weight_str)
                manager.log_weight = False
        else:
            weight = 0.0

        if manager.taring_scale_box:
            scale_box.tare()
            manager.taring_scale_box = False

        if manager.state != State.DETECTION:
            tag_id, multiple = rfid.get_id()

        match manager.state:
            case State.WAIT:
                # All subjects are at home, waiting for RFID detection
                if not manager.previous_state_wait:
                    gc.enable()  # we will disable garbage collection in some states
                    tag_id, multiple = rfid.get_id()
                    manager.reset_subject_task_training()

                if manager.change_cycle_flag or manager.multi_box_pass_is_due():
                    log.info("Going to SYNC State")
                    manager.previous_state_wait = False
                    manager.state = State.SYNC
                    continue

                if tag_id != "":
                    log.info("Tag detected: " + tag_id)
                    manager.detection_change = True
                    checking_subject_requirements = True
                    manager.state = State.DETECTION
            case State.DETECTION:
                # Gathering subject data, checking requirements to enter
                manager.previous_state_wait = False
                if not cam_corridor.has_image():
                    # Without image (only black frames: the camera is failing)
                    # the corridor areas cannot be trusted. With white mice they
                    # would all look empty and let a second animal in, so no
                    # entries until the image is back. No alarm here: the
                    # camera watchdog already reports it ("no frames in 10s").
                    manager.state = State.WAIT
                elif checking_subject_requirements:
                    manager.detections.add_timestamp()
                    if (
                        manager.get_subject_from_tag(tag_id)
                        and manager.subject.create_from_subject_series(tag_id)
                        and manager.subject.minimum_time_ok()
                        and cam_corridor.areas_corridor_ok()
                        and not manager.multiple_detections(multiple)
                    ):
                        checking_subject_requirements = False
                        detection_timer.reset()
                    else:
                        manager.state = State.WAIT
                else:
                    if detection_timer.has_elapsed():
                        manager.state = State.ACCESS
                    else:
                        if not cam_corridor.areas_corridor_ok():
                            manager.state = State.WAIT

            case State.ACCESS:
                # Closing door1, opening door2
                gc.disable()
                # The box is still empty (door2 has not opened yet): tare its
                # scale now, before the doors move
                scale_box.tare()
                motor_corridor1.close()
                motor_corridor2.open()
                manager.state = State.LAUNCH_AUTO

            case State.LAUNCH_AUTO:
                # Automatically launching the task
                manager.check_box_lights()
                manager.cam_box = cam_box
                if manager.launch_task_auto():
                    manager.detection_change = True
                    door2_empty = False
                    manager.state = State.RUN_INITIAL
                    log.info("Going to RUN_INITIAL State")
                else:
                    manager.state = State.OPEN_DOOR2_STOP
                    log.info("Going to OPEN_DOOR2_STOP State")

            case State.RUN_INITIAL:
                # Task running, waiting for the corridor to become empty"
                if tag_id != manager.subject.tag and tag_id != "":
                    name = manager.subjects.get_last_entry_name(
                        column="tag", value=tag_id
                    )
                    if name:
                        log.alarm(
                            "Wrong RFID detection. Subject: "
                            + name
                            + " Detected while main subject: "
                            + manager.subject.name
                            + " is in the box."
                            + " Opening door2 and disconnecting RFID reader.",
                            subject=manager.subject.name,
                            repeat=True,
                        )
                        manager.state = State.OPEN_DOOR2_STOP
                        log.info("Going to OPEN_DOOR2_STOP State")
                elif (
                    manager.task.chrono.get_seconds()
                    > manager.task.settings.maximum_duration
                ):
                    log.alarm(
                        "Maximum time reached and areas 2, 3 or 4 were never empty."
                        + " Opening door2 and disconnecting RFID reader.",
                        subject=manager.subject.name,
                        repeat=True,
                    )
                    manager.state = State.OPEN_DOOR2_STOP
                    log.info("Going to OPEN_DOOR2_STOP State")
                elif manager.task.force_stop:
                    # door2 is still open: save now, as RUN_OPEN does, instead of
                    # closing door2 and opening it again
                    manager.task.force_stop = False
                    log.info(
                        "Condition to stop the task met, stopping the task.",
                        subject=manager.subject.name,
                    )
                    tare_needed = True  # not tared since the subject came in
                    manager.state = State.SAVE_INSIDE
                elif (
                    cam_corridor.has_image()  # never close door2 blind
                    and cam_corridor.area_2_empty()
                    and cam_corridor.area_3_empty()
                    and cam_corridor.area_4_empty()
                    and manager.task.chrono.get_seconds() > 1
                ):
                    if not door2_empty:
                        door2_empty = True
                        door2_timer.reset()
                    elif door2_timer.has_elapsed():
                        manager.state = State.CLOSE_DOOR2
                else:
                    door2_empty = False  # something seen again: start over

            case State.CLOSE_DOOR2:
                # Closing door2
                motor_corridor2.close()
                log.info("Going to RUN_CLOSED State")
                manager.state = State.RUN_CLOSED

            case State.RUN_CLOSED:
                # Task running, the subject cannot leave yet
                if tag_id != manager.subject.tag and tag_id != "":
                    name = manager.subjects.get_last_entry_name(
                        column="tag", value=tag_id
                    )
                    if name:
                        log.alarm(
                            "Wrong RFID detection. Subject: "
                            + name
                            + " Detected while main subject: "
                            + manager.subject.name
                            + " is in the box."
                            + " Opening door2 and disconnecting RFID reader.",
                            subject=manager.subject.name,
                            repeat=True,
                        )
                        manager.state = State.OPEN_DOOR2_STOP
                        log.info("Going to OPEN_DOOR2_STOP State")
                elif (
                    tag_id == manager.subject.tag
                    and tag_id != ""
                    and not manager.old_version_rfid
                ):
                    log.alarm(
                        "Wrong RFID detection: "
                        + " The main subject was detected in the corridor when it"
                        + " should have been inside the box."
                        + " Opening door2 and disconnecting RFID reader.",
                        subject=manager.subject.name,
                        repeat=True,
                    )
                    manager.state = State.OPEN_DOOR2_STOP
                    log.info("Going to OPEN_DOOR2_STOP State")
                elif manager.task.force_stop:
                    # The task asked to stop before minimum_duration: open door2
                    # now; RUN_OPEN sees force_stop and saves the session
                    manager.state = State.OPEN_DOOR2
                elif (
                    manager.task.chrono.get_seconds()
                    >= manager.task.settings.minimum_duration
                ):
                    log.info(
                        "Minimum time reached, subject can leave.",
                        subject=manager.subject.name,
                    )
                    manager.state = State.OPEN_DOOR2

            case State.OPEN_DOOR2:
                # Opening door2
                scale.tare()
                tare_timer.reset()
                tare_needed = False
                motor_corridor2.open()
                manager.state = State.RUN_OPEN
                log.info("Going to RUN_OPEN State")

            case State.RUN_OPEN:
                # task running, the subject can leave
                manager.getting_weights = True
                if (
                    cam_corridor.has_image()  # never tare with a possible animal
                    and cam_corridor.area_2_empty()
                    and cam_corridor.area_3_empty()
                    and tare_timer.has_elapsed()
                ):
                    scale.tare()

                if tag_id != manager.subject.tag and tag_id != "":
                    name = manager.subjects.get_last_entry_name(
                        column="tag", value=tag_id
                    )
                    if name:
                        log.alarm(
                            "Wrong RFID detection. Subject: "
                            + name
                            + " Detected while main subject: "
                            + manager.subject.name
                            + " is in the box."
                            + " Opening door2 and disconnecting RFID reader.",
                            subject=manager.subject.name,
                            repeat=True,
                        )
                        manager.state = State.OPEN_DOOR2_STOP
                        log.info("Going to OPEN_DOOR2_STOP State")
                elif (
                    manager.task.chrono.get_seconds()
                    >= manager.task.settings.maximum_duration
                ):
                    log.info(
                        "Maximum time reached, stopping the task.",
                        subject=manager.subject.name,
                    )
                    manager.state = State.SAVE_INSIDE
                elif manager.task.force_stop:
                    manager.task.force_stop = False
                    log.info(
                        "Condition to stop the task met, stopping the task.",
                        subject=manager.subject.name,
                    )
                    manager.state = State.SAVE_INSIDE
                else:
                    if (
                        cam_corridor.has_image()
                        and not cam_corridor.area_2_empty()
                        and cam_corridor.area_3_empty()
                        and cam_corridor.area_4_empty()
                    ):
                        ok, weight_value = scale.real_weight_inference()
                        if ok:
                            manager.weight = weight_value
                            manager.getting_weights = False
                            manager.state = State.EXIT_UNSAVED
                            log.info(
                                "Subject back home: " + str(manager.weight) + " g",
                                subject=manager.subject.name,
                            )

            case State.EXIT_UNSAVED:
                # Closing door2, opening door1; data still not saved
                manager.check_box_lights()
                motor_corridor2.close()
                motor_corridor1.open()
                manager.state = State.SAVE_OUTSIDE

            case State.SAVE_OUTSIDE:
                # Stopping the task, saving the data; the subject is already outside
                manager.disconnect_and_save("Auto")
                manager.detection_change = True
                manager.state = State.SYNC
                log.info("Going to SYNC State")

            case State.SAVE_INSIDE:
                # Stopping the task, saving the data; the subject is still inside
                manager.disconnect_and_save("Auto")
                manager.detection_change = True
                task_end_time = time.monotonic()
                manager.state = State.WAIT_SUBJECT_EXIT
                log.info("Going to WAIT_SUBJECT_EXIT State")

            case State.WAIT_SUBJECT_EXIT:
                # Task finished, waiting for the subject to leave
                manager.getting_weights = True
                if (
                    cam_corridor.has_image()  # never tare with a possible animal
                    and cam_corridor.area_2_empty()
                    and cam_corridor.area_3_empty()
                    and (tare_needed or tare_timer.has_elapsed())
                ):
                    scale.tare()
                    tare_timer.reset()
                    tare_needed = False

                if time.monotonic() - task_end_time > manager.max_time_counter * 3600:
                    # one alarm per hour since the task ended (SAVE_INSIDE),
                    # whatever ended it: maximum_duration, force_stop, STOP...
                    text = (
                        "The subject has been in the box for too long. "
                        + str(int(manager.task.chrono.get_seconds()))
                        + " seconds since the task started, "
                    )
                    if manager.max_time_counter == 1:
                        text += "1 hour since the task ended."
                    else:
                        text += (
                            str(manager.max_time_counter)
                            + " hours since the task ended."
                        )
                    log.alarm(text, subject=manager.subject.name)
                    manager.max_time_counter += 1

                else:
                    if (
                        cam_corridor.has_image()
                        and not cam_corridor.area_2_empty()
                        and cam_corridor.area_3_empty()
                        and cam_corridor.area_4_empty()
                    ):
                        ok, weight_value = scale.real_weight_inference()
                        if ok:
                            manager.weight = weight_value
                            manager.getting_weights = False
                            manager.state = State.EXIT_SAVED
                            log.info(
                                "Subject back home: " + str(manager.weight) + " g",
                                subject=manager.subject.name,
                            )

            case State.EXIT_SAVED:
                # Closing door2, opening door1 (data already saved)
                manager.check_box_lights()
                log.info("The subject has returned home.", subject=manager.subject.name)
                motor_corridor2.close()
                motor_corridor1.open()
                manager.save_weight_to_sessions_summary()
                manager.state = State.SYNC
                log.info("Going to SYNC State")

            case State.OPEN_DOOR2_STOP:
                # Opening door2, disconnecting RFID. Not tared here: after an
                # error there may be an animal in the corridor, so it is tared
                # in WAIT_SUBJECT_EXIT once the corridor is empty
                tare_needed = True
                motor_corridor2.open()
                manager.rfid_reader = Active.OFF
                manager.rfid_changed = True
                manager.state = State.SAVE_INSIDE

            case State.MANUAL_MODE:
                # Settings are being changed or task is being manually prepared
                gc.disable()
                manager.previous_state_wait = False

            case State.LAUNCH_MANUAL:
                # Manually launching the task
                manager.check_box_lights()
                manager.cam_box = cam_box
                if manager.launch_task_manual():
                    manager.detection_change = True
                    manager.state = State.RUN_MANUAL
                    log.info("Going to RUN_MANUAL State")
                else:
                    manager.detection_change = True
                    manager.state = State.WAIT
                    manager.check_box_lights()  # launch failed: lights off again
                    log.info("Going to WAIT State")

            case State.RUN_MANUAL:
                # Task running manually
                if manager.task.should_stop:
                    manager.state = State.SAVE_MANUAL

            case State.SAVE_MANUAL:
                # Stopping the task, saving the data; the task was manually stopped
                manager.check_box_lights()
                manager.disconnect_and_save("Manual")
                manager.detection_change = True
                if manager.calibrating:
                    manager.calibrating = False
                    manager.state = State.WAIT
                    log.info("Going to WAIT State")
                else:
                    manager.state = State.SYNC
                    log.info("Going to SYNC State")

            case State.QUIT_APP:
                # Confirming whether to quit the app
                manager.previous_state_wait = False

            case State.SYNC:
                # Synchronizing data or doing user-defined tasks
                gc.enable()
                # Collect now, inside SYNC, the garbage piled up while gc was
                # disabled during the session, instead of whenever Python
                # decides later (which could stall the cameras outside SYNC).
                gc.collect()
                time_utils.sync()
                # MULTI_BOX_PROJECT: after each session, and every hour (see
                # WAIT); before the usual sync, which then uploads its changes
                if manager.after_session_flag or manager.multi_box_pass_is_due():
                    manager.sync_other_boxes()
                if manager.after_session_flag:
                    manager.after_session_flag = False
                    # EXTERNAL_CAMERA: its files, so the sync uploads them too
                    external_camera.take_videos()
                    manager.after_session.run()
                if manager.change_cycle_flag:
                    manager.change_cycle_flag = False
                    manager.change_cycle.run()
                manager.state = State.WAIT
                log.info("Going to WAIT State")


def main() -> None:
    """Main entry point for the application.

    Initializes the GUI, starts the system control thread, and triggers
    the application execution loop.
    """
    # create the GUI that will run in the main thread
    gui = Gui()

    # start the secondary thread (control of the system)
    system_state = threading.Thread(target=system_run, daemon=True)
    system_state.start()

    # start the GUI
    gui.q_app.exec()


if __name__ == "__main__":
    main()
