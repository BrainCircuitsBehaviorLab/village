## Saved Data and Video

The Training Village automatically handles all aspects of data collection, including raw
and processed behavioral datasets, video recordings, video-tracking coordinates, and
system metrics.

---

### Directory Hierarchy & Folder Structure

The `village_projects/` directory is structured as follows:

```text
village_projects/
└── projectName/
    ├── code/
    ├── media/
    └── data/
```

A dedicated folder is created for each project using the specified project name. Each
project contains three subdirectories:

- **`code/`**: Stores all executable Python source code and experiment-specific scripts.
  See the [PROTOCOL & TASK DESIGN][CREATE] section for a detailed breakdown.
- **`media/`**: *(Optional)* Stores audio tracks, videos, or image assets required by
  behavioral tasks.
- **`data/`**: Central repository for all experimental outputs, including raw and
  processed data files and videos.

---

### Inside the Data Folder

```text
data/
├── sessions/
├── videos/
└── systemName/
```

- **`sessions/`**: Contains one subfolder per animal with raw and parsed session datasets.
- **`videos/`**: Contains one subfolder per animal with video recordings.
- **`systemName/`**: Named after your system ID; contains platform-wide metrics and
  hardware logs.

---

### System Configuration Folder (`systemName/`)

```text
systemName/
├── rsync_logs/
├── data_removal_logs/
├── old_events/
├── events.csv
├── subjects.csv
├── sessions_summary.csv
├── temperatures.csv
├── active_history.csv
├── deleted_sessions.csv
├── water_calibration.csv
└── sound_calibration.csv
```

#### Core Data Files

- **`events.csv`**: Log of all system events. Columns: `date`, `type`, `subject`,
  `description`.

- **`subjects.csv`**: Table with one row per subject, used to track the settings that
  will be applied in each subject's next session. Columns: `name`, `tag`,
  `basal_weight`, `active`, `next_session_time`, `next_settings`.
  The `next_settings` field is a JSON string containing the parameters computed for the
  upcoming session, including `next_task` and `refractory_period`. The
  `next_session_time` field indicates the earliest time at which the subject is eligible
  for another session; it is calculated by adding `refractory_period` to the end time of
  the previous session.

- **`sessions_summary.csv`**: Summary table of all the sessions with a subject. A new
  row is appended each time a session ends, also when it has no completed trials (with
  `trials` and `water` at 0 and empty `settings`) or an error happened while saving it.
  Columns:
  `date`, `subject`, `tag`, `weight`, `task`, `duration`, `trials`, `water`,
  `settings`.

  ```{admonition} Note
  :class: warning
  For the `water` column to be populated, water intake must be explicitly recorded within
  the task definition (see [PROTOCOL & TASK DESIGN][CREATE]).
  ```

#### Other Data Files

- **`temperatures.csv`**: Hourly temperature and humidity log, recorded automatically.
  Columns: `date`, `temperature`, `humidity`.

- **`active_history.csv`**: Log of every change to a subject's `active` schedule
  (ON/OFF/hours), so that past activity plots use the schedule each subject actually had
  at each moment.

- **Calibration files** (`water_calibration.csv`, `sound_calibration.csv`, and one per
  custom calibration, e.g. `led_calibration.csv`): every measurement saved by each
  calibration. Their values can be retrieved and used within tasks (see
  [Calibrations](../calibrations/overview.md)).

- **`deleted_sessions.csv`**: List of manually deleted sessions.

  ```{admonition} Important
  :class: warning
  Deleting a session never removes the underlying data — it simply adds an entry to this
  list, causing the session to be excluded from `sessions_summary.csv` and from the
  per-subject global session file.
  ```

#### Log Folders

- **`rsync_logs/`**: Log of every data synchronization and backup attempt with a remote
  server or external drive, regardless of whether it succeeded or failed.
- **`data_removal_logs/`**: Log of the deletion process for videos that have already been
  synchronized to a remote server or external drive.
