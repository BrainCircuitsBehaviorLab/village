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

- **A Raspberry Pi 5** (or 4), connected to the network **by Ethernet**. The Raspberry
  Pi 5 compresses the video in software, as it does with the box cameras: at 640×480
  and 60 fps it takes a small part of its CPU, and it does nothing else. The Raspberry
  Pi 4 compresses it in hardware.
- **A camera supported by picamera2**, connected to its camera connector. For the eye
  of a mouse, choose a camera that sees infrared light (without IR filter, "NoIR"),
  with a narrow field of view (a 12–25 mm lens) so the eye fills the image, and
  preferably monochrome and global shutter (e.g. an OV9281 camera with an M12 lens). A
  wide-angle camera is not suitable: the pupil would be a few pixels wide.
  - The camera connectors of the Raspberry Pi 5 are smaller (22 pins) than the ones of
    the Raspberry Pi 4 and of most cameras: use a Raspberry Pi 5 camera cable.
  - Cameras not made by Raspberry Pi (like the OV9281) are not detected by
    themselves: add them to `/boot/firmware/config.txt`, as their instructions say
    (for example, `camera_auto_detect=0` and `dtoverlay=ov9281,cam0`), and restart.
- **Infrared illumination** (850 nm), which the animal does not see.

---

### Setting Up the External Raspberry Pi

The simplest way is to start from the [Training Village image](../resources/image.md),
or from a copy of the SD card of a box: they already have everything the external
camera needs.

1. Write the image to the SD card of the external Raspberry Pi and expand its
   partition, as explained in [Raspberry Pi Disk Image](../resources/image.md).

   Without the image, on a Raspberry Pi with Raspberry Pi OS, clone Training Village
   in `~/village`: the script of the next step installs what is missing.

   ```bash
   git clone https://github.com/BrainCircuitsBehaviorLab/village.git ~/village
   ```

