## Alarm System Overview

### Interrogate the system
You can use various commands to retrieve information from, or act on, the system. Simply type these commands in a private telegram chat with the bot (only you will receive the response) or in the group channel where the bot is present (all participants will see the response).
All commands start with the `/` symbol:

- `/help`: Lists every available command, including any custom ones added for your project.
- `/report <hours>`: Provides a summary of the operant box activity for the last specified hours (e.g. `/report 48`; 24 hours by default).
- `/cam`: Sends a picture from both cameras.
- `/plot`: Shows a plot of corridor entrances and attempts.
- `/mice_checked`: Confirms that the mice have been checked today — the same effect as clicking `CHECK MICE` in the GUI toolbar.
- `/restart_anydesk`: Restarts the AnyDesk service if a remote connection through it stops working.
- `/restart_vnc`: Restarts the Raspberry Pi's built-in VNC server if a remote connection through it stops working.

---


### Hourly Diagnostics

Every hour, the system runs an automated background diagnostic.

*   **Temperature Monitoring:** The system checks the current room temperature against safety thresholds (19 to 27 °C by default).
*   **Activity Detection:** The system flags if no animal has been detected by the RFID readers or if no behavioral sessions have been initiated for a specified number of consecutive hours (6 hours by default).
*   **Corridor Occupation:** The system checks whether any corridor area has been occupied for more than 90% of the last hour, which may indicate an animal sleeping in that area, debris in the corridor, or a false detection (for example a dark stain or shadow in an area). Whatever the cause, an area that is always occupied stops the animals from entering and leaving the operant box normally.

```{admonition} Troubleshooting Context
:class: note
If your project hosts a large cohort of animals, it is highly unusual to have zero RFID detections or sessions for more than 6 consecutive hours. A silent system often points to an accidental physical barrier (e.g., a door stuck closed) or an RFID reader malfunction. If you are working with a small cohort, you may want to increase this window to prevent false alarms.
```

You can customize these hourly thresholds in **`SETTINGS` → `TELEGRAM SETTINGS`** using the following variables (default values in brackets):
*   `MINIMUM_TEMPERATURE` (19 °C)
*   `MAXIMUM_TEMPERATURE` (27 °C)
*   `NO_DETECTION_HOURS` (6)
*   `NO_SESSION_HOURS` (6)
*   `CORRIDOR_OCCUPATION_ALARM` (ON)

---

### Subject Health Checks (Twice Daily)

Twice a day, exactly during the programmed day-to-night and night-to-day transitions, the system evaluates individual animal metrics to generate a comprehensive cohort report. This automated message summarizes the **number of detections, number of sessions, water intake, and average weight** for every subject.

Alongside the report, the system runs a health-screening algorithm exclusively for **active subjects** and broadcasts targeted warnings if an animal drops below safe behavioral baselines.

You can toggle these specific alarms on/off or adjust the minimum hydration baselines in **`SETTINGS` → `TELEGRAM SETTINGS`** using the variables: `NO_DETECTION_SUBJECT_24H`, `NO_SESSION_SUBJECT_24H`, and `MINIMUM_WATER_SUBJECT_24H` (400 µl by default).

#### Triggered Warnings (Ordered from Least to Most Critical):
1.  **`Subjects with low water intake in the last 24 hours`** → The subject's totalized water consumption has dropped below your minimum threshold.
2.  **`Subjects with no sessions in the last 24 hours`** → The subject has not voluntarily entered the operant box to perform a task for an entire day.
3.  **`Subjects not detected in the last 24 hours`** → Critical warning. The subject has not passed by any RFID antenna in 24 hours, suggesting a health issue or an escape.

---

### Post-Session Checks

Immediately following the conclusion of any individual behavioral session, the system assesses the animal's engagement data before it returns to the home cage.

It validates that **at least one trial was performed** and that **some amount of water was consumed** during the session. If your experimental paradigm utilizes tasks that do not involve traditional trials or do not offer water rewards, you can easily disable these immediate notifications in your settings using the variables:
*   `NO_TRIALS_PERFORMED`
*   `NO_WATER_DRUNK`