- **`old_events/`**: To prevent `events.csv` from growing too large, a new file is
  created once a line threshold is exceeded (50,000 rows). Older event records are
  archived here. The same applies to the other tables of this folder, such as
  `sessions_summary.csv`, if they ever reach that size.

---

### Subject Behavioral Sessions

- **Storage path:** `data/sessions/{subject}/`
- **Filename format:** `{subject}_{task}_{timestamp}`

Three files are generated for every session with a subject and at least one completed
trial (a session with no completed trials is not saved, and a task launched manually
without a subject saves nothing):

```text
data/sessions/{subject}/
├── {filename}_RAW.csv
├── {filename}.csv
└── {filename}.json
```

#### 1. Raw Session (`{filename}_RAW.csv`)

One row per event. During the session, the events are written as they happen to
`data/sessions/session.csv`; when the session ends, that file is copied here.

| Column | Description |
| :--- | :--- |
| `TRIAL` | Trial index. |
| `START` | Absolute Unix timestamp (4 decimal places) marking the onset of a state or event. |
| `END` | Absolute Unix timestamp of state termination (empty for instantaneous events). |
| `MSG` | Message type (see standards below). |
| `VALUE` | Value associated with the message. |

**Message type standards (`MSG`):**

- `TRIAL_START` / `TRIAL_END`: The start and the end of the trial (in `START`).
- `_Transition_to_{stateName}`: The moment a state is entered (in `START`).
- *Event name* (`Port1In`, `Tup`, `sound`...): An event, at the time in `START`.
- *Custom variable tag*: Any value registered with `register_value()` (e.g.,
  `outcome`, `water`). The tag name is written to `MSG` and its value to `VALUE`.
- `TRIAL`: Written when the trial ends, with its start in `START` and its end in
  `END`.
- `STATE_{stateName}`: Written when the trial ends, one row per visit to each state,
  with its start in `START` and its end in `END`.
- `date`, `trial`, `subject`, `task`, `system_name`: Which session and trial it is,
  in `VALUE`, written when the trial is complete.

#### 2. Processed Session (`{filename}.csv`)

