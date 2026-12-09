"""Brightness statistics of an area of a grayscale frame, for the light
inspector (light_inspector.py).

Everything is computed from the 256-level histogram of the area, so it costs
the same whatever the size of the area. The area is split in two groups of
pixels (dark / bright) with Otsu's method, and three numbers tell how
separate the two groups are:

- Ashman's D: distance between the means of the two groups, relative to their
  spread. Above 2, two clearly separate populations.
- Otsu's eta: share of the variance explained by the split (0 to 1).
- Valley depth: how deep the valley of the smoothed histogram is between the
  peaks of the two groups (0 = no valley, 1 = empty valley). A background
  with a gradient split in two halves gives a high D but no valley; a dark
  mouse on a light floor gives a valley.

And the heterogeneity of the area, 1 - dark / bright, of the medians (and of
the means): a uniform empty area splits in two similar halves (heterogeneity
near 0), a dark object on a light floor gives a high heterogeneity, whatever
the lighting.

Pure numpy, no OpenCV, so it can be unit tested.
"""

from dataclasses import dataclass

import numpy as np

LEVELS = 256
# width (in grey levels) of the moving average that smooths the histogram
# before looking for its peaks and valley
SMOOTH_LEVELS = 9


@dataclass
class GroupStats:
    """One group of pixels (all of them, or one side of the split)."""

    count: int
    fraction: float  # of the pixels of the area
    mean: float
    median: float
    sd: float
    minimum: int
    maximum: int


@dataclass
class Split:
    """The split of the area in two groups with Otsu's method."""

    threshold: int  # dark group: <= threshold, bright group: > threshold
    dark: GroupStats
    bright: GroupStats
    ashman_d: float
    eta: float
    valley_depth: float
    heterogeneity: float  # 1 - dark median / bright median
    mean_heterogeneity: float  # 1 - dark mean / bright mean


@dataclass
class AreaStats:
    histogram: np.ndarray  # pixels per grey level (256)
    all: GroupStats
    percentiles: dict[int, int]  # 1, 5, 10, 50, 90, 95, 99 -> grey level
    split: Split | None  # None if the area has a single grey level


PERCENTILES = (1, 5, 10, 50, 90, 95, 99)


def histogram(roi: np.ndarray) -> np.ndarray:
    """Pixels per grey level of a uint8 image."""
    return np.bincount(roi.ravel(), minlength=LEVELS)[:LEVELS].astype(np.int64)


def percentile(hist: np.ndarray, p: float) -> int:
    """Lowest grey level with at least p % of the pixels at or below it."""
    cumulative = np.cumsum(hist)
    total = cumulative[-1]
    if total == 0:
        return 0
    return int(np.searchsorted(cumulative, total * p / 100.0))


def group_stats(hist: np.ndarray, total: int) -> GroupStats:
    """Statistics of the pixels counted in `hist` (a histogram, or a part of
    one with the rest set to 0)."""
    count = int(hist.sum())
    if count == 0:
        return GroupStats(0, 0.0, float("nan"), float("nan"), float("nan"), 0, 0)
    levels = np.arange(LEVELS)
    mean = float((levels * hist).sum() / count)
    variance = float((((levels - mean) ** 2) * hist).sum() / count)
    present = np.flatnonzero(hist)
    return GroupStats(
        count=count,
        fraction=count / total if total else 0.0,
        mean=mean,
        median=float(percentile(hist, 50)),
        sd=variance**0.5,
        minimum=int(present[0]),
        maximum=int(present[-1]),
    )


