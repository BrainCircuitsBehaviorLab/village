## Animal Detection & Tracking

An automated animal detection algorithm operates continuously on both the corridor camera and the operant box camera. The algorithm processes each image by converting it to black-and-white pixels based on a set luminance threshold (pixels above the threshold are marked white, and those below are marked black). By counting the pixels of the animal's color (black by default, see `DETECTION_COLOR` below), the system determines whether a specific area is empty, contains one animal, or holds multiple animals.

In addition to this pixel-counting baseline, an advanced tracking algorithm runs by default on the operant box camera feed. This module tracks the animal’s absolute position in real time utilizing OpenCV’s contour detection (`findContours`) to compute the exact center of mass (centroid) of the subject.

While this advanced tracking module increases CPU overhead, its execution time at a resolution of 640x480 is highly optimized, taking only **4 to 5 ms per frame**. Given the standard frame rate of the operant box camera (**30 fps**, or approximately **33 ms per frame**), the system has more than enough computational headroom to execute tracking on every single frame without latency.

This advanced tracking module can be toggled on or off via `SETTINGS` -> `CAMERA SETTINGS` -> `CAM_BOX_TRACKING_POSITION`.

```{admonition} Important
:class: warning
As mentioned in [System Requirements](../overview/requirements.md), maintaining uniform and stable illumination—both visible and infrared, across both the corridor and the operant box environments—is absolutely critical for accurate computer vision tracking.
```

---


### Detection in the Corridor

The physical corridor is typically constructed using white 3D-printing filament, which optimizes the detection of dark-colored animals. However, if your facility uses light-colored animals, the corridor can be printed in black. You can easily invert the binary logic by configuring `SETTINGS` -> `CORRIDOR SETTINGS` -> `DETECTION_COLOR`.

```{admonition} Note
:class: note
Toggling the `DETECTION_COLOR` parameter automatically synchronizes the pixel detection logic across both the corridor and the operant box cameras simultaneously.
```

To set up detection in the corridor, you must configure four distinct bounding boxes (represented by the green, magenta, blue, and red rectangles in the interface):

```{image} /_static/detection_settings.webp
:width: 70%
:align: center
```

*   **`Area 1`:** Should cover the corridor section before the first door.
*   **`Area 2`:** Should span from the first door up to the beginning of Area 3.
*   **`Area 3`:** Starts where Area 2 ends and extends to the second door. It should be large enough to fully contain one animal but not exceed that size significantly. This is the area where the RFID reader is located.
*   **`Area 4`:** Should cover the corridor section after the second door.

```{image} /_static/areas.webp
:width: 40%
:align: center
```

```{admonition} Important
:class: warning
Access is granted only when Areas 1, 2, and 4 are empty and Area 3 is occupied by
exactly one animal. Consequently, Area 3 should be sized to fully accommodate a single
animal while remaining small enough to make it harder for two animals to fit inside it
simultaneously.
That said, when animals are very close together it may be unavoidable that two of them
are completely inside Area 3, which is why the system also enforces a maximum pixel
count condition, described below.
```

The system classifies the occupancy of each area based on three key parameters:
*   **`threshold` (`thr_day` / `thr_night`):** The numerical value that determines whether a pixel is classified as white or black. This parameter is adjusted independently for each area, and for the corridor, independently for day and night: each corridor area exposes two controls, `thr_day` and `thr_night`, so lighting changes between day and night don't require re-calibrating on the fly. The one that is not currently effective is shown greyed out. Operant box areas only have a single `threshold`, since the box has no automated day/night lighting cycle and lighting stays the same throughout the task. Whichever threshold is active, it should be tuned so that when the area is completely empty, the detected pixel count is zero, and when an animal is present, it captures the maximum possible number of pixels.
*   **`empty_limit`:** An area is empty while its number of detected pixels is below this value, and occupied once it reaches it (20 by default).
*   **`subject_limit`:** The maximum pixel threshold for a single animal. Exceeding this limit flags the area as potentially containing multiple subjects.

To calibrate the binarization threshold, allow an animal into the corridor and enable the `VIEW_DETECTION` overlay. This visual feedback highlights the binarized pixels in real time, letting you tune parameters accurately; remember to calibrate `thr_day` under daytime lighting and `thr_night` under nighttime/IR lighting, since they are independent values:

![Detection](/_static/detection.webp)


To calibrate the remaining two limits (`empty_limit` and `subject_limit`), review the following empirical example:


![Mice positions](/_static/mice_positions.webp)

In this scenario, a single animal typically occupies between 1,800 and 2,800 pixels depending on its posture, whereas two overlapping mice occupy between 2,600 and 3,600 pixels. Setting the `subject_limit` to approximately 2,500 pixels establishes a safe operational margin, though there may be cases where a single animal is not allowed to enter if it stretches fully.

