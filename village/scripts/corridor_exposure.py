"""Exposure control of the corridor camera.

With the camera's own auto exposure, the brightness of the image depends on
everything in view (a big black mouse makes the camera brighten the image),
so the detection thresholds do not always mean the same. With this control
the exposure is manual and is driven so that the background of the corridor
areas (the pixels that are not a mouse) stays at a target brightness
(CORRIDOR_TARGET_BLACK or CORRIDOR_TARGET_WHITE, depending on
DETECTION_COLOR).

- measure_area(): per area, the median of the pixels that are not a mouse
  (the detection mask, widened a few pixels) and an unmasked percentile that
  a mouse barely moves (p90 for black mice, p10 for white mice), used when
  no background is left (an image far too dark for the thresholds, where
  every pixel looks like a mouse).
- LightChangeDetector: when all the areas change together, in the same
  direction and by a similar proportion, within CHANGE_WINDOW_S, the light
  has changed (a mouse changes one or two areas only).
- ExposureControl: a slow loop (one step per second, with a deadband and
  limited steps) and, after a light change, a jump plus a fast loop while
  the detection is paused. The camera applies a new exposure almost a second
  later (about 9 frames at 10 fps), so after each change the frames are not
  used until their metadata shows it applied: deciding on frames still taken
  with the previous exposure would correct the same error twice and
  oscillate.
- split_exposure(): at a moderate BASE_GAIN, the exposure time does the
  work (in multiples of 10 ms above 10 ms, so mains-powered room lights do
  not flicker); only when it reaches its maximum does the gain go up, and
  only when it reaches its minimum does the gain go down.

Pure numpy logic, no camera: Camera (village/devices/camera.py) feeds it
every frame and applies the exposure it asks for.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

import numpy as np

# The gain used while the exposure time can do the work: low enough to add
# little noise, high enough to keep the exposure times (and the blur of a
# running mouse) short.
BASE_GAIN = 3.0

# Room lights powered from the 50 Hz mains flicker at 100 Hz: exposures that
# are multiples of 10 ms integrate whole periods, so they do not flicker.
FLICKER_PERIOD_US = 10000

# The image is not linear with the exposure: a pixel value changes roughly as
# exposure ** (1 / GAMMA). The loops use it to turn a brightness ratio into
# an exposure ratio; their own steps correct what it gets wrong.
GAMMA = 2.2

# A new exposure reaches the frames some frames later (the queue of buffers
# of the camera plus the delay of the sensor: about 9 frames at 10 fps).
# After each change the frames are not used until their metadata shows it
# applied (exposure time x gain within APPLIED_TOLERANCE of what was sent),
# or until APPLY_TIMEOUT_S anyway, in case the camera never reports it
# exactly.
APPLIED_TOLERANCE = 0.03
APPLY_TIMEOUT_S = 2.0

# Slow loop: one step per second of frames taken with the current exposure,
# nothing within DEADBAND of the target, and SLOW_FRACTION of the error
# corrected per step, limited to SLOW_STEP.
DEADBAND = 0.04
SLOW_FRACTION = 0.7
SLOW_STEP = (0.8, 1.25)

# Background pixels at SATURATION_LEVEL or above: if more than
# SATURATION_FRACTION of them, the exposure goes down by SATURATION_STEP
# without waiting for the slow loop.
SATURATION_LEVEL = 250
SATURATION_FRACTION = 0.05
SATURATION_STEP = 0.7

# Pixels around the mouse mask also left out of the background (edges, shadow)
MASK_MARGIN_PX = 5
# An area counts only if at least this fraction of its pixels is background
MIN_BACKGROUND_FRACTION = 0.3
# The slow loop needs at least this many areas with background
MIN_VALID_AREAS = 2

# Light change: at least CHANGE_MIN_AREAS areas (all of them if there are
# fewer) change more than CHANGE_THRESHOLD within CHANGE_WINDOW_S, in the same
# direction, with ratios within CHANGE_SPREAD of their median.
CHANGE_WINDOW_S = 0.5
CHANGE_THRESHOLD = 0.25
CHANGE_SPREAD = 0.15
CHANGE_MIN_AREAS = 3
# Percentile values under this are too dark for a ratio to mean anything
CHANGE_MIN_LEVEL = 5.0

# Pause after a light change: a fast step every FAST_STEP_FRAMES frames taken
# with the previous step applied, FAST_FRACTION of the error per step,
# limited to FAST_STEP (and the jump that starts it to JUMP_STEP). It ends
# after PAUSE_MIN_S once the background is within PAUSE_TOLERANCE of the
# target in two checks in a row, or after PAUSE_MAX_S anyway.
FAST_STEP_FRAMES = 2
FAST_FRACTION = 0.8
FAST_STEP = (0.25, 4.0)
JUMP_STEP = (0.25, 4.0)
PAUSE_MIN_S = 1.0
PAUSE_MAX_S = 5.0
PAUSE_TOLERANCE = 0.15
# "Too dark" / "too bright": at the maximum (minimum) exposure and gain, the
# background stays more than LIMIT_TOLERANCE below (above) the target for
# LIMIT_REPORT_S. Close to the target at the limit is good enough, not an
# error.
LIMIT_TOLERANCE = 0.15
LIMIT_REPORT_S = 60.0
# Smoothing of the percentile/background relation used during a pause
K_SMOOTHING = 0.05


@dataclass
class ExposureLimits:
    """Exposure time (µs) and analogue gain limits."""

    min_us: int
    max_us: int
    min_gain: float
    max_gain: float

    @property
    def min_total(self) -> float:
        return self.min_us * self.min_gain

    @property
    def max_total(self) -> float:
        return self.max_us * self.max_gain


@dataclass
class AreaMeasure:
    """What one area says about the light in a frame.

    Attributes:
        background (float | None): Median of the pixels that are not a mouse,
            None if there are too few of them.
        percentile (float): Unmasked p90 (black mice) or p10 (white mice).
        saturated (float): Fraction of the background pixels at
            SATURATION_LEVEL or above.
    """

    background: float | None
    percentile: float
    saturated: float


def measure_area(
    roi: np.ndarray,
    mask: np.ndarray | None,
    dark_subjects: bool,
    margin: int = MASK_MARGIN_PX,
) -> AreaMeasure:
    """Measures one area of a grayscale frame.

    Args:
        roi (np.ndarray): The area of the grayscale frame.
        mask (np.ndarray | None): The detection mask of the area (non-zero
            where a mouse is detected), or None.
        dark_subjects (bool): True when the animals are darker than the
            background (DETECTION_COLOR = BLACK).
        margin (int): Pixels around the mask also left out.

    Returns:
        AreaMeasure: The measures of the area.
    """
    percentile = float(np.percentile(roi, 90 if dark_subjects else 10))
    if mask is not None and mask.shape == roi.shape:
        mouse = dilate(mask != 0, margin)
        background = roi[~mouse]
    else:
        background = roi.ravel()
    if background.size == 0 or background.size < MIN_BACKGROUND_FRACTION * roi.size:
        return AreaMeasure(None, percentile, 0.0)
    saturated = np.count_nonzero(background >= SATURATION_LEVEL) / background.size
    return AreaMeasure(float(np.median(background)), percentile, float(saturated))


def dilate(mask: np.ndarray, margin: int) -> np.ndarray:
    """Widens a boolean mask by `margin` pixels in every direction (a square
    neighbourhood, done as a horizontal and a vertical pass).

    Args:
        mask (np.ndarray): 2D boolean mask.
        margin (int): Pixels to widen.

    Returns:
        np.ndarray: The widened mask.
    """
    if margin <= 0 or not mask.any():
        return mask
    out = mask.copy()
    for axis in (0, 1):
        widened = out.copy()
        size = out.shape[axis]
        for shift in range(1, min(margin, size - 1) + 1):
            if axis == 0:
                widened[shift:, :] |= out[:-shift, :]
                widened[:-shift, :] |= out[shift:, :]
            else:
                widened[:, shift:] |= out[:, :-shift]
                widened[:, :-shift] |= out[:, shift:]
        out = widened
    return out


def split_exposure(total: float, limits: ExposureLimits) -> tuple[int, float]:
    """Splits a total exposure (exposure time in µs × analogue gain) into
    exposure time and gain. At BASE_GAIN, the exposure time does the work;
    once it is at its maximum the gain goes up, and once it is at its
    minimum the gain goes down. Above FLICKER_PERIOD_US (and below its
    maximum) the exposure time is a multiple of it, and the gain, a little
    above BASE_GAIN, does the fine adjustment.

    Args:
        total (float): Exposure time (µs) × analogue gain.
        limits (ExposureLimits): The limits.

    Returns:
        tuple[int, float]: Exposure time (µs) and analogue gain.
    """
    total = min(max(total, limits.min_total), limits.max_total)
    base_gain = min(max(BASE_GAIN, limits.min_gain), limits.max_gain)
    exposure = min(max(total / base_gain, limits.min_us), limits.max_us)
    if FLICKER_PERIOD_US <= exposure < limits.max_us:
        exposure = FLICKER_PERIOD_US * math.floor(exposure / FLICKER_PERIOD_US)
    gain = min(max(total / exposure, limits.min_gain), limits.max_gain)
    return int(exposure), gain


class LightChangeDetector:
    """Detects a sudden change of light: all the areas change together."""

    def __init__(
        self,
        window_frames: int,
        threshold: float = CHANGE_THRESHOLD,
        spread: float = CHANGE_SPREAD,
        min_areas: int = CHANGE_MIN_AREAS,
    ) -> None:
        """
        Args:
            window_frames (int): Frames between the two compared frames.
            threshold (float): Minimum relative change of each area.
            spread (float): Maximum distance of the ratios to their median.
            min_areas (int): Areas that must change (all if fewer).
        """
        self.threshold = threshold
        self.spread = spread
        self.min_areas = min_areas
        self.history: deque[list[float]] = deque(maxlen=max(1, window_frames) + 1)

    def reset(self) -> None:
        """Forgets the past frames (after a pause or an exposure jump)."""
        self.history.clear()

    def update(self, percentiles: list[float]) -> float | None:
        """Feeds the percentiles of the areas in one frame.

        Args:
            percentiles (list[float]): One value per area (measure_area).

        Returns:
            float | None: The brightness ratio (new / old) if the light
            changed, else None.
        """
        if self.history and len(self.history[-1]) != len(percentiles):
            self.history.clear()
        self.history.append(list(percentiles))
        if len(self.history) < self.history.maxlen:  # type: ignore[operator]
            return None
        old, new = self.history[0], self.history[-1]
        ratios = [n / o for o, n in zip(old, new, strict=True) if o >= CHANGE_MIN_LEVEL]
        needed = min(self.min_areas, len(percentiles))
        if needed < 2 or len(ratios) < needed:
            return None
        up = [r for r in ratios if r > 1 + self.threshold]
        down = [r for r in ratios if r < 1 - self.threshold]
        for group, other in ((up, down), (down, up)):
            if len(group) < needed or other:
                continue
            median = float(np.median(group))
            if all(abs(r / median - 1) <= self.spread for r in group):
                self.history.clear()
                return median
        return None


class ExposureControl:
    """Keeps the background of the corridor areas at a target brightness.

    Feed it every frame with update(), with the exposure time x gain the
    frame was taken with (from its metadata); when it returns True, apply
    exposure_us and gain to the camera. events() gives what happened
    (pause ended, limits reached...) for the log.
    """

    def __init__(
        self,
        target: float,
        limits: ExposureLimits,
        exposure_us: float,
        gain: float,
        fps: float,
        k: float | None = None,
    ) -> None:
        """
        Args:
            target (float): Target brightness of the background (0-255).
            limits (ExposureLimits): Exposure time and gain limits.
            exposure_us (float): Starting exposure time (µs).
            gain (float): Starting analogue gain.
            fps (float): Frames per second of the camera.
            k (float | None): The percentile / background relation learned
                before under the same lights, if known.
        """
        self.target = float(target)
        self.limits = limits
        self.fps = max(1, round(fps))
        self.total = self._clamp(exposure_us * gain)
        # percentile / background, to estimate the background without the
        # mask when no background is left (it depends on the lights: day
        # light has bright reflections that IR light has not)
        self.k: float | None = k
        self.paused_since: float | None = None
        self._levels: list[float] = []
        self._frames = 0
        self._cooldown = 0
        self._pause_good = 0
        self._pause_frames = 0
        self._limit = ""  # "too_dark" / "too_bright" / "" right now
        self._limit_since = 0.0
        self._limit_reported = False
        self._events: list[str] = []
        # the exposure time x gain last sent, and whether the frames still
        # come with the one before (see APPLIED_TOLERANCE)
        self._sent: float | None = None
        self._waiting = False
        self._wait_frames = 0

    # ── values ──────────────────────────────────────────────────────────────

    @property
    def exposure_us(self) -> int:
        return split_exposure(self.total, self.limits)[0]

    @property
    def gain(self) -> float:
        return split_exposure(self.total, self.limits)[1]

    @property
    def paused(self) -> bool:
        return self.paused_since is not None

    def set_limits(self, limits: ExposureLimits) -> None:
        self.limits = limits
        self.total = self._clamp(self.total)

    def events(self) -> list[str]:
        """Returns and forgets what happened since the last call:
        "pause_end", "pause_timeout", "too_dark", "too_bright"."""
        events, self._events = self._events, []
        return events

    # ── pauses ──────────────────────────────────────────────────────────────

    def start_pause(self, now: float) -> None:
        """Pauses the detection until the exposure settles (light change,
        day/night change)."""
        self.paused_since = now
        self._pause_good = 0
        self._pause_frames = 0
        self._levels = []
        self._frames = 0

    def light_change(self, ratio: float, now: float) -> None:
        """A light change of `ratio` (new / old brightness) was detected:
        jumps the exposure to compensate it and pauses the detection."""
        if ratio > 0:
            factor = min(max(ratio**-GAMMA, JUMP_STEP[0]), JUMP_STEP[1])
            self.total = self._clamp(self.total * factor)
        self.start_pause(now)

    # ── frames ──────────────────────────────────────────────────────────────

    def update(
        self, measures: list[AreaMeasure], now: float, applied: float | None = None
    ) -> bool:
        """Feeds the measures of one frame.

        Args:
            measures (list[AreaMeasure]): One per area.
            now (float): Monotonic time.
            applied (float | None): Exposure time (µs) x gain the frame was
                taken with, from its metadata. None if unknown: the frame is
                then taken as having the last exposure sent.

        Returns:
            bool: True if the exposure changed and must be applied.
        """
        if self._waiting_for(applied):
            # taken with an exposure that is not the current one: no use
            if self.paused:
                self._pause_timed_out(now)
            return False

        backgrounds = [m.background for m in measures if m.background is not None]
        level = (
            float(np.median(backgrounds))
            if len(backgrounds) >= MIN_VALID_AREAS
            else None
        )
        percentile = (
            float(np.median([m.percentile for m in measures])) if measures else None
        )
        if self.paused:
            return self._update_paused(level, percentile, now)

        if level is not None and percentile is not None and level > 0:
            k = percentile / level
            self.k = (
                k if self.k is None else (1 - K_SMOOTHING) * self.k + K_SMOOTHING * k
            )

        if self._cooldown > 0:
            self._cooldown -= 1
        else:
            saturated = [m.saturated for m in measures if m.background is not None]
            if saturated and float(np.mean(saturated)) > SATURATION_FRACTION:
                self._levels = []
                self._frames = 0
                return self._step(SATURATION_STEP, FAST_STEP_FRAMES)

        if level is None:
            level = self._unmasked_level(percentile)
        if level is not None:
            self._levels.append(level)
            self._check_limits(level, now)
        self._frames += 1
        if self._frames < self.fps:
            return False
        levels, self._levels, self._frames = self._levels, [], 0
        if len(levels) < self.fps / 2:
            return False  # nothing measured in this second
        ratio = self.target / float(np.median(levels))
        if abs(ratio - 1) <= DEADBAND:
            return False
        factor = min(max(ratio ** (GAMMA * SLOW_FRACTION), SLOW_STEP[0]), SLOW_STEP[1])
        return self._step(factor, 0)

    def _update_paused(
        self, level: float | None, percentile: float | None, now: float
    ) -> bool:
        assert self.paused_since is not None
        elapsed = now - self.paused_since
        if self._pause_timed_out(now):
            return False
        self._pause_frames += 1
        if self._pause_frames % FAST_STEP_FRAMES != 0:
            return False
        # The background with the mask when there is some: too bright, nothing
        # looks like a mouse and it is the median of the whole areas. Without
        # background (far too dark, everything looks like a mouse), the
        # unmasked percentile, not saturated then.
        measured = level if level is not None else self._unmasked_level(percentile)
        if measured is None or measured <= 0:
            return False
        ratio = self.target / measured
        if abs(ratio - 1) <= PAUSE_TOLERANCE:
            self._pause_good += 1
        else:
            self._pause_good = 0
        if elapsed >= PAUSE_MIN_S and self._pause_good >= 2:
            self.paused_since = None
            self._events.append("pause_end")
            return False
        if abs(ratio - 1) <= DEADBAND:
            return False
        factor = min(max(ratio ** (GAMMA * FAST_FRACTION), FAST_STEP[0]), FAST_STEP[1])
        return self._step(factor, 0)

    def _pause_timed_out(self, now: float) -> bool:
        """Ends the pause if it has lasted PAUSE_MAX_S."""
        assert self.paused_since is not None
        if now - self.paused_since < PAUSE_MAX_S:
            return False
        self.paused_since = None
        self._events.append("pause_timeout")
        return True

    def _waiting_for(self, applied: float | None) -> bool:
        """True while the frames come with an exposure older than the last
        one sent. A new exposure sent starts a new wait, and the frames
        counted for the next step start again after it."""
        sent = self.exposure_us * self.gain
        if self._sent is None or not math.isclose(sent, self._sent):
            self._sent = sent
            self._waiting = True
            self._wait_frames = 0
            self._pause_frames = 0
            self._levels = []
            self._frames = 0
        if not self._waiting:
            return False
        if (
            applied is None
            or abs(applied / sent - 1) <= APPLIED_TOLERANCE
            or self._wait_frames >= APPLY_TIMEOUT_S * self.fps
        ):
            self._waiting = False
            return False
        self._wait_frames += 1
        return True

    def _unmasked_level(self, percentile: float | None) -> float | None:
        """The background estimated from the unmasked percentile, through
        its usual relation to the background (k), or the percentile itself
        before k is known. Used when almost every pixel is detected as a
        mouse, which means the image is far too dark (or too bright for white
        mice) for the thresholds, not that four areas are full of mice."""
        if percentile is None:
            return None
        return percentile / self.k if self.k else percentile

    def _check_limits(self, level: float, now: float) -> None:
        """Reports "too_dark" ("too_bright") once when, at the maximum
        (minimum) exposure and gain, the background stays more than
        LIMIT_TOLERANCE below (above) the target for LIMIT_REPORT_S. It can
        report again after it gets out of that situation."""
        at_max = math.isclose(self.total, self.limits.max_total)
        at_min = math.isclose(self.total, self.limits.min_total)
        if at_max and level < self.target * (1 - LIMIT_TOLERANCE):
            limit = "too_dark"
        elif at_min and level > self.target * (1 + LIMIT_TOLERANCE):
            limit = "too_bright"
        else:
            limit = ""
        if limit != self._limit:
            self._limit = limit
            self._limit_since = now
            self._limit_reported = False
        elif (
            limit
            and not self._limit_reported
            and now - self._limit_since >= LIMIT_REPORT_S
        ):
            self._events.append(limit)
            self._limit_reported = True

    def _step(self, factor: float, cooldown: int) -> bool:
        new_total = self._clamp(self.total * factor)
        self._cooldown = cooldown
        if math.isclose(new_total, self.total):
            return False
        self.total = new_total
        return True

    def _clamp(self, total: float) -> float:
        return min(max(total, self.limits.min_total), self.limits.max_total)