---

### Alarms
The system is designed to cover all potential scenarios, resulting in an extensive list of alarms. While many may never appear, some occur rarely but are critical.

Some of the most important alarms keep repeating in Telegram, at the frequency set in `TELEGRAM_REPEAT_MINUTES` (`SETTINGS` → `TELEGRAM SETTINGS`, 60 minutes by default), until they are acknowledged — either with the "✅ Acknowledge" button on the Telegram message or with the `ALARM` button in the GUI toolbar.

Tasks can send their own alarms too, see [Sending an alarm](task-alarm).

When an alarm is received, it is important to always check the events log to determine which error occurred. If the error originates from the code, inspect the traceback to understand what happened.
When it is not clear what sequence of events produced the alarm, review the video recordings to identify the root cause (e.g., lighting, dirt, hardware issues).

To view the details of an error (including the traceback when available):
1. Open the `DATA` screen → `EVENTS`.
2. Double-click the alarm row.

To view a corridor video:
1. Open the `DATA` screen → `EVENTS`.
2. Select the alarm row.
3. Click `VIDEO` to watch the footage.

To view a session video:
1. Open the `DATA` screen → `SESSIONS_SUMMARY`.
2. Select the session row.
3. Click `VIDEO` to watch the footage.

```{warning}
Some critical alarms disable the RFID reader and halt new entries to protect other subjects.

The system waits for the current subject to exit and be weighed, then closes Door 2 and opens Door 1.

You must connect remotely, verify all animals are in the home cage, resolve the issue, and reactivate the RFID reader.
```

#### Table of Alarms

The first column shows how each alarm begins in Telegram and in the events log, so that
it can be searched for; "…" marks the variable part (a subject, a task, a value).
The alarms of the cameras, the sound, the video and the touchscreen are limited to one
per hour for each of these devices, so that a repeating problem does not flood
Telegram: only the first one of each hour is sent and written in the events log, and
the others are discarded. So a camera alarm may hide another camera problem that
happened in the same hour.

