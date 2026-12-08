"""Tests for village/scripts/corridor_exposure.py (the exposure control of the
corridor camera), with a simulated camera instead of a real one."""

from collections import deque

import numpy as np
import pytest

from village.scripts.corridor_exposure import (
    BASE_GAIN,
    FLICKER_PERIOD_US,
    LIMIT_REPORT_S,
    PAUSE_MAX_S,
    AreaMeasure,
    ExposureControl,
    ExposureLimits,
    LightChangeDetector,
    dilate,
    measure_area,
    split_exposure,
)

# as the corridor camera at 10 fps: up to the frame duration, gain up to 16
LIMITS = ExposureLimits(min_us=100, max_us=100000, min_gain=1.0, max_gain=16.0)
FPS = 10
# frames until the camera applies a new exposure, as measured on a real
# corridor camera at 10 fps (its queue of buffers plus the sensor delay)
LATENCY = 9


class FakeCorridor:
    """4 areas whose background brightness depends on the light of each area
    and on the exposure, not linearly (the real gamma is unknown to the
    control: 2.0 here, the control assumes 2.2)."""

    def __init__(self, lights: list[float]) -> None:
        self.lights = list(lights)
        # exposures sent and not applied yet, oldest first
        self.pipeline: deque[float] | None = None

    def backgrounds(self, total: float) -> list[float]:
        return [min(255.0, light * (total / 10000) ** 0.5) for light in self.lights]

    def measures(self, total: float) -> list[AreaMeasure]:
        return [
            AreaMeasure(b, min(255.0, b * 1.05), 1.0 if b >= 250 else 0.0)
            for b in self.backgrounds(total)
        ]


def frame(control: ExposureControl, corridor: FakeCorridor, t: float) -> float:
    """Feeds one frame, from a camera that applies a new exposure LATENCY
    frames later and reports in the metadata the one each frame was taken
    with, as a real one does. Returns the time of the next frame."""
    sent = control.exposure_us * control.gain
    if corridor.pipeline is None:
        corridor.pipeline = deque([sent] * LATENCY)
    corridor.pipeline.append(sent)
    applied = corridor.pipeline.popleft()
    t += 1 / FPS
    control.update(corridor.measures(applied), t, applied)
    return t


def run(
    control: ExposureControl, corridor: FakeCorridor, seconds: float, t0: float = 0.0
) -> float:
    """Feeds `seconds` of frames (see frame()). Returns the time reached."""
    t = t0
    for _ in range(int(round(seconds * FPS))):
        t = frame(control, corridor, t)
    return t


def level(control: ExposureControl, corridor: FakeCorridor) -> float:
    return float(np.median(corridor.backgrounds(control.total)))


# ── split_exposure ─────────────────────────────────────────────────────────


def test_split_exposure_works_with_the_exposure_time_at_the_base_gain():
    assert split_exposure(BASE_GAIN * 5000, LIMITS) == (5000, BASE_GAIN)
    # above 10 ms, multiples of 10 ms, the gain a little above the base
    exposure, gain = split_exposure(BASE_GAIN * 25000, LIMITS)
    assert exposure == 20000 and gain == pytest.approx(BASE_GAIN * 1.25)
    assert exposure % FLICKER_PERIOD_US == 0


def test_split_exposure_raises_the_gain_only_at_the_maximum_exposure():
    assert split_exposure(BASE_GAIN * 100000, LIMITS) == (100000, BASE_GAIN)
    exposure, gain = split_exposure(1000000, LIMITS)
    assert exposure == 100000 and gain == pytest.approx(10.0)
    assert split_exposure(10**9, LIMITS) == (100000, 16.0)


def test_split_exposure_lowers_the_gain_only_at_the_minimum_exposure():
    exposure, gain = split_exposure(150, LIMITS)
    assert exposure == 100 and gain == pytest.approx(1.5)
    assert split_exposure(10, LIMITS) == (100, 1.0)


# ── measure_area ───────────────────────────────────────────────────────────