def otsu_threshold(hist: np.ndarray) -> tuple[int, float] | None:
    """Otsu's threshold of a histogram and its eta (between-group variance /
    total variance). None if all the pixels have the same grey level."""
    total = hist.sum()
    if total == 0 or np.count_nonzero(hist) < 2:
        return None
    p = hist / total
    levels = np.arange(LEVELS)
    omega = np.cumsum(p)  # share of pixels at or below each level
    mu = np.cumsum(p * levels)  # their summed mean
    mu_total = mu[-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        between = (mu_total * omega - mu) ** 2 / (omega * (1.0 - omega))
    between = np.nan_to_num(between, nan=0.0, posinf=0.0, neginf=0.0)
    threshold = int(np.argmax(between))
    variance_total = float((p * (levels - mu_total) ** 2).sum())
    eta = float(between[threshold] / variance_total) if variance_total > 0 else 0.0
    return threshold, eta


def smooth(hist: np.ndarray, width: int = SMOOTH_LEVELS) -> np.ndarray:
    """Moving average of a histogram."""
    kernel = np.ones(width) / width
    return np.convolve(hist.astype(float), kernel, mode="same")


def valley_depth(hist: np.ndarray, threshold: int) -> float:
    """Depth of the valley of the smoothed histogram between the peak of the
    dark group (<= threshold) and the peak of the bright group: 1 - valley /
    the lower of the two peaks. 0 = no valley, 1 = empty valley."""
    smoothed = smooth(hist)
    dark_peak = int(np.argmax(smoothed[: threshold + 1]))
    bright_peak = threshold + 1 + int(np.argmax(smoothed[threshold + 1 :]))
    lower_peak = min(smoothed[dark_peak], smoothed[bright_peak])
    if lower_peak <= 0:
        return 0.0
    valley = float(smoothed[dark_peak : bright_peak + 1].min())
    return max(0.0, 1.0 - valley / lower_peak)


def ashman_d(dark: GroupStats, bright: GroupStats) -> float:
    """Ashman's D: separation of two groups, |mean1 - mean2| relative to
    their spread. Above 2, clearly separate."""
    spread = ((dark.sd**2 + bright.sd**2) / 2.0) ** 0.5
    if spread == 0:
        return float("inf")
    return abs(bright.mean - dark.mean) / spread


def area_stats(roi: np.ndarray) -> AreaStats:
    """All the statistics of an area (a uint8 grayscale image)."""
    hist = histogram(roi)
    total = int(hist.sum())
    stats = AreaStats(
        histogram=hist,
        all=group_stats(hist, total),
        percentiles={p: percentile(hist, p) for p in PERCENTILES},
        split=None,
    )
    otsu = otsu_threshold(hist)
    if otsu is None:
        return stats
    threshold, eta = otsu
    dark_hist = hist.copy()
    dark_hist[threshold + 1 :] = 0
    bright_hist = hist.copy()
    bright_hist[: threshold + 1] = 0
    dark = group_stats(dark_hist, total)
    bright = group_stats(bright_hist, total)
    stats.split = Split(
        threshold=threshold,
        dark=dark,
        bright=bright,
        ashman_d=ashman_d(dark, bright),
        eta=eta,
        valley_depth=valley_depth(hist, threshold),
        heterogeneity=1.0 - dark.median / max(bright.median, 1.0),
        mean_heterogeneity=1.0 - dark.mean / max(bright.mean, 1.0),
    )
    return stats


def otsu_split(hist: np.ndarray) -> tuple[int | None, float, float, float]:
    """What the camera detection needs from an area, from its histogram:
    Otsu's threshold (None if all the pixels have the same grey level), the
    heterogeneity, 1 - median of the dark group / median of the bright group
    (0.0 if there is nothing to split), and the medians of the dark and the
    bright group (both the median of the area if there is nothing to split)."""
    otsu = otsu_threshold(hist)
    if otsu is None:
        median = float(percentile(hist, 50))
        return None, 0.0, median, median
    threshold = otsu[0]
    dark = hist.copy()
    dark[threshold + 1 :] = 0
    bright = hist.copy()
    bright[: threshold + 1] = 0
    dark_median = percentile(dark, 50)
    bright_median = percentile(bright, 50)
    return (
        threshold,
        1.0 - dark_median / max(bright_median, 1),
        float(dark_median),
        float(bright_median),
    )
