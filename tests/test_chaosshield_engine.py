"""Engine tests on synthetic frame sequences (no ffmpeg needed).

These check the implementation against the criteria it was written from. They are
NOT a substitute for comparison with a validated professional analyser."""
import numpy as np
import pytest
from app.chaosshield import standards as S
from app.chaosshield.analyzer import FRAME_H, FRAME_W, AnalysisError, Screener

STD, ENH = S.STANDARD, S.ENHANCED


def full(rgb):
    f = np.empty((FRAME_H, FRAME_W, 3), np.uint8); f[:] = rgb; return f


def gray(v):
    return full((v, v, v))


def run(profile, fn, seconds=3.0, fps=30, pts=None):
    sc = Screener(profile)
    n = int(seconds * fps) if pts is None else len(pts)
    for i in range(n):
        t = i / fps if pts is None else pts[i]
        sc.feed(fn(t), t)
    return sc.finish()


def hazards(res, cat=None):
    return [e for e in res["events"] if e["severity"] == "hazard" and (cat is None or e["category"] == cat)]


def cautions(res):
    return [e for e in res["events"] if e["severity"] == "caution"]


def strobe(hz, lo=0, hi=255):
    return lambda t: gray(hi if int(t * 2 * hz) % 2 == 0 else lo)


# ---- general luminance flashes
def test_4hz_full_screen_flash_is_hazard_standard():
    r = run(STD, strobe(4))
    h = hazards(r, "general_flash")
    assert h and h[0]["measured"]["max_changes_in_window"] >= 7
    assert "large_area_flash" in h[0]["tags"] and h[0]["formal"] is True
    assert r["frames_analyzed"] == 90


def test_3hz_is_not_hazard_standard_but_is_in_enhanced():
    assert not hazards(run(STD, strobe(3)))            # 3 flashes/s is allowed by the criteria
    r = run(ENH, strobe(3))
    assert hazards(r, "general_flash")
    assert all(e["formal"] is False for e in hazards(r))   # heuristic-only, labelled as such


def test_2hz_standard_clean_enhanced_caution_or_clean():
    assert not hazards(run(STD, strobe(2))) and not cautions(run(STD, strobe(2)))
    assert not hazards(run(ENH, strobe(2)))


def test_gradual_fade_is_clean():
    r = run(ENH, lambda t: gray(int(255 * (t / 3.0) % 1)), seconds=3.0)
    assert not hazards(r)


def test_darker_image_above_160cdm2_is_exempt():
    lo = int(255 * (168 / 200) ** (1 / 2.4)); r = run(STD, strobe(5, lo=lo, hi=255))
    assert not hazards(r)       # darker >= 160 cd/m2: SDR criterion does not apply


def level(y):   # grey level with BT.1702 luminance y cd/m2
    return int(round(255 * (y / 200) ** (1 / 2.4)))


def test_threshold_boundary_luminance_step():
    lo = level(40)
    under = run(STD, strobe(5, lo=lo, hi=level(40 + 14)))       # ~14 cd/m2 swing
    over = run(STD, strobe(5, lo=lo, hi=level(40 + 28)))        # ~28 cd/m2 swing
    assert not hazards(under)
    assert hazards(over, "general_flash")


# ---- spatial extent
def region(h, w, rgb_on=255, hz=5):
    def fn(t):
        f = gray(0)
        if int(t * 2 * hz) % 2 == 0:
            f[40:40 + h, 60:60 + w] = rgb_on
        return f
    return fn


def test_small_flashing_region_below_area_limit_is_clean_standard():
    assert not hazards(run(STD, region(20, 20)))


def test_large_enough_region_is_localized_hazard():
    r = run(STD, region(60, 60))
    h = hazards(r, "general_flash")
    assert h and "localized_flash" in h[0]["tags"]


def test_enhanced_catches_smaller_region_than_standard():
    fn = region(30, 40)
    assert not hazards(run(STD, fn)) and hazards(run(ENH, fn))


# ---- saturated red
def test_red_green_equal_luminance_flash_is_red_hazard_not_general():
    red, green = (255, 0, 0), (0, 148, 0)          # ~equal relative luminance
    r = run(STD, lambda t: full(red if int(t * 8) % 2 == 0 else green))
    assert hazards(r, "red_flash") and not hazards(r, "general_flash")


def test_slow_red_alternation_clean():
    r = run(STD, lambda t: full((255, 0, 0) if int(t * 4) % 2 == 0 else (0, 148, 0)))
    assert not hazards(r)


