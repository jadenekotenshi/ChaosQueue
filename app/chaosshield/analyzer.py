"""Deterministic photosensitivity analysis over a stream of decoded frames.

Input: RGB frames (uint8, GRID_H*2 x GRID_W*2 x 3, i.e. 180x320) with presentation
timestamps in seconds. Every decoded frame must be fed; nothing is skipped.

Pipeline per frame
  * luminance two ways: BT.1702 model (BT.1886-style 2.4 gamma, 200 cd/m2 peak)
    and WCAG relative luminance (sRGB transfer); chromaticity for saturated red
  * 2x2-average down to a 90x160 cell grid; each cell tracks its own opposing
    luminance / red changes (hysteresis swing tracker)
  * changes are counted per cell in a rolling window measured on frame PTS
    (so variable frame rate is handled by time, not frame count)
  * cells at/over the flash count are tested for spatial extent with a sliding
    window sized as a 10 degree field (reference geometry from WCAG)
  * separately, stripe-pattern detection on the full 180x320 luminance plane

Approximations (also listed in docs/chaosshield/KNOWN_LIMITATIONS.md):
  * spatial averaging into cells means sub-cell flashing regions are diluted
  * red transitions use an anchor-state detector, not a full pair-matching
  * patterns use extrema counting with a measurement tolerance
Nothing here is a certified implementation of any standard.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from . import standards as S
from .standards import Profile

FRAME_H, FRAME_W = 180, 320
GRID_H, GRID_W = FRAME_H // 2, FRAME_W // 2          # 90 x 160 cells
MERGE_GAP_S = 0.5
PATTERN_AMP_TOL = 0.5     # HEURISTIC: count a stripe swing at >= 50% of the contrast criterion
D65_UV = (0.1978, 0.4683)

_C = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
_v = np.arange(256, dtype=np.float32) / 255.0
LUT_BT = _v ** 2.4
LUT_SRGB = np.where(_v <= 0.04045, _v / 12.92, ((_v + 0.055) / 1.055) ** 2.4).astype(np.float32)
LUT_BT.setflags(write=False)
LUT_SRGB.setflags(write=False)


class AnalysisError(Exception):
    """Analysis cannot be trusted (bad input); caller must fail closed."""


# --------------------------------------------------------------------------- trackers
class SwingTracker:
    """Per-cell detector of opposing changes of at least `thr` (hysteresis)."""

    def __init__(self, thr: float, dark_limit: float):
        self.thr, self.dark = thr, dark_limit
        self.ref = self.ext = self.dir = None

    def update(self, x: np.ndarray) -> np.ndarray:
        if self.ref is None:
            self.ref, self.ext = x.copy(), x.copy()
            self.dir = np.zeros(x.shape, np.int8)
            return np.zeros(x.shape, bool)
        d, ref, ext, thr = self.dir, self.ref, self.ext, self.thr
        z, r, f = d == 0, d == 1, d == -1
        reg = np.zeros(x.shape, bool)
        if z.any():
            up = z & (x - ref >= thr)
            dn = z & (ref - x >= thr)
            reg |= (up & (ref < self.dark)) | (dn & (x < self.dark))
            d[up], d[dn] = 1, -1
            m = up | dn
            ext[m] = x[m]
        if r.any():
            grow = r & (x > ext)
            ext[grow] = x[grow]
            rev = r & ~grow & (ext - x >= thr)
            reg |= rev & (x < self.dark)
            d[rev] = -1
            ref[rev] = ext[rev]
            ext[rev] = x[rev]
        if f.any():
            low = f & (x < ext)
            ext[low] = x[low]
            rev = f & ~low & (x - ext >= thr)
            reg |= rev & (ext < self.dark)
            d[rev] = 1
            ref[rev] = ext[rev]
            ext[rev] = x[rev]
        return reg


class RedTracker:
    """Saturated-red transitions (WCAG definition) with an anchor-state detector."""

    def __init__(self, ratio: float, duv: float, min_y: float):
        self.ratio, self.duv, self.min_y = ratio, duv, min_y
        self.a_red = self.a_u = self.a_v = None

    def update(self, R, G, B, Y) -> np.ndarray:
        s = R + G + B
        is_red = (s > 0) & (R >= self.ratio * s) & (Y >= self.min_y)
        X = 0.4124564 * R + 0.3575761 * G + 0.1804375 * B
        Yc = 0.2126729 * R + 0.7151522 * G + 0.0721750 * B
        Z = 0.0193339 * R + 0.1191920 * G + 0.9503041 * B
        den = X + 15 * Yc + 3 * Z
        ok = den > 1e-9
        safe = np.where(ok, den, 1.0)
        u = np.where(ok, 4 * X / safe, D65_UV[0])
        v = np.where(ok, 9 * Yc / safe, D65_UV[1])
        if self.a_red is None:
            self.a_red, self.a_u, self.a_v = is_red.copy(), u.copy(), v.copy()
            return np.zeros(is_red.shape, bool)
        change = (is_red != self.a_red) & (np.hypot(u - self.a_u, v - self.a_v) > self.duv)
        self.a_red[change], self.a_u[change], self.a_v[change] = is_red[change], u[change], v[change]
        return change


class ChangeWindow:
    """Last K change timestamps per cell; counts those inside the rolling window."""

    def __init__(self, n: int, k: int, window_s: float):
        self.k, self.window = k, window_s
        self.times = np.full((n, k), -1e12)
        self.last_idx = np.full(n, -10 ** 9, dtype=np.int64)

    def record(self, mask: np.ndarray, t: float, frame_idx: int) -> bool:
        idx = np.flatnonzero(mask)
        if idx.size == 0:
            return False
        back_to_back = bool(np.any(frame_idx - self.last_idx[idx] <= 2))
        self.times[idx, :-1] = self.times[idx, 1:]
        self.times[idx, -1] = t
        self.last_idx[idx] = frame_idx
        return back_to_back

    def counts(self, t: float) -> np.ndarray:
        # half-open window (t-1s, t]; 1 microsecond tolerance so a change exactly one
        # second earlier is outside it despite float rounding
        return (self.times > t - self.window + 1e-6).sum(axis=1)


def _box_max(mask: np.ndarray, wy: int, wx: int) -> int:
    S_ = np.zeros((mask.shape[0] + 1, mask.shape[1] + 1), np.int32)
    S_[1:, 1:] = mask.astype(np.int32).cumsum(0).cumsum(1)
    box = S_[wy:, wx:] - S_[:-wy, wx:] - S_[wy:, :-wx] + S_[:-wy, :-wx]
    return int(box.max())


# --------------------------------------------------------------------------- events
@dataclass
class _Event:
    category: str
    severity: str            # hazard | caution
    start: float
    end: float
    frames: int = 1
    tags: set = field(default_factory=set)
    measured: dict = field(default_factory=dict)
    metric: set = field(default_factory=set)


class _Events:
    def __init__(self):
        self.open: dict = {}
        self.done: list[_Event] = []

    def hit(self, category, severity, t, tags=(), metric=None, **measured):
        key = (category, severity)
        e = self.open.get(key)
        if e is not None and t - e.end > MERGE_GAP_S:
            self.done.append(e)
            e = None
        if e is None:
            e = self.open[key] = _Event(category, severity, t, t)
        else:
            e.end, e.frames = t, e.frames + 1
        e.tags.update(tags)
        if metric:
            e.metric.add(metric)
        for k, v in measured.items():
            e.measured[k] = max(e.measured.get(k, 0), v)

    def finish(self):
        self.done.extend(self.open.values())
        self.open = {}
        return self.done


# --------------------------------------------------------------------------- analyzer
class Analyzer:
    def __init__(self, profile: Profile):
        self.p = profile
        n = GRID_H * GRID_W
        self.n = n
        self.bt = SwingTracker(S.BT1702_DIFF_CDM2 * profile.diff_scale, S.BT1702_DARK_LIMIT_CDM2)
        self.wc = SwingTracker(S.WCAG_REL_DIFF * profile.diff_scale, S.WCAG_DARK_LIMIT)
        self.red = RedTracker(profile.red_ratio, profile.red_duv, profile.red_min_luminance)
        k = max(profile.changes_trigger, 8)
        self.win = {m: ChangeWindow(n, k, profile.window_s) for m in ("bt1702", "wcag", "red")}
        self.wy = max(1, round(GRID_H * profile.field_frac_y))
        self.wx = max(1, round(GRID_W * profile.field_frac_x))
        self.need_cells = profile.area_fraction * self.wy * self.wx
        self.ev = _Events()
        self.ext_active_last = None
        self.ext_start = None
        self.ext_events: list[_Event] = []
        self.prev = deque()
        self.frames = 0
        self.last_t = None
        self.first_t = None
        self.dts: list[float] = []
        self.pat_events = _Events()

    # -- helpers
    def _area(self, flagged: np.ndarray):
        total = int(flagged.sum())
        if total == 0:
            return 0, 0.0, 0.0
        best = _box_max(flagged.reshape(GRID_H, GRID_W), self.wy, self.wx)
        return best, best / (self.wy * self.wx), total / self.n

    def feed(self, frame: np.ndarray, t: float) -> None:
        if frame.shape != (FRAME_H, FRAME_W, 3) or frame.dtype != np.uint8:
            raise AnalysisError(f"unexpected frame shape/dtype {frame.shape} {frame.dtype}")
        if not math.isfinite(t):
            raise AnalysisError("non-finite timestamp")
        if self.last_t is not None:
            if t < self.last_t - 1e-9:
                raise AnalysisError("timestamps go backwards (unsupported timing)")
            self.dts.append(t - self.last_t)
        else:
            self.first_t = t
        self.last_t = t
        idx = self.frames
        self.frames += 1
        p = self.p

        lin_bt = LUT_BT[frame]
        lin_s = LUT_SRGB[frame]
        y_bt = (lin_bt @ _C) * np.float32(S.BT1702_SDR_PEAK_CDM2)       # cd/m2, full res
        y_w = lin_s @ _C

        def cells(a):
            return a.reshape(GRID_H, 2, GRID_W, 2).mean(axis=(1, 3)).reshape(-1)

        yb, yw = cells(y_bt), cells(y_w)
        R, G, B = (cells(lin_s[:, :, i]) for i in range(3))

        back = {}
        back["bt1702"] = self.win["bt1702"].record(self.bt.update(yb), t, idx)
        back["wcag"] = self.win["wcag"].record(self.wc.update(yw), t, idx)
        back["red"] = self.win["red"].record(self.red.update(R, G, B, yw), t, idx)

        any_ext = False
        for metric, w in self.win.items():
            cnt = w.counts(t)
            peak = int(cnt.max())
            if peak < min(p.near_trigger, 4):
                continue
            viol = cnt >= p.changes_trigger
            near = cnt >= p.near_trigger
            cat = "red_flash" if metric == "red" else "general_flash"
            tags = {"alternating_frames"} if back[metric] else set()
            if peak >= 8:
                tags.add("strobe")
            for mask, sev, label in ((viol, "hazard", None), (near & ~viol, "caution", "near_threshold")):
                if not mask.any():
                    continue
                best, frac_field, frac_screen = self._area(mask)
                if best > self.need_cells:
                    tg = set(tags)
                    tg.add("large_area_flash" if frac_screen > S.BT1702_SCREEN_AREA_FRACTION
                           else "localized_flash")
                    self.ev.hit(label or cat, sev, t, tg, metric,
                                max_changes_in_window=peak,
                                max_flash_area_fraction_of_field=round(frac_field, 4),
                                max_flash_area_fraction_of_screen=round(frac_screen, 4))
            # extended-sequence tracking: two or more flashes/s over a field-sized area
            m2 = cnt >= 4
            if m2.any() and self._area(m2)[0] > self.need_cells:
                any_ext = True
        self._extended(any_ext, t)

        self._patterns(y_bt, t)

    def _extended(self, active: bool, t: float):
        if active:
            if self.ext_active_last is None or t - self.ext_active_last > MERGE_GAP_S:
                self.ext_start = t
            self.ext_active_last = t
            if t - self.ext_start > S.EXTENDED_SEQUENCE_S:
                self.ev.hit("extended_flash_sequence", "caution", t, metric="duration",
                            sequence_seconds=round(t - self.ext_start, 2))

    # -- patterns
    def _stripes(self, plane: np.ndarray, thr: float, need: int):
        """Count stripe swings per line of `plane` (lines are rows). Returns
        per-line (patterned bool, extent min, extent max)."""
        ls = (plane[:, :-2] + 2 * plane[:, 1:-1] + plane[:, 2:]) / 4.0
        d = np.diff(ls, axis=1)
        s = np.sign(d).astype(np.int8)
        pos = np.where(s != 0, np.arange(s.shape[1])[None, :], 0)
        np.maximum.accumulate(pos, axis=1, out=pos)
        s = np.take_along_axis(s, pos, axis=1)
        flips = (s[:, :-1] != s[:, 1:]) & (s[:, :-1] != 0) & (s[:, 1:] != 0)
        ext = np.zeros(ls.shape, bool)
        ext[:, 1:-1] = flips
        ext[:, 0] = ext[:, -1] = True          # line ends bound the first/last stripe
        rows, cols = np.nonzero(ext)
        lines = plane.shape[0]
        patterned = np.zeros(lines, bool)
        lo = np.full(lines, 10 ** 6)
        hi = np.zeros(lines, int)
        if rows.size >= 2:
            vals = ls[rows, cols]
            same = rows[:-1] == rows[1:]
            amp = np.abs(vals[1:] - vals[:-1])
            ok = same & (amp >= thr * PATTERN_AMP_TOL)
            ii = np.flatnonzero(ok)
            if ii.size:
                counts = np.bincount(rows[ii], minlength=lines)
                np.minimum.at(lo, rows[ii], cols[ii])
                np.maximum.at(hi, rows[ii], cols[ii + 1])
                patterned = counts >= need
        return patterned, lo, hi

    def _patterns(self, y_bt: np.ndarray, t: float):
        p = self.p
        thr = S.BT1702_DIFF_CDM2 * p.pattern_contrast_scale
        need = 2 * p.pattern_pairs + 1
        ph, lo_h, hi_h = self._stripes(y_bt, thr, need)
        pv, lo_v, hi_v = self._stripes(np.ascontiguousarray(y_bt.T), thr, need)
        a_h = float(np.sum((hi_h - lo_h + 1)[ph]) / (FRAME_H * FRAME_W)) if ph.any() else 0.0
        a_v = float(np.sum((hi_v - lo_v + 1)[pv]) / (FRAME_H * FRAME_W)) if pv.any() else 0.0
        area = max(a_h, a_v)
        # keep a short history for "is the pattern changing" comparisons
        ref = None
        while self.prev and t - self.prev[0][0] > 0.35:
            self.prev.popleft()
        for tt, yy in self.prev:
            if t - tt >= 0.1:
                ref = yy
        self.prev.append((t, y_bt))
        if area <= min(p.pattern_stationary, p.pattern_changing):
            return
        changing = False
        if ref is not None:
            m = np.zeros(y_bt.shape, bool)
            if a_h >= a_v:
                for r in np.flatnonzero(ph):
                    m[r, lo_h[r]:hi_h[r] + 2] = True
            else:
                for c in np.flatnonzero(pv):
                    m[lo_v[c]:hi_v[c] + 2, c] = True
            if m.any():
                changing = float(np.abs(y_bt - ref)[m].mean()) >= thr * PATTERN_AMP_TOL
        limit = p.pattern_changing if changing else p.pattern_stationary
        if area > limit:
            self.pat_events.hit("pattern", "hazard", t, {"changing" if changing else "stationary"},
                                "stripes", max_pattern_area_fraction_of_screen=round(area, 4))

    # -- results
    def finish(self) -> dict:
        events = []
        for e in self.ev.finish():
            events.append(e)
        for e in self.pat_events.finish():
            if e.end - e.start + (self.frame_dt() if e.frames else 0) >= self.p.pattern_min_duration_s:
                events.append(e)
        events.sort(key=lambda e: (e.start, e.category))
        dt = self.frame_dt()
        out = []
        for e in events:
            out.append({
                "category": e.category, "severity": e.severity,
                "start_s": round(e.start, 3), "end_s": round(e.end + dt, 3),
                "tags": sorted(e.tags), "metrics": sorted(e.metric),
                "measured": e.measured,
                "criteria": S.CRITERIA_TEXT.get(e.category, ""),
                "formal": (e.category != "near_threshold") if self.p.id == "standard" else None,
            })
        return {
            "frames_analyzed": self.frames,
            "first_pts_s": self.first_t, "last_pts_s": self.last_t,
            "median_frame_interval_s": dt,
            "events": out,
        }

    def frame_dt(self) -> float:
        return float(np.median(self.dts)) if self.dts else 0.0


class Screener:
    """Runs the selected profile and, for non-formal profiles, the formal STANDARD
    criteria on the same frames so every event can be labelled formal / heuristic."""

    def __init__(self, profile: Profile):
        self.profile = profile
        self.primary = Analyzer(profile)
        self.shadow = Analyzer(S.STANDARD) if profile.id != "standard" else None

    def feed(self, frame, t):
        self.primary.feed(frame, t)
        if self.shadow is not None:
            self.shadow.feed(frame, t)

    def finish(self) -> dict:
        res = self.primary.finish()
        if self.shadow is None:
            res["formal_events"] = [e for e in res["events"] if e["formal"]]
            return res
        formal = [e for e in self.shadow.finish()["events"] if e["severity"] == "hazard"]
        for e in res["events"]:
            e["formal"] = e["severity"] == "hazard" and any(
                f["category"] == e["category"] and f["start_s"] < e["end_s"] and e["start_s"] < f["end_s"]
                for f in formal)
        res["formal_events"] = formal
        return res
