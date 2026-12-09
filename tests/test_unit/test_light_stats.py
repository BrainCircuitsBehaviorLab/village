import numpy as np

from village.scripts.light_stats import (
    area_stats,
    histogram,
    otsu_split,
    otsu_threshold,
    percentile,
)

RNG = np.random.default_rng(0)


def noisy(mean: float, sd: float, size: int) -> np.ndarray:
    return np.clip(RNG.normal(mean, sd, size), 0, 255).astype(np.uint8)


def test_percentiles_and_mean() -> None:
    roi = np.arange(100, dtype=np.uint8).reshape(10, 10)
    stats = area_stats(roi)
    assert stats.all.count == 100
    assert stats.all.mean == 49.5
    assert stats.all.minimum == 0 and stats.all.maximum == 99
    assert stats.percentiles[50] == 49
    assert stats.percentiles[90] == 89
    assert percentile(histogram(roi), 1) == 0


def test_dark_mouse_on_light_floor_is_separated() -> None:
    floor = noisy(150, 8, 19000)
    mouse = noisy(40, 8, 1000)
    stats = area_stats(np.concatenate([floor, mouse]))
    split = stats.split
    assert split is not None
    assert 60 < split.threshold < 120
    assert abs(split.dark.fraction - 0.05) < 0.005
    assert abs(split.dark.mean - 40) < 2
    assert abs(split.bright.mean - 150) < 2
    assert split.ashman_d > 10
    assert split.valley_depth > 0.9
    assert abs(split.heterogeneity - (1 - 40 / 150)) < 0.03
    assert abs(split.mean_heterogeneity - (1 - 40 / 150)) < 0.03


def test_a_uniform_empty_area_has_a_heterogeneity_near_zero() -> None:
    split = area_stats(noisy(150, 8, 20000)).split
    assert split is not None
    assert split.heterogeneity < 0.1
    assert split.mean_heterogeneity < 0.1


def test_a_gradient_gives_a_high_d_but_no_valley() -> None:
    # an empty area with a gradient: grey levels spread evenly from 70 to 160
    floor = np.repeat(np.arange(70, 161, dtype=np.uint8), 200)
    split = area_stats(floor).split
    assert split is not None
    assert split.ashman_d > 3  # D alone would say "two groups"
    assert split.valley_depth < 0.2  # the valley says there is just one


def test_a_single_grey_level_has_no_split() -> None:
    stats = area_stats(np.full((10, 10), 128, dtype=np.uint8))
    assert stats.split is None
    assert otsu_threshold(stats.histogram) is None
    assert stats.all.sd == 0


def test_two_grey_levels_split_between_them() -> None:
    roi = np.array([50] * 30 + [200] * 70, dtype=np.uint8)
    split = area_stats(roi).split
    assert split is not None
    assert 50 <= split.threshold < 200
    assert split.dark.count == 30 and split.bright.count == 70
    assert split.eta == 1.0


def test_otsu_split_gives_the_threshold_the_heterogeneity_and_the_medians() -> None:
    roi = np.concatenate([noisy(150, 8, 19000), noisy(40, 8, 1000)])
    threshold, heterogeneity, dark, bright = otsu_split(histogram(roi))
    assert threshold is not None and 60 < threshold < 120
    assert abs(heterogeneity - (1 - 40 / 150)) < 0.03
    assert abs(dark - 40) < 2
    assert abs(bright - 150) < 2
    threshold, heterogeneity, dark, bright = otsu_split(histogram(noisy(150, 8, 20000)))
    assert heterogeneity < 0.1


def test_otsu_split_of_a_single_grey_level() -> None:
    hist = histogram(np.full(100, 7, dtype=np.uint8))
    assert otsu_split(hist) == (None, 0.0, 7.0, 7.0)
