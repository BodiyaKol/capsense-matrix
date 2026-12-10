"""Frame processing: baseline, Δ, touch detection, noise, diagnostics.

No graphics here — numpy only, so the logic can be tested on its own.
"""
from collections import deque

import numpy as np

PITCH_MM = 12.0          # strip pitch, mm
CAL_FRAMES = 30          # frames for calibration
ADAPT_ALPHA = 0.01       # baseline adaptation rate when not touched (per frame)
HOLD_FRAMES = 15         # how many frames after a touch to keep the baseline frozen
QUIET_FRAMES = 60        # untouched frames used to estimate noise
POLARITIES = ("abs", "pos", "neg")
POLARITY_NAMES = {"abs": "any change |Δ|",
                  "pos": "increase only (+Δ)",
                  "neg": "decrease only (−Δ)"}


class Processor:
    def __init__(self, nr, nc, cal_frames=CAL_FRAMES):
        self.nr, self.nc = nr, nc
        self.cal_target = cal_frames
        self.threshold = 8.0
        self.threshold_manual = False
        self.polarity = "abs"
        self.freeze_baseline = False      # True while recording measurements
        self.recent_raw = deque(maxlen=30)
        self.quiet = deque(maxlen=QUIET_FRAMES)
        self.B = None
        self.V = np.zeros((nr, nc))
        self.D = np.zeros((nr, nc))
        self.S = np.zeros((nr, nc))
        self.touched = False
        self.touches = []
        self.start_calibration()

    # ---------- calibration ----------
    def start_calibration(self):
        self.calibrating = True
        self.cal_buf = []
        self.quiet.clear()
        self.cal_noise = None
        self.hold = 0

    @property
    def cal_progress(self):
        return len(self.cal_buf), self.cal_target

    def _finish_calibration(self):
        arr = np.array(self.cal_buf)
        self.B = arr.mean(axis=0)
        self.cal_noise = arr.std(axis=0, ddof=1) if len(arr) > 1 else np.zeros_like(self.B)
        self.calibrating = False
        self.cal_buf = []
        if not self.threshold_manual:
            med = float(np.median(self.cal_noise))
            self.threshold = round(max(3.0, 5.0 * med), 1)

    # ---------- main step ----------
    def signal(self, D):
        if self.polarity == "pos":
            return D
        if self.polarity == "neg":
            return -D
        return np.abs(D)

    def process(self, values):
        V = np.asarray(values, dtype=float).reshape(self.nr, self.nc)
        self.V = V
        self.recent_raw.append(V)
        if self.calibrating:
            self.cal_buf.append(V)
            if len(self.cal_buf) >= self.cal_target:
                self._finish_calibration()
            self.D = V - self.B if self.B is not None else np.zeros_like(V)
            self.S = self.signal(self.D)
            self.touches = []
            self.touched = False
            return
        D = V - self.B
        self.D = D
        self.S = self.signal(D)
        # To freeze the baseline we use |Δ| regardless of polarity — that's safer.
        self.touched = bool(np.abs(D).max() > self.threshold)
        if self.touched:
            self.hold = HOLD_FRAMES
        elif self.hold > 0:
            self.hold -= 1
        if not self.touched and self.hold == 0 and not self.freeze_baseline:
            self.B += ADAPT_ALPHA * (V - self.B)
            self.quiet.append(D)
        self.touches = find_touches(self.S, self.threshold)

    @property
    def baseline_adapting(self):
        return (not self.calibrating and not self.touched and self.hold == 0
                and not self.freeze_baseline)

    # ---------- noise and diagnostics ----------
    def noise(self):
        """Standard deviation of untouched Δ for each node."""
        if len(self.quiet) >= 10:
            return np.array(self.quiet).std(axis=0, ddof=1)
        return self.cal_noise

    def diagnostics(self):
        """Returns (stuck_mask, noisy_mask, warnings[list of str])."""
        warnings = []
        stuck = np.zeros((self.nr, self.nc), dtype=bool)
        noisy = np.zeros((self.nr, self.nc), dtype=bool)
        if len(self.recent_raw) >= 5:
            raw = np.array(self.recent_raw)
            low = (raw <= 1).all(axis=0)
            high = (raw >= 1022).all(axis=0)
            stuck = low | high
            if low.all():
                warnings.append("All nodes = 0: no signal (D3 carrier, decoder "
                                "power, pin 19 on GND?)")
            else:
                for r in range(self.nr):
                    if low[r].all():
                        warnings.append(f"Row R{r+1}: all zeros — broken row?")
                for c in range(self.nc):
                    if low[:, c].all():
                        warnings.append(f"Column C{c+1}: all zeros — broken column / A{c}?")
                if high.any():
                    for r, c in zip(*np.nonzero(high)):
                        warnings.append(f"Node R{r+1}·C{c+1} stuck at 1023 — "
                                        "short to +5 V?")
                n_low_single = low.sum()
                if 0 < n_low_single <= 3:
                    for r, c in zip(*np.nonzero(low)):
                        if not low[r].all() and not low[:, c].all():
                            warnings.append(f"Node R{r+1}·C{c+1} stuck at 0")
        nz = self.noise()
        if nz is not None:
            ok = nz[~stuck] if (~stuck).any() else nz.ravel()
            med = float(np.median(ok)) if ok.size else 0.0
            limit = max(4.0 * med, med + 3.0, 2.0)
            noisy = (nz > limit) & ~stuck
            for r, c in zip(*np.nonzero(noisy)):
                warnings.append(f"Node R{r+1}·C{c+1}: noise σ={nz[r, c]:.1f} "
                                f"(median {med:.1f}) — bad contact?")
        return stuck, noisy, warnings