def test_dark_noise_is_not_red_flash():
    rng = np.random.default_rng(1)
    r = run(ENH, lambda t: np.clip(rng.integers(0, 3, (FRAME_H, FRAME_W, 3)), 0, 2).astype(np.uint8))
    assert not hazards(r, "red_flash")


# ---- patterns
def stripes(pairs, lo=0, hi=255, vertical=True):
    n = FRAME_W if vertical else FRAME_H
    w = max(1, int(n / (2 * pairs)))
    x = (((np.arange(n) // w) % 2) * (hi - lo) + lo).astype(np.uint8)
    if vertical:
        return np.tile(x[None, :, None], (FRAME_H, 1, 3))
    return np.tile(x[:, None, None], (1, FRAME_W, 3))


def test_stationary_high_contrast_stripes_hazard():
    f = stripes(8)
    r = run(STD, lambda t: f, seconds=1.0)
    assert hazards(r, "pattern") and "stationary" in hazards(r, "pattern")[0]["tags"]


def test_horizontal_stripes_hazard():
    f = stripes(8, vertical=False)
    assert hazards(run(STD, lambda t: f, seconds=1.0), "pattern")


def test_few_stripes_clean_standard_and_low_contrast_clean():
    assert not hazards(run(STD, lambda t: stripes(3), seconds=1.0), "pattern")
    assert not hazards(run(STD, lambda t: stripes(8, lo=100, hi=104), seconds=1.0), "pattern")


def test_enhanced_catches_fewer_stripes():
    f = stripes(4)
    assert not hazards(run(STD, lambda t: f, seconds=1.0), "pattern")
    assert hazards(run(ENH, lambda t: f, seconds=1.0), "pattern")


def test_single_frame_pattern_ignored_by_duration_rule():
    f, g = stripes(8), gray(128)
    r = run(STD, lambda t: f if t < 0.02 else g, seconds=1.0)
    assert not hazards(r, "pattern")


def test_reversing_pattern_is_changing():
    a, b = stripes(8), 255 - stripes(8)
    r = run(STD, lambda t: a if int(t * 10) % 2 == 0 else b, seconds=1.0)
    h = hazards(r, "pattern")
    assert h and "changing" in h[0]["tags"]


# ---- timing
def test_variable_frame_rate_uses_timestamps_not_frame_counts():
    rng = np.random.default_rng(0)
    pts = np.cumsum(rng.uniform(0.01, 0.06, 140))
    r = run(STD, strobe(5), pts=list(pts))
    assert hazards(r, "general_flash")
    # same frames but sampled at 2 flashes/s per timestamps: clean
    pts2 = np.cumsum(rng.uniform(0.01, 0.06, 140))
    assert not hazards(run(STD, strobe(2), pts=list(pts2)))


def test_two_fps_alternating_frames_is_2hz_not_hazard():
    r = run(STD, lambda t: gray(255 if int(round(t * 2)) % 2 == 0 else 0), seconds=4, fps=2)
    assert not hazards(r)


def test_per_frame_alternation_at_60fps_is_strobe_hazard():
    r = run(STD, lambda t: gray(255 if int(round(t * 60)) % 2 == 0 else 0), seconds=1.0, fps=60)
    h = hazards(r, "general_flash")
    assert h and "strobe" in h[0]["tags"] and "alternating_frames" in h[0]["tags"]


def test_extended_sequence_is_caution_only_for_compliant_flashing():
    r = run(STD, strobe(2.5), seconds=7.0)
    assert not hazards(r) and any(e["category"] == "extended_flash_sequence" for e in cautions(r))


def test_non_monotonic_timestamps_rejected():
    sc = Screener(STD); sc.feed(gray(0), 1.0)
    with pytest.raises(AnalysisError):
        sc.feed(gray(0), 0.5)


def test_bad_frame_shape_rejected():
    with pytest.raises(AnalysisError):
        Screener(STD).feed(np.zeros((10, 10, 3), np.uint8), 0.0)


def test_profile_hash_changes_with_settings():
    assert S.STANDARD.settings_hash() != S.ENHANCED.settings_hash()


def test_pattern_pair_count_boundary_standard():
    five = stripes(5)      # 5 pairs: NOT "more than five"
    six = stripes(6)       # 6 pairs
    assert not hazards(run(STD, lambda t: five, seconds=1.0), "pattern")
    assert hazards(run(STD, lambda t: six, seconds=1.0), "pattern")