Even with conservative thresholds, two animals can be misdetected as a single subject if they align perfectly by stacking on top of each other. To minimize such errors, the gating algorithm mandates that all camera conditions remain stable for at least **500 ms** following an RFID detection, as it is highly improbable for two animals to maintain such static, perfect alignment for that duration.


```{admonition} Calibration Best Practices
:class: warning
* **Never set `empty_limit` to zero:** Always maintain a small tolerance margin (20 pixels by default; raise it if the empty corridor shows some noise). With `empty_limit` at zero no area can ever be empty, so the system would lock, preventing animals from entering the operant box.
* **Be conservative with `subject_limit`:** It is critical to prevent a double-entry (two animals sneaking into the operant box together). Set this threshold tightly. If a single animal stretches out fully and temporarily exceeds the limit, it will simply be denied entry and can retry later.
```

---

<img src="/_static/entrances.webp" class="zoomable" alt="entrances" />

When an animal is detected by the RFID antenna, the system evaluates the real-time pixel status of all four regions. For the system to safely open the gate and permit entry into the behavioral arena, **Areas 1, 2, and 4 must be empty (below empty_limit), and Area 3 must contain only one animal (below subject_limit)**.

These conditions must remain stable for a minimum hold-duration of **500 ms**, and no other RFID scans must have occurred within the previous 15 seconds. Both timing parameters can be customized under `SETTINGS` -> `CORRIDOR SETTINGS`.

---



### Detection in the Operant Box

```{image} /_static/detection_settings2.webp
:width: 70%
:align: center
```

The system supports the definition of up to four custom zones within the operant chamber. Each configured area can be assigned one of three operational behaviors:


*   **`ALLOWED`:** A zone where the animal is expected to be. The pixels of all `ALLOWED` areas are added together. If the total stays above the `subject_limit`, an alarm is sent via Telegram, because two animals may have entered the box by mistake.
*   **`NOT_ALLOWED`:** A zone where the animal should not be. The pixels of all `NOT_ALLOWED` areas are added together. If the total stays at or above the `empty_limit`, an alarm is sent via Telegram.
*   **`TRIGGER`:** A zone that lets your code react to the animal's position (using the advanced tracking algorithm and not the simple pixel count). When the tracked coordinates $(x, y)$ of the animal are inside the zone, its `areaN_is_triggered` variable is `True`, and a user-defined Python class can react to it (see [Camera](../devices/camera.md)): playing a visual or auditory cue, lighting a LED, or moving the task to its next state. `TRIGGER` zones need `CAM_BOX_TRACKING_POSITION` ON.

If `CAM_BOX_TRACKING_POSITION` is ON, the animal's position is tracked only inside the union of the active areas (those not set to `OFF`). Every part of the box the animal can reach must therefore be covered by at least one active area.

**Combining areas.** The simplest setup is one large `ALLOWED` area covering the whole image, with `NOT_ALLOWED` or `TRIGGER` areas placed inside it.

If part of the image contains something that would be detected as an animal, such as dark objects outside the box, leave it out by using several `ALLOWED` areas instead (for example, one for each arm of a T-maze). These areas should not overlap: their pixels are added, so an animal in the overlap would be counted twice and could look like two animals.

In the reference image above, the corridor and the touchscreen area are elevated and represent the zones where animals are expected to be. The blue and red zones, on the floor, should remain free of animals unless one has jumped into them.


```{admonition} Note
:class: note
While a task is running, a customizable function is called on every frame of the box camera. Besides `areaN_is_triggered` and the animal's $(x, y)$ coordinates, it receives `areaN_animals` for every active area: `0`, `1` or `2` (two or more) animals, computed from the area's pixel count and the `empty_limit` and `subject_limit` thresholds, without tracking (`-1` if the area is `OFF`). This makes it possible to act both when an animal is in an area and when the area is empty (for example, closing a door only when nothing is under it), and to write code that depends on the continuous coordinate stream to log trajectories or trigger position-dependent stimuli. See [Reacting to the Animal's Position](../devices/camera.md#reacting-to-the-animals-position).
```

---

### Camera Adjustments: Lens Position, Sharpness & Exposure

Below the corridor and box detection areas, the `DETECTION SETTINGS` tab also provides a `CORRIDOR ADJUSTMENTS` panel (only shown when `USE_CORRIDOR` is **ON**) and a `BOX ADJUSTMENTS` panel, letting you tune each camera's image quality directly while watching the live preview, without having to go through `SETTINGS`:

```{image} /_static/detection_settings3.webp
:width: 40%
:align: center
```

*   **`lens_position`:** The focus position of the camera lens (0-10). Increase or decrease it while watching the preview until the image is sharp.
*   **`sharpness`:** The in-camera sharpness/edge-enhancement level (0-16). Higher values increase contrast at edges, which can help the detection algorithm distinguish the animal from the background.
*   **`ev`** (box only): Brightness compensation of the box camera's auto-exposure (`EV_BOX`), from -2 to +2 in steps of 0.5. `0` leaves the brightness to the camera; each +1 doubles the light the auto-exposure aims for (a brighter image) and each -1 halves it (darker, for example to avoid burnt highlights or reflections). It cannot brighten the image any more once the exposure time is at its maximum (the frame duration: 33 ms at 30 fps) and the gain at the maximum of the camera: then more light is needed.

