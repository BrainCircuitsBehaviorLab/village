## External Camera

The external camera records a second video of every session, for example of the eye
of the animal to measure its pupil, with a camera connected to **another Raspberry
Pi** on the same network. The Raspberry Pi of the box tells it when to start and stop,
the name of the files and the trial that starts, and after the session it takes its
files and synchronizes them with the rest of the data.

A second Raspberry Pi is used because the two camera connectors of the box Raspberry
Pi are already in use (corridor and box cameras), and because recording a third video
there would take CPU time from the task.

---

### What You Need

- **A Raspberry Pi 4** (or 5) with Raspberry Pi OS, connected to the network **by
  Ethernet**. The Raspberry Pi 4 compresses the video in hardware, so recording takes
  almost no CPU time.
- **A camera supported by picamera2**, connected to its camera connector. For the eye
  of a mouse, choose a camera that sees infrared light (without IR filter, "NoIR"),
  with a narrow field of view (a 12–25 mm lens) so the eye fills the image, and
  preferably monochrome and global shutter (e.g. an OV9281 camera with an M12 lens). A
  wide-angle camera is not suitable: the pupil would be a few pixels wide.
- **Infrared illumination** (850 nm), which the animal does not see.

---

### Setting Up the External Raspberry Pi

1. Copy two files of Training Village to a folder of the external Raspberry Pi, for
   example `~/external_camera/`: `village/external_camera/server.py` and
   `village/scripts/camera_stream.py`.

2. Install OpenCV, used by the web view to aim the camera:

   ```bash
   sudo apt install python3-opencv
   ```

3. Run the program to try it:

   ```bash
   python3 ~/external_camera/server.py
   ```

   Open `http://<address>:8002` in a browser of any computer on the same network
   (`<address>` is the address of the external Raspberry Pi, shown by `hostname -I`) to
   see the camera, and aim and focus it. The videos are saved in
   `~/external_camera_data/` until the box Raspberry Pi takes them.

   | Option | Default | Description |
   | :--- | :--- | :--- |
   | `--directory` | `~/external_camera_data` | Where the videos are kept until they are taken. |
   | `--port` | `8001` | The port of the requests of the box Raspberry Pi (`EXTERNAL_CAMERA_PORT`). |
   | `--stream-port` | `8002` | The port of the web view; `0` for no web view. |
   | `--camera` | `0` | The index of the camera. |

4. Make it start with the Raspberry Pi. Create
   `/etc/systemd/system/external_camera.service` (replace `pi` with the user of the
   Raspberry Pi):

   ```ini
   [Unit]
   Description=Training Village external camera
   After=network-online.target

   [Service]
   User=pi
   ExecStart=/usr/bin/python3 /home/pi/external_camera/server.py
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```

   and enable it:

   ```bash
   sudo systemctl enable --now external_camera
   ```

   `systemctl status external_camera` shows whether it is running, and
   `journalctl -u external_camera` its messages.

---

### Synchronizing the Clocks (chrony)

The times of the frames of both videos are computed in the same way, from the clock of
each Raspberry Pi, so both clocks must show the same time. **chrony** keeps the clock
of the external Raspberry Pi equal to the one of the box Raspberry Pi, usually within
less than a millisecond over Ethernet (a frame lasts 16.7 ms at 60 fps). It replaces
`systemd-timesyncd`, which Raspberry Pi OS uses to set the time, and it does not change
how the box Raspberry Pi aligns the Bpod events with its videos.

1. Install it on **both** Raspberry Pis:

   ```bash
   sudo apt install chrony
   ```

2. On the **box Raspberry Pi**, add to `/etc/chrony/chrony.conf` (with the network of
   your Raspberry Pis), keeping its `pool` lines, so it still takes the time from the
   internet:

   ```
   allow 192.168.1.0/24    # the network of the Raspberry Pis
   local stratum 10        # keeps serving the time if the internet is down
   maxslewrate 500         # corrects the clock slowly
   ```

3. On the **external Raspberry Pi**, comment out the `pool` lines of the same file and
   add:

   ```
   server <address of the box Raspberry Pi> iburst minpoll 2 maxpoll 4 prefer
   maxslewrate 500
   ```

4. Restart it on both: `sudo systemctl restart chrony`.

5. Check it on the external Raspberry Pi: `chronyc sources -v` must show the box
   Raspberry Pi marked with `^*`, and `chronyc tracking` the current difference
   (`System time`).