2. Connect the camera and run this script, with the address of the box Raspberry Pi:

   ```bash
   bash ~/village/village/external_camera/setup_external_camera.sh <address of the box Raspberry Pi>
   ```

   It asks for the password of the user (for `sudo`) and:

   - installs what is missing: picamera2, OpenCV, ffmpeg, rsync, chrony and the SSH
     server (nothing, with the image);
   - turns on SSH, so the box Raspberry Pi can take the videos;
   - makes chrony take the time only from the box Raspberry Pi (see
     [Synchronizing the Clocks](#synchronizing-the-clocks-chrony));
   - creates and starts the `external_camera` service, which runs
     `village/external_camera/server.py` every time the Raspberry Pi starts.

   At the end it shows whether the camera was found, and what is left to do on the
   box Raspberry Pi. It can be run again, for example with the address of another
   box. The options written after the address are passed to the program, for example
   `--camera 1`:

   | Option | Default | Description |
   | :--- | :--- | :--- |
   | `--directory` | `~/external_camera_data` | Where the videos are kept until they are taken. |
   | `--port` | `8001` | The port of the requests of the box Raspberry Pi (`EXTERNAL_CAMERA_PORT`). |
   | `--stream-port` | `8002` | The port of the web view; `0` for no web view. |
   | `--camera` | `0` | The index of the camera. |

3. Change the password of the user (`passwd`): SSH is on now, and all the Raspberry
   Pis made from the same image have the same password.

4. Open `http://<address>:8002` in a browser of any computer on the same network
   (`<address>` is the address of the external Raspberry Pi, shown by `hostname -I`)
   to see the camera, and aim and focus it (see
   [Seeing the Camera Before Recording](#seeing-the-camera-before-recording)).

`systemctl status external_camera` shows whether the program is running, and
`journalctl -u external_camera` its messages.

Do not open Training Village on the external Raspberry Pi: both programs would use the
same camera. The program of the external camera is updated with the rest of Training
Village (`git pull` in `~/village`, then `sudo systemctl restart external_camera`):
keep both Raspberry Pis on the same version.

Both Raspberry Pis need addresses that do not change: the external Raspberry Pi takes
the time from the box Raspberry Pi, and the box Raspberry Pi finds the external one at
`EXTERNAL_CAMERA_HOST`. Reserve their IPs in the router, or give them fixed IPs. Their
names (`<name>.local`) work only if each Raspberry Pi has its own: the ones made from
the same image have the same name.

---

### Synchronizing the Clocks (chrony)

The times of the frames of both videos are computed in the same way, from the clock of
each Raspberry Pi, so both clocks must show the same time. **chrony** keeps the clock
of the external Raspberry Pi equal to the one of the box Raspberry Pi, usually within
less than a millisecond over Ethernet (a frame lasts 16.7 ms at 60 fps). It replaces
`systemd-timesyncd`, which Raspberry Pi OS uses to set the time, and it does not change
how the box Raspberry Pi aligns the Bpod events with its videos.

1. On the **box Raspberry Pi**, install chrony, if it does not have it yet, as
   explained in
   [Synchronizing the Clock](../resources/software_installation.md#synchronizing-the-clock-chrony):

   ```bash
   sudo apt install chrony
   ```

   and add to `/etc/chrony/chrony.conf`, keeping its `pool` lines, so it still takes
   the time from the internet:

   ```
   # Other Raspberry Pis of the local network can ask it the time
   allow 10.0.0.0/8
   allow 172.16.0.0/12
   allow 192.168.0.0/16
   # Keeps giving the time if the internet is down
   local stratum 10
   # Corrects the clock slowly
   maxslewrate 500
   ```

   Keep every comment on a line of its own: chrony does not start if a line has a
   comment after its values. Then restart it: `sudo systemctl restart chrony`. These
   lines are harmless in a box without an external camera: no Raspberry Pi asks it the
   time, and its own clock is only corrected more slowly. So they can be in the image
   of all the boxes.

2. On the **external Raspberry Pi**, `setup_external_camera.sh` does it: in the same
   file it comments out the lines of the other time sources (`pool`, `server`,
   `sourcedir`), adds these ones, and restarts chrony. The original file is kept in
   `/etc/chrony/chrony.conf.before-external-camera`.

   ```
   server <address of the box Raspberry Pi> iburst minpoll 2 maxpoll 4 prefer
   maxslewrate 500
   ```

3. Check it on the external Raspberry Pi: `chronyc sources -v` must show the box
   Raspberry Pi marked with `^*`, and `chronyc tracking` the current difference
   (`System time`).

Other Raspberry Pis on the network are not affected: the external Raspberry Pi only
asks the server of its `server` line, and the `allow` lines only allow others to ask.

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

If `ssh-copy-id` says that the identification of the host has changed (the external
Raspberry Pi was replaced, or its SD card written again), remove the old one with
`ssh-keygen -R <address of the external Raspberry Pi>` and run it again.

---

### Settings

In `SETTINGS` → `CAMERA SETTINGS`, turn on `EXTERNAL_CAMERA`. It records every session
with a subject, of every task. Its settings are sent to the external camera when
Training Village starts, every time the settings are saved and at the start of each
session, so it needs no other configuration.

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

### Seeing the Camera Before Recording

To aim and focus the camera, or to check its light, open in a browser of any computer
on the same network (the box Raspberry Pi too):

```
http://<address of the external Raspberry Pi>:8002
```

- It shows the camera all the time, also when it is not recording: the camera is
  opened when its program starts.
- It shows the image with the settings of the external camera (exposure, gain,
  resolution and framerate). Training Village sends them when it starts and every
  time the settings are saved, so the effect of a change is seen right away, without
  recording. During a session they are not changed: the new ones are applied when it
  ends.
- It shows 10 images per second, as JPEG: enough to aim, focus and check the light,
  but the video is recorded in H.264, with all its frames.
- While its tab is not visible (another tab, a minimized window), it stops, so the
  Raspberry Pi does not compress images that nobody sees. It comes back when the tab is
  shown again.
- The port of the web view is changed with the `--stream-port` option of
  `setup_external_camera.sh`.
- If the page does not load, `systemctl status external_camera` on the external
  Raspberry Pi shows whether its program is running, and
  `journalctl -u external_camera` why not (for example, it does not find the camera).
  With a NoIR camera, a black image usually means no infrared illumination.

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