def test_measure_area_leaves_the_mouse_and_its_margin_out():
    roi = np.full((50, 100), 160, np.uint8)
    roi[20:30, 40:60] = 20  # a black mouse
    roi[17:20, 40:60] = 90  # its shadow, just outside the mask
    mask = np.zeros_like(roi)
    mask[20:30, 40:60] = 255
    measure = measure_area(roi, mask, dark_subjects=True)
    assert measure.background == 160
    assert measure.percentile == 160
    assert measure.saturated == 0


def test_measure_area_without_enough_background():
    roi = np.full((20, 20), 30, np.uint8)
    mask = np.full_like(roi, 255)
    measure = measure_area(roi, mask, dark_subjects=True)
    assert measure.background is None


def test_measure_area_percentile_for_white_mice_and_saturation():
    roi = np.full((50, 100), 252, np.uint8)
    roi[0:10, :] = 40
    measure = measure_area(roi, None, dark_subjects=False)
    assert measure.percentile == 40
    assert measure.saturated == pytest.approx(0.8)


# ── LightChangeDetector ────────────────────────────────────────────────────


def feed(detector: LightChangeDetector, frames: list[list[float]]) -> list:
    return [detector.update(frame) for frame in frames]


def test_a_light_change_in_all_areas_is_detected_once():
    detector = LightChangeDetector(window_frames=5)
    frames = [[150, 140, 160, 155]] * 6 + [[240, 225, 255, 250]] * 6
    results = feed(detector, frames)
    changes = [r for r in results if r is not None]
    assert len(changes) == 1
    assert changes[0] == pytest.approx(1.6, abs=0.03)


def test_one_or_two_mice_are_not_a_light_change():
    detector = LightChangeDetector(window_frames=5)
    one = [[150, 150, 150, 150]] * 6 + [[150, 60, 150, 150]] * 6
    two = [[150, 150, 150, 150]] * 6 + [[60, 60, 150, 150]] * 6
    assert all(r is None for r in feed(detector, one))
    detector.reset()
    assert all(r is None for r in feed(detector, two))


def test_opposite_or_uneven_changes_are_not_a_light_change():
    detector = LightChangeDetector(window_frames=5)
    opposite = [[150, 150, 150, 150]] * 6 + [[200, 200, 200, 100]] * 6
    assert all(r is None for r in feed(detector, opposite))
    detector.reset()
    uneven = [[100, 100, 100, 100]] * 6 + [[130, 200, 260, 130]] * 6
    assert all(r is None for r in feed(detector, uneven))


def test_three_of_four_areas_are_enough():
    detector = LightChangeDetector(window_frames=5)
    frames = [[150, 150, 150, 150]] * 6 + [[90, 90, 90, 150]] * 6
    changes = [r for r in feed(detector, frames) if r is not None]
    assert changes == [pytest.approx(0.6)]


# ── ExposureControl: slow loop ─────────────────────────────────────────────


def test_slow_loop_reaches_the_target_without_oscillating():
    corridor = FakeCorridor([100, 110, 120, 130])
    control = ExposureControl(150, LIMITS, 5000, 1.0, FPS)
    totals = []
    t = 0.0
    for _ in range(20):
        t = run(control, corridor, 1, t)
        totals.append(control.total)
    assert level(control, corridor) == pytest.approx(150, rel=0.05)
    # monotonic approach, no overshoot back and forth
    steps = np.sign(np.diff(totals))
    assert not ((steps[:-1] > 0) & (steps[1:] < 0)).any()


def test_slow_loop_does_nothing_within_the_deadband():
    corridor = FakeCorridor([150, 150, 150, 150])
    control = ExposureControl(152, LIMITS, 10000, 1.0, FPS)
    run(control, corridor, 5)
    assert control.total == 10000