The box Raspberry Pi needs an address that does not change (a fixed IP, an IP reserved
in the router, or its `.local` name); otherwise the external Raspberry Pi loses the
synchronization when it changes. Other Raspberry Pis on the network are not affected:
the external Raspberry Pi only asks the server of its `server` line, and the `allow`
line only allows others to ask.

At the start of every recording, the external camera reports the state of its clock.
If it is not synchronized, or it is more than 5 ms away from its source, an alarm is
sent; the video is recorded anyway.

---

### Letting the Box Raspberry Pi Take the Files

The box Raspberry Pi takes the files through SSH, without a password. On the **box
Raspberry Pi**, with the user that runs Training Village:

```bash
ssh-keygen          # only if it has no key yet (press Enter to the questions)
ssh-copy-id pi@<address of the external Raspberry Pi>
```

---

### Settings

In `SETTINGS` → `CAMERA SETTINGS`, turn on `EXTERNAL_CAMERA`. It records every session
with a subject, of every task. Its settings are sent to the external camera at the
start of each session, so it needs no other configuration.

| Setting | Description |
| :--- | :--- |
| `EXTERNAL_CAMERA_HOST` | The address (IP or hostname) of the external Raspberry Pi. |
| `EXTERNAL_CAMERA_PORT` | The port of its program (`--port`, 8001 by default). |
| `EXTERNAL_CAMERA_USER` | Its user, used to take the files through SSH. |
| `EXTERNAL_CAMERA_FRAMERATE` | Frames per second (60 by default). |
| `EXTERNAL_CAMERA_RESOLUTION` | Resolution of the video (640×480 by default). |
| `EXTERNAL_CAMERA_EXPOSURE` | Exposure time in microseconds; 0 for automatic. It cannot be longer than the time between frames (16666 at 60 fps). |
| `EXTERNAL_CAMERA_GAIN` | Analogue gain; 0 for automatic. |

---

### What Happens in Each Session

1. When the session starts, together with the box camera, the external camera starts
   recording a video with the name of the session plus `_EXTERNAL`.
2. At the start of each trial, it is told the trial number, saved with every frame.
3. When the session ends, it stops and moves its files to its videos folder.
4. In the `SYNC` state, before the usual synchronization, the box Raspberry Pi takes
   the files to `data/videos/{subject}/EXTERNAL/` and removes them from the external
   Raspberry Pi. The usual synchronization then uploads them, and they are deleted
   from the box Raspberry Pi after `DAYS_OF_VIDEO_STORAGE` days, like the box videos.

The requests are sent in the background, so a slow or unreachable external camera
never stops the task:

- **If it cannot start recording** (it is off, not connected, without camera or
  without space), an alarm is sent and the session goes on without its video. The
  alarm is sent only once until it works again; afterwards, the failures are recorded
  as errors in `EVENTS`.
- **If it stops receiving messages while recording** (Training Village was closed in
  the middle of a session), it stops by itself after 5 minutes and keeps the files.
- **If it stops in the middle of a recording** (power cut), the files are kept the
  next time it starts: the frames table up to that moment, and the video, which may
  not be readable.
- **If the files cannot be taken**, they stay in the external Raspberry Pi and are
  taken after the next session.

---

### Files

`data/videos/{subject}/EXTERNAL/{filename}_EXTERNAL` with three extensions, where
`{filename}` is the name of the session files:

- **`.mp4`:** the video (H.264).
- **`.csv`:** one row per frame, with the columns of the table of the box camera:

  | Column | Description |
  | :--- | :--- |
  | `frame` | Frame index, from 1. |
  | `trial` | Trial running during that frame. |
  | `annotation` | Always empty (kept for the same columns as the box camera). |
  | `timestamp` | Capture time of the frame (Unix timestamp). |

- **`.json`:** the settings of the recording, the camera model, the number of frames,
  and the state of the clock (chrony) when the recording started and stopped.

The `timestamp` is computed as in the box camera, so with the clocks synchronized the
times of both tables can be compared directly: to find the frame of the external
camera at a moment of the session (a Bpod event, a frame of the box video), look for
the row with the closest `timestamp`.

---

### Network

All the communication stays in the local network: requests to the external camera
(TCP, `EXTERNAL_CAMERA_PORT`), SSH to take the files (TCP 22) and chrony (UDP 123).
If the network of your institution blocks traffic between devices, connect both
Raspberry Pis with a direct Ethernet cable on a network of their own (the box Raspberry
Pi then needs a USB Ethernet adapter, as its port is used by the main network).

The program of the external camera has no password: anyone on the network could start
or stop its recordings. Do not make it reachable from the internet.