A parsed, trial-by-trial overview: instead of one row per event, this file contains one
row per trial. Each row is built when its trial finishes (after `after_trial`), and the
file is saved when the session ends. Its columns are the keys of the trial data (see
[Trial data](../protocols/tasks_bpod.md#trial-data)): `date`, `trial`, `subject`,
`task`, `system_name`, `TRIAL_START`, `TRIAL_END`, one column for each state and event,
`ordered_list_of_events`, the values registered with `register_value()`, and, at the
end, `run_mode`. The cells of the state and event columns are lists of times, saved
as text (`"[1793961057.5, 1793961059.2]"`).

```{admonition} run_mode
:class: note
The `run_mode` field is set to `Manual` if the session was launched manually from the
GUI, or `Auto` if it was triggered automatically upon detecting an animal in the corridor.
```

#### 3. Session Settings Metadata (`{filename}.json`)

Stores all parameters used during the session: `minimum_duration`, `maximum_duration`,
`run_mode`, `observations`, and all custom protocol parameters.

To add a note to a session, click on its entry in `sessions_summary` within the GUI. A
panel listing all session parameters will appear; the `observations` field is editable
and empty by default.

```{admonition} Tip
:class: note
Although `.json` files already capture all parameters used in a session, it is good
practice to also record relevant variables from within the task using `register_value()`,
as this makes them directly accessible in the `.csv` file.
```

#### Aggregate History File

In addition to the per-session files, a persistent history file is maintained in each
subject's directory:

- **`{subject}.csv`**: Compiles every historical session completed by that animal. New session rows are appended each time a session ends. It has the same columns as the processed session files, plus a `session` column that numbers the sessions of the subject, and it begins with `session`, `date`, `trial`, `subject`, `task`, `system_name`, `run_mode`, followed by the other columns in alphabetical order. When a session is deleted in `DATA`, the file is rebuilt from the other sessions (it is removed if no session is left). This aggregate dataset is essential for adaptive automated training (`training_protocol.py`), allowing the system to evaluate progression milestones — for example, verifying whether an animal achieved >80% accuracy over its last three sessions before advancing to the next training stage.

---

### Video Recordings & Frame Data

Every recording produces two files with the same name: an `.mp4` video (H.264) and a
`.csv` table with one row per frame.

#### Box Videos (one per session)

- **Storage path:** `data/videos/{subject}/`
- **Filename format:** `{subject}_{task}_{timestamp}`, the same as the session files.
- **Video:** 640×480 at 30 FPS by default (`CAM_BOX_RESOLUTION` and `CAM_BOX_FRAMERATE`
  in `SETTINGS` → `CAMERA SETTINGS`).

The box camera records from the start to the end of every session with a subject. If
the camera has to be restarted during the session, the pieces are merged back into one
video when the session ends.

| Column | Description |
| :--- | :--- |
| `frame` | Frame index. |
| `trial` | Trial running during that frame. |
| `annotation` | Text set from the task with `cam_box.write_text()` (empty if none). |
| `timestamp` | Capture time of the frame (Unix timestamp, Raspberry Pi clock). |
| `x_position` | X coordinate of the animal's center of mass. Only with `CAM_BOX_TRACKING_POSITION` ON. |
| `y_position` | Y coordinate of the animal's center of mass. Only with `CAM_BOX_TRACKING_POSITION` ON. |

#### External Camera Videos (one per session)

- **Storage path:** `data/videos/{subject}/EXTERNAL/`
- **Filename format:** `{subject}_{task}_{timestamp}_EXTERNAL`
- **Only with** `EXTERNAL_CAMERA` ON: a second video of every session, recorded by a
  camera connected to another Raspberry Pi, with the same `frame`, `trial`,
  `annotation` (empty) and `timestamp` columns, and a `.json` file with the settings of
  the recording (see [External Camera](../devices/external_camera.md)).

#### Corridor Videos (continuous)

- **Storage path:** `data/videos/`
- **Filename format:** `CORRIDOR_{timestamp}`
- **Video:** 640×480 at 10 FPS by default (`CAM_CORRIDOR_FRAMERATE` in `SETTINGS` →
  `CAMERA SETTINGS`; the resolution is fixed).

The corridor camera records 24/7, starting a new file every `CORRIDOR_VIDEO_DURATION`
seconds (30 minutes by default). These videos are not synchronized and are deleted after
`DAYS_OF_VIDEO_STORAGE` days (see [Data Persistence & Backups](../preparation/backup.md)).

| Column | Description |
| :--- | :--- |
| `frame` | Frame index. |
| `annotation` | The most recent system event (the same text shown on the video). |
| `timestamp` | Capture time of the frame (Unix timestamp, Raspberry Pi clock). |

### Frame Annotations & On-Screen Overlays

Both cameras render diagnostic text overlays burnt directly into the video frames.

**Operant box camera:**
- **Top row:** `<filename>  trial: N  <annotation text>` — filename, trial number, and
  optional custom text set from within the task.
- **Bottom row:** `<duration>  frame: N  area1: N  area2: N...` — elapsed recording time,
  frame number, and pixel counts for each active tracking area.

**Corridor camera:**
- **Top row:** `<filename>  <annotation text>` — filename and the timestamp and
  description of the most recent system event.
- **Bottom row:** `<duration>  frame: N  area1: N  area2: N...` — same format as above.

In addition to the text overlays, when `VIEW_DETECTION` is enabled the system draws two
additional visual layers: the thresholded detection mask, and the boundary lines
delimiting each active tracking area. This option is configurable under `MONITOR` →
`DETECTION SETTINGS`, but the corridor and box cameras handle it very differently:

- **Corridor:** `VIEW_DETECTION_CORRIDOR` is drawn with cv2 directly onto the frame, so
  it is burnt into the saved video file as well as the live preview.
- **Operant box:** `VIEW_DETECTION_BOX` is drawn with QPainter on top of the live
  preview widget only — it is **never** encoded into the saved video, regardless of
  whether it is enabled or disabled.

```{note}
In practice, both can be left permanently enabled, though for different reasons:

Keep `VIEW_DETECTION_CORRIDOR` permanently enabled. Corridor recordings are not
critical data, and having the overlay burnt in makes it easy to verify at a glance that
pixel detection is working correctly across all areas.

`VIEW_DETECTION_BOX`, on the other hand, never touches the saved video, so there is no
downside to leaving it permanently enabled too — it only adds a live visual aid on the
`MONITOR` screen while you work.
```

See the [Custom Camera Drawing][CAMERA] section for how this `draw` (disk + screen) vs.
`draw_preview` (screen only) split also applies to overlays you add yourself.

---

### How the Data Files Drive Automated Training

The Training Village uses a closed-loop parameter cycle to drive fully autonomous
training progression across days without requiring human intervention:

```text
              [ subjects.csv ]
         (Reads current next_settings)
                     │
                     ▼
        [ Active Behavioral Session ]
                     │
       (Saves parameters actually used)
                     ▼
  [ {filename}.json + sessions_summary.csv ]
                     │
       (Session ends → training_protocol.py
        evaluates performance history)
                     ▼
  [ Updated next_settings in subjects.csv ]
```

1. **Initialization:** When an animal is recognized, its profile variables are loaded
   from the `next_settings` field in `subjects.csv`.
2. **Archiving:** The parameters used for the current session are saved to
   `{filename}.json`, and also, as a JSON string, to the `settings` column of that
   session's row in `sessions_summary.csv`.
3. **Evaluation:** At the end of the session, `training_protocol.py` runs automatically
   and analyzes the animal's historical performance trends from `{subject}.csv`.
4. **Update:** The script computes the adjusted parameters for the next session
   (advancing stages, modifying task variables, or updating the refractory period) and
   writes them back to the `next_settings` field in `subjects.csv`.

---

### Projects Used in Several Boxes

Each box keeps the data of its own sessions. If the subjects of a project run sessions
in more than one box (for example, a subject moved from one box to another), each box
would only know the sessions run in it: the history `{subject}.csv` would be incomplete,
and the training would continue from the `next_settings` of that box, not from where
the subject really is.

To avoid this, turn on `MULTI_BOX_PROJECT` (`SETTINGS` → `ADVANCED SETTINGS`) in every
box of the project. All of them must sync to the same place (`SYNC_TYPE` `SERVER`, or
`HD` with a drive shared by all the boxes, such as a network drive), and each one must
have its own `SYSTEM_NAME`.

Then, after each session, when the system starts, and every hour while it is waiting,
the box takes from there what the other boxes have synchronized, for the subjects of
its `subjects.csv`:

- **Sessions:** the session files (`{filename}.csv`, not the raw ones nor the videos)
  run in other boxes are copied to the subject's directory. The files of the box are
  never overwritten.
- **History:** `{subject}.csv` is rebuilt with all the sessions, in order of date,
  leaving out the sessions deleted in any box.
- **Training:** when the latest session of a subject has just arrived from another box,
  its `next_settings` and `next_session_time` are taken from the `subjects.csv` of that
  box, so the training continues where it was. If you change them by hand afterwards,
  your change is kept until a newer session arrives from another box.

A box never writes into another one: it only reads what the others synchronized, and
only in its `SYNC` state, when no task is running. The changes are then synchronized
as usual. While a box takes the data (a few seconds), no subject can enter it.

```{admonition} Good to know
:class: note
- `sessions_summary.csv` and the `DATA` screen of each box still show only the sessions
  run in that box.
- The sessions are ordered by the date in their filenames: the clocks of the boxes must
  be right (they are set automatically over the network).
- A subject moved to another box takes up to an hour to get its data in the new box.
  Its first session there must not start before: restart Village in the new box to
  take the data at once.
- The tables of the other boxes are kept in the `.other_boxes` directory of the
  project, which is not synchronized.
```



[CREATE]: /protocols/project_structure.md
[CAMERA]: /devices/camera.md