def test_a_dark_image_detected_as_all_mouse_still_gets_brighter():
    """The image is so dark for the thresholds that every pixel of every area
    is detected as a mouse (no background at all): the control must use the
    unmasked percentiles instead of getting stuck."""
    lights = [40, 45, 50, 55]

    def all_mouse(total: float) -> list[AreaMeasure]:
        backgrounds = FakeCorridor(lights).backgrounds(total)
        # below the threshold (100): all mouse, no background measured
        return [AreaMeasure(b if b >= 100 else None, b, 0.0) for b in backgrounds]

    control = ExposureControl(150, LIMITS, 10000, 1.0, FPS)
    control.start_pause(0.0)  # as at startup
    t = 0.0
    for _ in range(40 * FPS):
        t += 1 / FPS
        control.update(all_mouse(control.total), t)
    assert float(np.median(FakeCorridor(lights).backgrounds(control.total))) == (
        pytest.approx(150, rel=0.1)
    )


def test_saturation_lowers_the_exposure_at_once():
    corridor = FakeCorridor([300, 300, 300, 300])
    control = ExposureControl(150, LIMITS, 10000, 1.0, FPS)
    assert control.update(corridor.measures(control.total), 0.1)
    assert control.total == pytest.approx(7000)


def test_too_dark_is_reported_once_after_a_minute_at_the_maximum():
    corridor = FakeCorridor([5, 5, 5, 5])
    control = ExposureControl(150, LIMITS, 10000, 1.0, FPS)
    t = run(control, corridor, 60)  # it reaches the maximum in less than 50 s
    assert control.total == LIMITS.max_total
    assert control.events() == []  # not a minute there yet
    t = run(control, corridor, 60, t)
    assert control.events() == ["too_dark"]
    run(control, corridor, 60, t)
    assert control.events() == []


def test_close_to_the_target_at_the_maximum_is_not_too_dark():
    # at the maximum the background is 10% below the target: good enough
    max_level = 150 * 0.9
    light = max_level / (LIMITS.max_total / 10000) ** 0.5
    corridor = FakeCorridor([light] * 4)
    control = ExposureControl(150, LIMITS, 10000, 1.0, FPS)
    run(control, corridor, 2 * LIMIT_REPORT_S)
    assert control.total == LIMITS.max_total
    assert control.events() == []


def test_too_dark_is_not_reported_if_the_light_comes_back_in_time():
    corridor = FakeCorridor([5, 5, 5, 5])
    control = ExposureControl(150, LIMITS, 10000, 1.0, FPS)
    t = run(control, corridor, 80)
    assert control.total == LIMITS.max_total
    corridor.lights = [12, 12, 12, 12]  # brighter: at the target at the maximum
    t = run(control, corridor, 30, t)
    corridor.lights = [5, 5, 5, 5]
    t = run(control, corridor, 40, t)
    assert control.events() == []  # never a whole minute too dark in a row


# ── ExposureControl: light changes and pauses ──────────────────────────────


def test_a_light_change_is_compensated_and_the_pause_ends():
    corridor = FakeCorridor([100, 110, 120, 130])
    control = ExposureControl(150, LIMITS, 5000, 1.0, FPS)
    t = run(control, corridor, 20)
    assert not control.paused
    before = level(control, corridor)

    corridor.lights = [light * 1.8 for light in corridor.lights]  # room light on
    control.light_change(level(control, corridor) / before, t)
    assert control.paused
    for _ in range(int(PAUSE_MAX_S * FPS)):
        t = run(control, corridor, 0.1, t)
        if not control.paused:
            break
    assert not control.paused
    assert control.events() == ["pause_end"]
    assert level(control, corridor) == pytest.approx(150, rel=0.15)


def test_a_pause_ends_after_the_maximum_anyway():
    control = ExposureControl(150, LIMITS, 10000, 1.0, FPS)
    control.start_pause(0.0)
    measures = [AreaMeasure(None, 2, 0.0)] * 4  # far too dark, it never settles
    t = 0.0
    while control.paused and t < 2 * PAUSE_MAX_S:
        t += 1 / FPS
        control.update(measures, t)
    assert not control.paused
    assert t == pytest.approx(PAUSE_MAX_S, abs=0.2)
    assert control.events() == ["pause_timeout"]