Below these controls, the `BOX ADJUSTMENTS` panel shows what the box camera reports for its frames, updated every second: `exposure` (the exposure time chosen by its auto-exposure), `gain` (the analogue gain) and `lens` (the lens position, in dioptres, which should follow `lens_position`; `-` if the camera has no focus motor). If `exposure` is at the frame duration and `gain` at 16, the box needs more light: `ev` cannot brighten the image any more.

The exposure of the corridor camera is not set by hand: the system adjusts it (see [Corridor Exposure Control](#corridor-exposure-control)). Instead of controls, the `CORRIDOR ADJUSTMENTS` panel shows its current values, updated every second:

*   **`exposure`:** The exposure time, in ms.
*   **`gain`:** The analogue gain.
*   **`background`:** The background brightness of the corridor areas (the median of the four areas) and the target, as `measured / target`.
*   **`detection PAUSED`**, in red, while the detection is paused because the exposure is settling.

### Corridor Exposure Control

With a camera's own auto-exposure, the brightness of the image depends on everything in view: a big black mouse makes the camera brighten the image a little, and switching on a room light changes it for a few seconds. As the detection compares the pixels with fixed thresholds, these changes would alter what counts as an animal. So the corridor camera's exposure is manual, and the system adjusts it to keep the image stable:

*   **The background stays at a target brightness**, on a 0–255 scale: `CORRIDOR_TARGET_BLACK` (140 by default) for dark animals on a light background, or `CORRIDOR_TARGET_WHITE` (60 by default) for light animals on a dark background (`SETTINGS` → `CORRIDOR SETTINGS`, below `DETECTION_COLOR`). Only the one matching `DETECTION_COLOR` is used, and only that one is shown in `SETTINGS`. The black target keeps the background light, for contrast with the animal, but far enough from 255 to see how much too bright it is and to keep reflections from saturating; the white one does the same on the dark side. Every frame, each area measures the median brightness of its pixels that are not an animal: the detection mask, widened by a few pixels, is left out, so animals do not affect it. Once per second, the exposure is corrected towards the target, in small steps, and only if the background is more than 4% away from it. The camera applies a new exposure almost a second later (its queue of frames), so after each change the system waits until the frames show it applied (their metadata tells the exposure each one was taken with) before measuring again: measuring frames still taken with the previous exposure would correct the same error twice, and the brightness would go up and down for a while. If almost every pixel is detected as an animal (the image is far too dark for the thresholds, for example with thresholds calibrated for a different image), the background is estimated without the mask instead.
*   **The exposure time does the work, at a gain of 3.** A gain of 3 adds little noise and keeps the exposure times short (a running animal looks less blurred). Only when the exposure time reaches its maximum (the frame duration: about 100 ms at the default 10 fps) does the analogue gain go up, up to the maximum of the camera (16 for the Camera Module 3); and only when it reaches its minimum (a very bright image) does the gain go down. Above 10 ms the exposure time is a multiple of 10 ms, so room lights powered from the mains do not flicker in the image; the gain, a little above 3, does the fine adjustment between steps. If, with the exposure time and the gain both at their maximum, the background stays more than 15% below the target for a whole minute, an error is logged once ("Corridor too dark"): more light is needed. Reaching the maximum and staying close to the target is not an error. The same applies to "Corridor too bright", at the minimum exposure and gain.
*   **Sudden light changes.** When all the areas change at once (in less than 0.5 s, in the same direction and by a similar proportion), the light has changed; an animal changes one or two areas only. The exposure jumps to compensate the change, and the detection pauses until the image settles (at least 1 s, at most 5 s). While paused, the corridor areas count as neither empty nor valid, so no animal is let in and door 2 does not close. These events are logged ("Light change detected in the corridor", and "Corridor detection resumed" when the image has settled). The day/night changes pause the detection in the same way, but they are expected, so those pauses are not logged; only if the image does not settle in 5 s is an error logged.
*   **Day and night.** The exposure learned for the day lights and for the night lights is kept, and each one is used when its period starts (with the same short pause).

The current exposure time, gain and background brightness are shown in the `CORRIDOR ADJUSTMENTS` panel (see above), and the corridor video CSVs have extra columns: the background of each area (`bg1` to `bg4`), `exposure_us`, `gain` and `light_event` (`change` when a light change is detected, `pause` while the detection is paused).

```{admonition} Thresholds
:class: warning
As the background is always kept at the same brightness, the day and night thresholds of the corridor areas stay valid once calibrated. Recalibrate them if you change the target, or after updating from a version in which the corridor camera used its own auto-exposure (the image does not have the same brightness). Day and night still need their own thresholds: under IR light a black mouse looks grey.
```