```{list-table}
:widths: 20 37 37
:header-rows: 1

* - **Alarm**
  - **Description**
  - **Solution**

* - Heartbeat Not Received
  - The remote server did not receive the latest heartbeat signal.
  - Check whether the system is accessible remotely. If you can connect and the Python process is frozen, try stopping it and launching it again (restart the OS if necessary). You may also find that the system is reachable but the code is not running, indicating that the Raspberry Pi has rebooted due to a power interruption. If you cannot connect remotely, there is no way to determine whether the system is functioning normally and only the internet connection is down, or whether the system is actually frozen or powered off. In this case, a physical inspection is required to ensure animal safety, as an animal may be trapped inside the operant box without access to food or water.


* - Wrong RFID detection…
  - This alarm has two possible causes: (1) a different subject was detected in the corridor while the main subject was performing the task, or (2) the correct subject was detected in the corridor even though door 2 was already closed and the subject should not be there. After this error occurs, the system disables the RFID reader to prevent additional animals from entering.
  - Review the previous videos to determine the cause (e.g., door malfunction, lighting issues, a false camera detection).

* - Maximum time reached and areas 2, 3 or 4 were never empty.
  - After a subject enters the operant box, door 2 should close once areas 2, 3 and 4 of the corridor stay empty for `DETECTION_DURATION` (0.5 s by default). If the maximum task duration is reached and these areas were never cleared, the alarm is triggered. After this error occurs, the system disables the RFID reader to prevent additional animals from entering.
  - Check lighting and remove any dirt or objects in the corridor.
  Check whether there was also a corridor camera alarm. Verify whether the animal fell asleep in the corridor or hesitated to enter the operant box. Review previous videos to check for door malfunction or issues with pixel detection.

* - Error running task…
  - A task execution error occurred, likely caused by an exception in the task code.
  - Inspect the event logs to obtain the full traceback and identify the line of code that triggered the error. After this error occurs, the system disables the RFID reader to prevent additional animals from entering.

* - Error saving the task: …
  - The task data could not be saved.
  - Check the events log to inspect the traceback and identify the cause of the error.

* - Error closing the task: …
  - The `close` method of the task raised an error at the end of the session. The session is saved anyway.
  - Check the events log to inspect the traceback and fix the `close` method of the task (e.g. a serial port or a file that was not open).

* - Error updating the training settings for task: …
  - The training settings could not be updated, so the subject will keep its previous configuration.
  - Check the events log to inspect the traceback. The code that updates the training settings is delicate and may fail if the format of the CSV has changed unexpectedly (e.g., a column that is now a string instead of an integer). After modifying this part of the code, you can test it from the TASKS tab.

* - Detection in area4 when it should be empty: …
  - When the operant box is empty and a subject is detected by the RFID reader, pixels are also detected in Area 4, which should be empty.
  - Check corridor illumination and remove any dirt or objects that may cause false detection. If an animal is actually present in Area 4 when it should not be, review the previous videos to determine the cause (e.g., door malfunction, lighting issues, a false camera detection).

* - 2 subjects in box. Area: …
  - The pixel count suggests that more than one animal has entered the operant box.
  - Connect remotely to verify whether this is a true event or a false alarm. If two animals are indeed inside the box, carefully open and close door 2 and door 1 to allow them to exit safely. Stop the task (this will automatically disable the RFID reader), and once everything is back to normal, ensure that door 2 is closed and door 1 is open, then reactivate the RFID reader. If this was a false alarm, check illumination, cleanliness, and the contrast of the empty areas to prevent future false detections.

* - 1 subject in prohibited area. Area: …
  - Pixels are detected in a region where no animal should be present.
  - Connect remotely to confirm whether the detection is real or a false alarm. If the alarm was false, inspect illumination, cleanliness, and the contrast of the empty areas to reduce the likelihood of recurring false positives.

* - Invalid data in subjects.csv
  - An error occurred while reading subjects.csv. The file may contain malformed rows, inconsistent numbers of columns, or unintended spaces or line breaks.
  - Verify that the CSV structure is correct: all rows must contain the same number of columns, without stray spaces, tabs, or newline characters. Fix or recreate the file if needed.

* - Scale not responding, please check the connection.
  - The scale does not answer over I2C (after 3 attempts), so it is not receiving valid readings from the load cell. Sent at most once per hour.
  - Inspect the scale wiring and connectors, ensuring all cables are firmly attached. Verify that the external 5V power supply is reaching the board.

* - No detections in the last … hours
  - No animal has been detected by the RFID system during the last X hours (X set by `NO_DETECTION_HOURS`).
  - Ensure that animals have unobstructed access to the corridor (no blockage, door 1 open). Check RFID cabling and confirm that the external 5V power supply is reaching the board.

* - No sessions in the last … hours
  - No session has been performed within the last X hours (X set by `NO_SESSION_HOURS`).
  - Verify corridor access and correct RFID operation. Ensure the cameras are not falsely detecting pixels when the corridor is empty (check illumination and the contrast of each area).

* - Low disk space (less than 10GB)
  - The disk is nearly full. This 10GB threshold is not configurable.
  - Videos are kept on the Raspberry Pi’s SD card for X days (set by `DAYS_OF_VIDEO_STORAGE`) and are automatically deleted only after proper synchronization with an external server or drive. Review rsync_logs and data_removal_logs to confirm that files are being synchronized and deleted correctly. If necessary, reduce `DAYS_OF_VIDEO_STORAGE`.

* - Sound device error
  - An error occurred while playing a sound.
  - Check the events log to see the traceback and identify the exact cause of the error.

* - A sound was lost
  - A sound took much longer than its duration to play, as if the sound card had stopped: the system cut it to recover the card. That sound did not play completely.
  - If it happens often, check the connection of the sound card (Audio HAT) and the `SOUND_DEVICE` setting.

* - play() called before any load()
  - The task (or a direct function) asked to play a sound before any sound was loaded, so nothing was played.
  - Load the sound with `sound_device.load` before playing it (see [Sound](../devices/sound.md)).

* - Sound device: …
  - The sound card could not be prepared to play. (If the card in `SOUND_DEVICE` is not found or does not accept the `SAMPLERATE`, there is no alarm: it is shown when the Training Village starts, in the `Error connecting to: sound_device` warning.)
  - Check `SOUND_DEVICE` and `SAMPLERATE` (`SETTINGS` → `SOUND SETTINGS`) and the connection of the sound card, and restart the Training Village.

* - Error in video worker
  - An error occurred while attempting to display video or visual stimuli.
  - Check the events log to inspect the traceback and determine the source of the problem.

* - Touchscreen disconnected, trying to reconnect
  - The touchscreen stopped answering, usually because its USB was disconnected. The system keeps looking for it and opens it again as soon as it is back ("Touchscreen reconnected" in the events log).
  - Check the touchscreen's USB connection and, if it does not come back, the `TOUCHSCREEN_DEVICE` setting.

* - Error in the touch trigger
  - The `trigger` method of the touch trigger of the project raised an error. That touch is skipped, and the touchscreen keeps being read.
  - Check the events log to inspect the traceback and fix the touch trigger (see [Screen & Touchscreen](../devices/screen.md#reacting-to-touches)).

* - Error in the camera trigger, camera …
  - The `trigger` method of the camera trigger of the project raised an error. The frame is still processed and recorded. It is called on every frame, so it usually fails again and again; this alarm shares its one-per-hour limit with the other camera alarms.
  - Check the events log to inspect the traceback and fix the camera trigger (see [Camera](../devices/camera.md#reacting-to-the-animals-position)).

* - Error in the camera draw, camera …
  - The `draw` method of the camera draw of the project raised an error. The frame is still recorded, without the drawing. Like the camera trigger, it shares its one-per-hour limit with the other camera alarms.
  - Check the events log to inspect the traceback and fix the camera draw (see [Camera](../devices/camera.md#custom-camera-drawing)).

* - Error in the GPIO trigger
  - The `trigger_on` or `trigger_off` method of the GPIO trigger of the project raised an error. The input pin keeps being watched. Sent at most once per hour.
  - Check the events log to inspect the traceback and fix the GPIO trigger (see [GPIO](../devices/gpio.md#reacting-to-the-input-pin)).

* - The session file is very large…
  - The session CSV contains more than 100,000 rows, typically caused by an abnormally high-frequency sensor event.
  - Inspect photogates, check for cable noise, and verify that no hardware component is malfunctioning.

* - Subjects not detected in the last 24 hours: …
  - The subject has not been detected by the RFID system for the last 24 hours. This check can be turned `ON`/`OFF` with `NO_DETECTION_SUBJECT_24H`.
  - Check corridor access, door 1 status, and the correct functioning and power supply of the RFID system.

* - The subject has been in the box for too long.
  - More than one hour has passed since the task ended, and the animal remains inside the operant box.
  - Verify via video that the animal is still inside—often it is simply asleep. Confirm that both the scale and door servos are functioning correctly; if they fail, the subject may be unable to exit the box.

* - Camera …: no frames in 10s. Restarting. / Camera …: ffmpeg died. Restarting.
  - The camera (`BOX` or `CORRIDOR`) is restarted automatically because it did not deliver frames for 10 seconds (a failing camera usually delivers completely black frames, which count as no frames), or because its recording process (ffmpeg) died. This usually indicates an intermittent connection or insufficient signal quality along the camera cable. It can also be a box left completely dark: see the box lights in [Monitor & Hardware Setup](../system_operation/corridor.md). A lack of frames while the data is being saved or synced after a session is expected and is ignored. If the restart does not bring the image back, the next one waits longer (20 s, 40 s... up to 15 min). During a session, the box video continues in a new file, which is joined to the first one when the session ends.
  - Check the camera ribbon cable and its connectors on both ends. Ensure that the cable is not bent, damaged, or excessively long, as long cables can occasionally cause frame dropouts. If it is the box camera, check that the box is not completely dark.

* - Camera BOX: still failing after 3 restarts…
  - The box camera failed again after being restarted 3 times in the same session. It is not restarted again until the next session, so the rest of this session has no video.
  - As for the previous alarm. Check the camera before the next session.

* - Camera …: start_encoder failed, recording off.
  - The camera could not start recording: the session has no video.
  - Check the events log to inspect the traceback, the free space of the microSD card, and the camera cable.

* - Camera BOX: failed to merge video segments after restart. / Camera BOX: failed to rename video segment after restart.
  - After a restart of the box camera during a session, its video is in several files, which could not be joined into one (or the only one could not be renamed) when the session ended. No video is deleted: the files keep the names `<session>.mp4`, `<session>_2.mp4`...
  - Check the events log to inspect the traceback. The pieces can be joined by hand with `ffmpeg -f concat`.

* - … occupied more than 90% of the last hour
  - One or more corridor areas were continuously occupied for more than 90% of the last hour. This may indicate an animal is sleeping in the corridor, or that a false detection is occurring due to lighting or dirt. This check can be enabled or disabled in the settings using `CORRIDOR_OCCUPATION_ALARM`.
  - Review the corridor video for the last hour to determine whether a real animal is present or whether the detection is a false positive. If an animal is stuck, verify that door 1 and door 2 are operating correctly and that the animal can move freely. If it is a false positive, check corridor illumination, clean the floor, and check the contrast of the area (see [Contrast](../system_operation/detection.md#contrast)).

* - Communication between homecages has been closed for more than … hours
  - The extra corridor area (`CORRIDOR_AREA_EXTRA`), which checks the passage between the two homecages, was occupied more than 90% of the last `AREA_EXTRA_HOURS` hours: the passage may be blocked.
  - Check the passage between the homecages and the corridor video. If it is a false detection, check the illumination and the contrast of the extra area.

* - Low temperature: … / High temperature: …
  - Temperature has risen above `MAXIMUM_TEMPERATURE` or fallen below `MINIMUM_TEMPERATURE`.
  - Verify the room temperature using an independent sensor and take the appropriate corrective measures.

* - Subjects with low water intake in the last 24 hours: …
  - The subject consumed less than the threshold set by `MINIMUM_WATER_SUBJECT_24H` during the last 24 hours.
  - Verify that the water delivered in each trial is being correctly registered. Check water delivery, valve/solenoid calibration, and confirm that the task is functioning correctly.

* - Subjects with no sessions in the last 24 hours: …
  - The subject has not performed a session during the last 24 hours (this alarm is triggered only for subjects that were active during this period). This check can be turned `ON`/`OFF` with `NO_SESSION_SUBJECT_24H`.
  - Verify corridor access, door 1 operation, RFID functionality, and camera-based detection.

* - No data sync in the last 24 hours.
  - No data has been successfully synchronized with the external server or hard drive during the last 24 hours. Only checked while `SYNC_TYPE` is not `OFF`.
  - Check the rsync_logs to identify the source of the error and verify network connectivity and remote storage availability.

* - Nobody has checked the mice today
  - The `CHECK_MICE_TIME` deadline (`SETTINGS` → `TELEGRAM SETTINGS`) has passed and nobody has confirmed the mice check for the day, either by clicking `CHECK MICE` in the GUI toolbar or via the `/mice_checked` Telegram command.
  - Physically check on the mice as soon as possible, then confirm it with the `CHECK MICE` button or `/mice_checked`.

* - No water was drunk in task: …
  - The subject did not drink any water during the task. This check can be turned `ON`/`OFF` with `NO_WATER_DRUNK`.
  - Verify that the water delivered in each trial is being correctly registered. Check water delivery, valve/solenoid calibration, and confirm that the task is functioning properly.

* - No trials were recorded in task: …
  - The subject did not complete any trials. This check can be turned `ON`/`OFF` with `NO_TRIALS_PERFORMED`.
  - Confirm that the animal entered the operant box and did not fall asleep. Inspect the task logic and verify that all hardware components are functioning correctly.

```