def test_dilate_widens_the_mask_in_every_direction():
    mask = np.zeros((9, 9), bool)
    mask[4, 4] = True
    widened = dilate(mask, 2)
    assert widened.sum() == 25
    assert widened[2:7, 2:7].all()
    assert dilate(mask, 0) is mask


def test_a_new_period_with_reflections_converges_without_oscillating():
    """Night to day: the day control starts paused, from an exposure 3 times
    too long, and day light has bright reflections (the unmasked percentile
    is saturated). It must come down smoothly, measuring with the mask."""

    class Reflective(FakeCorridor):
        def measures(self, total: float) -> list[AreaMeasure]:
            return [
                AreaMeasure(min(255.0, b), min(255.0, b * 1.8), 0.0)
                for b in self.backgrounds(total)
            ]

    corridor = Reflective([100, 110, 120, 130])
    right = ExposureControl(150, LIMITS, 5000, 1.0, FPS)
    run(right, corridor, 30)
    control = ExposureControl(150, LIMITS, right.total * 3, 1.0, FPS)
    control.start_pause(0.0)
    corridor.pipeline = None  # a camera already at the new exposure
    totals = []
    t = 0.0
    while control.paused:
        t = frame(control, corridor, t)
        totals.append(control.total)
    assert control.events() == ["pause_end"]
    assert min(totals) > 0.5 * right.total  # no plunge
    changes = np.sign(np.diff(totals))
    changes = changes[changes != 0]
    assert (np.diff(changes) != 0).sum() <= 1  # at most one change of direction
    assert level(control, corridor) == pytest.approx(150, rel=0.15)


def test_after_light_changes_the_pause_ends_in_time_and_nothing_oscillates():
    """With the latency of a real camera: a step decided on frames still
    taken with the previous exposure would correct the same error twice."""
    for factor in (1.8, 0.5, 0.22, 3.0):
        corridor = FakeCorridor([100, 110, 120, 130])
        control = ExposureControl(150, LIMITS, 5000, 1.0, FPS)
        t = run(control, corridor, 60)
        before = level(control, corridor)
        corridor.lights = [light * factor for light in corridor.lights]
        control.light_change(level(control, corridor) / before, t)
        totals = []
        while control.paused:
            t = frame(control, corridor, t)
            totals.append(control.total)
        assert control.events() == ["pause_end"], factor
        for _ in range(30 * FPS):
            t = frame(control, corridor, t)
            totals.append(control.total)
        changes = np.sign(np.diff(totals))
        changes = changes[changes != 0]
        assert (np.diff(changes) != 0).sum() <= 1, factor  # no back and forth
        assert level(control, corridor) == pytest.approx(150, rel=0.05), factor


def test_no_step_until_the_camera_applies_the_previous_one():
    corridor = FakeCorridor([50, 50, 50, 50])  # too dark
    control = ExposureControl(150, LIMITS, 10000, 1.0, FPS)
    old = control.exposure_us * control.gain
    t = 0.0
    for _ in range(FPS):
        t += 1 / FPS
        control.update(corridor.measures(old), t, old)
    stepped = control.total
    assert stepped > old
    # the camera keeps reporting the old exposure: no new step meanwhile
    for _ in range(int(1.5 * FPS)):
        t += 1 / FPS
        control.update(corridor.measures(old), t, old)
    assert control.total == stepped
    # until APPLY_TIMEOUT_S, in case it never reports it exactly
    for _ in range(2 * FPS):
        t += 1 / FPS
        control.update(corridor.measures(old), t, old)
    assert control.total > stepped


def test_the_relation_learned_before_is_used_without_background():
    control = ExposureControl(150, LIMITS, 10000, 1.0, FPS, k=1.5)
    measures = [AreaMeasure(None, 150, 0.0)] * 4  # 150 / 1.5 = 100: too dark
    for i in range(FPS):
        control.update(measures, i / FPS)
    assert control.total > 10000


def test_the_jump_after_a_light_change_is_limited():
    control = ExposureControl(150, LIMITS, 20000, 1.0, FPS)
    control.light_change(10.0, 0.0)
    assert control.total == pytest.approx(5000)
