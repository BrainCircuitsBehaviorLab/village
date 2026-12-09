## Animal Detection & Tracking

An automated animal detection algorithm operates continuously on both the corridor camera and the operant box camera. In every frame, the pixels of each detection area are split into two groups, dark and bright, with Otsu's method, which finds the grey level that best separates them. The group of the animal's color (the dark one by default, see `DETECTION_COLOR` below) is taken as an animal only if it is clearly darker than the rest of the area (see [Contrast](#contrast)); otherwise the whole area is background. By counting the pixels of the animal, the system determines whether a specific area is empty, contains one animal, or holds multiple animals.

There are no thresholds to tune and no exposure settings: both cameras use their automatic exposure, and the split follows the light in every frame, during the day, at night with IR, and when a light is turned on or off.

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

The system classifies the occupancy of each area based on two pixel limits:
*   **`empty_limit`:** An area is empty while its number of detected pixels is below this value, and occupied once it reaches it (20 by default).
*   **`subject_limit`:** The maximum number of pixels of a single animal. Exceeding this limit flags the area as potentially containing multiple subjects.

To check the detection, allow an animal into the corridor and enable the `VIEW_DETECTION` overlay, which highlights the detected pixels in real time:

![Detection](/_static/detection.webp)


To calibrate the two limits (`empty_limit` and `subject_limit`), review the following empirical example:


![Mice positions](/_static/mice_positions.webp)

In this scenario, a single animal typically occupies between 1,800 and 2,800 pixels depending on its posture, whereas two overlapping mice occupy between 2,600 and 3,600 pixels. Setting the `subject_limit` to approximately 2,500 pixels establishes a safe operational margin, though there may be cases where a single animal is not allowed to enter if it stretches fully.

Even with conservative limits, two animals can be misdetected as a single subject if they align perfectly by stacking on top of each other. To minimize such errors, the gating algorithm mandates that all camera conditions remain stable for at least **500 ms** following an RFID detection, as it is highly improbable for two animals to maintain such static, perfect alignment for that duration.


```{admonition} Calibration Best Practices
:class: warning
* **Never set `empty_limit` to zero:** Always maintain a small tolerance margin (20 pixels by default; raise it if the empty corridor shows some noise). With `empty_limit` at zero no area can ever be empty, so the system would lock, preventing animals from entering the operant box.
* **Be conservative with `subject_limit`:** It is critical to prevent a double-entry (two animals sneaking into the operant box together). Set this limit tightly. If a single animal stretches out fully and temporarily exceeds the limit, it will simply be denied entry and can retry later.
```

---

### Contrast

Below its position controls, every area of the `DETECTION SETTINGS` tab shows its live values in two lines:

*   **`bright` and `dark`:** the medians (grey levels 0-255) of the bright and of the dark group of Otsu's split.
*   **`contrast`:** (bright - dark) / bright, the Weber contrast of the dark group against the bright one. It has nothing to do with the contrast of the camera image.
*   **`diff`:** the difference (bright - dark) / 255, between 0 and 1.

The contrast:


*   **An empty area** splits into two similar halves of the floor, so its contrast is close to 0 (typically 0.05-0.15).
*   **An area with a black mouse** has a dark group much darker than the floor, so its contrast is high (typically 0.5-0.8).

Each camera decides with one of two criteria, chosen with the `criterion` toggle of its adjustments panel (see below; `DETECTION_CRITERION_CORRIDOR` / `DETECTION_CRITERION_BOX`):

*   **`CONTRAST`** (default): the dark group (the bright one for white animals) is an animal when the contrast is above `CONTRAST_LIMIT_CORRIDOR` or `CONTRAST_LIMIT_BOX` (0.25 by default, `contrast_limit` control). The contrast does not depend on the exposure: when the light changes, the floor and the animal get brighter or darker together.
*   **`DIFFERENCE`:** the group is an animal when the difference is above `DIFFERENCE_LIMIT_CORRIDOR` or `DIFFERENCE_LIMIT_BOX` (0.15 by default, `diff_limit` control). The difference does depend on the exposure: a darker image gives smaller differences.

The values of an area turn red when it holds an animal.

```{admonition} Installing the lights
:class: tip
Aim for the lowest possible contrast of every empty area, during the day and at night. An area whose floor is unevenly lit (much brighter on one side than on the other) splits into its bright and its dark side, and its contrast rises even when it is empty, closer to the limit. If an empty area gets near the limit, even out the light, make the area smaller, or raise the limit.
```

```{admonition} Too dark / too bright
:class: note
An area cannot tell an animal from the floor when the floor gets too close to the color of the animal:

*   **Black animals:** the floor (the median of the bright group) is below grey level 20. There is not enough light, or the automatic exposure is still adapting after the lights changed (it takes about a second). The label shows `too dark`.
*   **White animals:** the floor (the median of the dark group) is above grey level 235, the image is saturating. The label shows `too bright`.

In the corridor such an area counts as occupied, so the doors wait until the image is good again.
```

```{admonition} Light inspector
:class: tip
To look at the brightness of an area in detail, stop VILLAGE and run `python -m village.scripts.light_inspector --camera 0` on the Raspberry Pi. It shows the camera with manual or automatic exposure, gain and lens position, and, for an area drawn on the image, its histogram, Otsu's split, the contrast and other statistics. It also works on a recorded video (`--video file.mp4`) or a saved frame (`--image file.png`).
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
While a task is running, a customizable function is called on every frame of the box camera. Besides `areaN_is_triggered` and the animal's $(x, y)$ coordinates, it receives `areaN_animals` for every active area: `0`, `1` or `2` (two or more) animals, computed from the area's pixel count and the `empty_limit` and `subject_limit` limits, without tracking (`-1` if the area is `OFF`). This makes it possible to act both when an animal is in an area and when the area is empty (for example, closing a door only when nothing is under it), and to write code that depends on the continuous coordinate stream to log trajectories or trigger position-dependent stimuli. See [Reacting to the Animal's Position](../devices/camera.md#reacting-to-the-animals-position).
```

---

### Camera Adjustments: Lens Position, Sharpness & Detection Criterion

Below the corridor and box detection areas, the `DETECTION SETTINGS` tab also provides a `CORRIDOR ADJUSTMENTS` panel (only shown when `USE_CORRIDOR` is **ON**) and a `BOX ADJUSTMENTS` panel, letting you tune each camera's image quality directly while watching the live preview, without having to go through `SETTINGS`:

```{image} /_static/detection_settings3.webp
:width: 40%
:align: center
```

*   **`lens_position`:** The focus position of the camera lens (0-10). Increase or decrease it while watching the preview until the image is sharp.
*   **`sharpness`:** The in-camera sharpness/edge-enhancement level (0-16). Higher values increase contrast at edges, which can help the detection algorithm distinguish the animal from the background.
*   **`contrast_limit`:** The contrast above which an area holds an animal with the `CONTRAST` criterion (`CONTRAST_LIMIT_CORRIDOR` / `CONTRAST_LIMIT_BOX`, 0.25 by default, see [Contrast](#contrast)).
*   **`diff_limit`:** The difference above which an area holds an animal with the `DIFFERENCE` criterion (`DIFFERENCE_LIMIT_CORRIDOR` / `DIFFERENCE_LIMIT_BOX`, 0.15 by default).
*   **`criterion`:** `CONTRAST` or `DIFFERENCE`, which of the two limits decides (`DETECTION_CRITERION_CORRIDOR` / `DETECTION_CRITERION_BOX`).

Below them, each panel shows what the camera reports for the last frame: its exposure time and analogue gain, both chosen by its automatic exposure. There are no exposure controls: the detection does not depend on the exposure.