def find_touches(S, thr):
    """Local maxima of S above the threshold + 3×3 centre of mass around each.

    Returns a list of dicts sorted by strength (strongest first).
    r, c — fractional node indices (from 0), x_mm, y_mm — from the centre of node R1·C1.
    """
    nr, nc = S.shape
    pad = np.pad(S, 1, constant_values=-np.inf)
    floor = 0.3 * thr          # small offset so noise doesn't pull the centre
    found = []
    taken = []
    order = np.argsort(-S, axis=None)
    for idx in order:
        r, c = divmod(int(idx), nc)
        v = S[r, c]
        if v <= thr:
            break
        if v < pad[r:r + 3, c:c + 3].max():
            continue
        if any(abs(r - tr) <= 1 and abs(c - tc) <= 1 for tr, tc in taken):
            continue
        taken.append((r, c))
        r0, r1 = max(r - 1, 0), min(r + 2, nr)
        c0, c1 = max(c - 1, 0), min(c + 2, nc)
        w = np.clip(S[r0:r1, c0:c1] - floor, 0, None)
        tot = w.sum()
        if tot <= 0:
            rf, cf = float(r), float(c)
        else:
            rr, cc = np.mgrid[r0:r1, c0:c1]
            rf = float((w * rr).sum() / tot)
            cf = float((w * cc).sum() / tot)
        found.append({"r": rf, "c": cf, "node": (r, c), "peak": float(v),
                      "x_mm": cf * PITCH_MM, "y_mm": rf * PITCH_MM})
    return found


class Tracker:
    """Matches touches across frames to draw trails and lines."""

    def __init__(self, trail_s=1.0, max_jump_mm=30.0, lost_s=0.2, smooth=0.5):
        self.trail_s = trail_s
        self.max_jump = max_jump_mm
        self.lost_s = lost_s
        self.smooth = smooth
        self.tracks = {}       # id -> dict(x, y, t, trail: deque[(t,x,y)], new_points)

    def update(self, touches, t):
        free = set(self.tracks)
        for tc in touches:
            best, best_d = None, self.max_jump
            for tid in free:
                tr = self.tracks[tid]
                if t - tr["t"] > self.lost_s:
                    continue
                d = np.hypot(tr["x"] - tc["x_mm"], tr["y"] - tc["y_mm"])
                if d < best_d:
                    best, best_d = tid, d
            if best is None:
                best = 1                      # smallest free id: 1, 2, ...
                while best in self.tracks:
                    best += 1
                self.tracks[best] = {"x": tc["x_mm"], "y": tc["y_mm"], "t": t,
                                     "trail": deque(), "start": True}
            else:
                free.discard(best)
                tr = self.tracks[best]
                a = self.smooth
                tr["x"] = a * tr["x"] + (1 - a) * tc["x_mm"]
                tr["y"] = a * tr["y"] + (1 - a) * tc["y_mm"]
                tr["t"] = t
                tr["start"] = False
            tr = self.tracks[best]
            tr["trail"].append((t, tr["x"], tr["y"]))
        for tid in list(self.tracks):
            tr = self.tracks[tid]
            while tr["trail"] and t - tr["trail"][0][0] > self.trail_s:
                tr["trail"].popleft()
            if not tr["trail"] and t - tr["t"] > self.lost_s:
                del self.tracks[tid]

    def active(self, t):
        return {tid: tr for tid, tr in self.tracks.items() if t - tr["t"] <= self.lost_s}
