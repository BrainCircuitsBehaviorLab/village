## System Logic (State Machine)

<img src="/_static/states.webp" class="zoomable" alt="System states diagram" />


This is the state diagram of all possible system states and their descriptions.

Black arrows represent events that trigger a state transition, while red arrows indicate possible alarms, which may or may not cause a state change.

States in green represent a normal cycle in automatic mode. States in blue indicate manual manipulation of the system by a user. The orange state is reached after an error that the system cannot resolve on its own, requiring remote intervention.

Lighter-colored states are transitional and resolve quickly, leading to darker-colored states, which are stable states.

### Normal Cycle for an Animal Session

A typical session of an animal performing a task follows this sequence:

1. `WAIT`: The system remains in this state until an RFID detection occurs.
2. `DETECTION`: In this state, the system determines whether the subject is allowed to enter the operant box.
3. `ACCESS`: If the subject is allowed to enter, Door 1 is closed, and Door 2 is opened.
4. `LAUNCH_AUTO`: The task is automatically launched.
5. `RUN_INITIAL`: The task begins, but Door 2 remains open until the corridor is empty.
6. `CLOSE_DOOR2`: Once the corridor (areas 2, 3 and 4) stays empty for `DETECTION_DURATION` (0.5 s by default), Door 2 is closed.
7. `RUN_CLOSED`: The task is running, and the subject inside the operant box is not allowed to leave until a configurable minimum time for the task has elapsed.
8. `OPEN_DOOR2`: Once the minimum time has elapsed, Door 2 opens.
9. `RUN_OPEN`: The subject is allowed to leave the operant box if desired, or it may continue performing the task. At this point, two possible scenarios can occur:

#### Option A: The Subject Leaves Before the Task’s Maximum Time

If the scale detects that the animal is returning to the home cage, the system transitions to:

10. `EXIT_UNSAVED`: Door 2 is closed, and Door 1 is opened to allow the subject to return home.
11. `SAVE_OUTSIDE`: After the subject has returned to the home cage, the task is closed, and all data is saved.
12. `SYNC`: The system synchronizes the new data with a remote server or hard drive.


#### Option B: The Subject Stays in the Box Until the Maximum Time

If the subject does not leave the operant box before the task’s maximum time is reached, the system transitions to:

10. `SAVE_INSIDE`: The task is closed, and all data is saved while the subject is still inside the operant box.
11. `WAIT_SUBJECT_EXIT`: Until the subject attempts to leave and is detected by the scale.
12. `EXIT_SAVED`: Once detected by the scale, Door 2 is closed, and Door 1 is opened, allowing the subject to return to the home cage.
13. `SYNC`: The system synchronizes the new data with a remote server or hard drive.

#### In Both Cases

The system transitions back to the initial WAIT state, ready for the next session.

### Other Ways a Session Ends

- **The task sets `force_stop`** (see [Ending the session from the task](force-stop)):
  the session ends without waiting for the minimum or the maximum time, and continues
  as in Option B. In `RUN_CLOSED`, door 2 opens at once (`OPEN_DOOR2`) and `RUN_OPEN`
  saves the data (`SAVE_INSIDE`). In `RUN_INITIAL`, door 2 is still open, so the data
  is saved directly (`SAVE_INSIDE`). In `RUN_OPEN`, the data is saved as when the
  maximum time is reached.
- **The STOP button, an error in the task, or a wrong RFID detection** (another subject
  detected in the corridor while one is in the box): `OPEN_DOOR2_STOP` opens door 2
  and disconnects the RFID reader, so that no other subject can enter, and the session
  continues as in Option B (`SAVE_INSIDE`). The errors and the wrong detections raise
  an alarm. In the three cases, turn the RFID reader back on from the `MONITOR`
  screen once the problem is solved.
