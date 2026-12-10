#!/usr/bin/env python3
"""Visual program for the mutual-capacitance touch matrix.

Usage:
    python touch_viewer.py            # finds the Arduino automatically
    python touch_viewer.py --port COM5
    python touch_viewer.py --fake     # no Arduino, synthetic "finger"
Keys: H — in-window help.
"""
import argparse
import csv
import datetime
import os
import re
import sys
import time
from collections import deque
from pathlib import Path

import numpy as np

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame  # noqa: E402

from processing import (PITCH_MM, POLARITIES, POLARITY_NAMES, Processor,  # noqa: E402
                        Tracker)
from sources import FakeSource, SerialSource, list_ports, serial  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("TOUCH_DATA_DIR", ROOT / "data"))
W, H = 1280, 800

# ---------- colours ----------
BG = (16, 18, 28)
PANEL = (26, 29, 42)
BOARD = (34, 38, 54)
FG = (232, 234, 240)
DIM = (150, 156, 175)
YELLOW = (255, 210, 80)
GREEN = (110, 220, 140)
RED = (255, 95, 85)
ORANGE = (255, 160, 60)
BLUE = (90, 150, 255)
COPPER = (205, 125, 60)
FINGER_COLORS = [(255, 255, 255), (120, 255, 170), (255, 200, 90), (130, 200, 255),
                 (255, 130, 220)]

MAG_STOPS = [(0.0, (30, 33, 48)), (0.25, (75, 35, 120)), (0.5, (175, 55, 115)),
             (0.75, (245, 125, 45)), (1.0, (252, 235, 100))]
NEG_END = (50, 110, 255)
POS_END = (240, 55, 45)
ZERO_C = (38, 42, 58)


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def mag_color(t):
    t = min(max(t, 0.0), 1.0)
    for (t0, c0), (t1, c1) in zip(MAG_STOPS, MAG_STOPS[1:]):
        if t <= t1:
            return lerp(c0, c1, (t - t0) / (t1 - t0))
    return MAG_STOPS[-1][1]


def signed_color(t):
    t = min(max(t, -1.0), 1.0)
    return lerp(ZERO_C, POS_END if t >= 0 else NEG_END, abs(t) ** 0.8)


def luminance(c):
    return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]


def make_font(size, bold=False):
    for name in ("dejavusans", "freesans", "liberationsans", "arial", "segoeui"):
        path = pygame.font.match_font(name, bold=bold)
        if path:
            return pygame.font.Font(path, size)
    return pygame.font.Font(None, int(size * 1.3))


def scan_letter(e):
    """Latin letter of the physical key (also works with non-Latin layouts, e.g. Ukrainian)."""
    sc = getattr(e, "scancode", 0)
    if 4 <= sc <= 29:
        return chr(ord("a") + sc - 4)
    return None


SC_MINUS, SC_EQUALS, SC_LBR, SC_RBR, SC_COMMA, SC_PERIOD = 45, 46, 47, 48, 54, 55
SC_KP_MINUS, SC_KP_PLUS = 86, 87


def port_hint(err):
    s = str(err)
    if "Permission denied" in s or "Errno 13" in s:
        return ("No access to the port. Linux: run  sudo usermod -a -G dialout $USER  "
                "and log in again.")
    if "Access is denied" in s or "PermissionError" in s or "busy" in s.lower():
        return "Port is busy: close the Serial Monitor in the Arduino IDE and other programs."
    if "No such file" in s or "FileNotFoundError" in s or "could not open" in s:
        return "Port disappeared: check the USB cable."
    return "Check the cable and whether the port is open in another program."


# ---------- measurement recording ----------
class Recorder:
    def __init__(self, label, n_frames, nr, nc, info):
        self.label = label
        self.n = n_frames
        self.nr, self.nc = nr, nc
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w\-]+", "_", label).strip("_") or "no_label"
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self.path = DATA_DIR / f"{stamp}_{safe}.csv"
        self.f = open(self.path, "w", newline="", encoding="utf-8-sig")
        self.w = csv.writer(self.f)
        names = [f"R{r+1}C{c+1}" for r in range(nr) for c in range(nc)]
        self.w.writerow(["time_s", "unix_time", "frame_ms", "label", "avg", "delay_us"]
                        + [f"V_{n}" for n in names] + [f"D_{n}" for n in names])
        self.info = info or {}
        self.deltas = []
        self.t0 = None

    def add(self, t, frame_ms, V, D):
        if self.t0 is None:
            self.t0 = t
        self.w.writerow([f"{t - self.t0:.4f}", f"{t:.4f}", frame_ms, self.label,
                         self.info.get("avg", ""), self.info.get("delay_us", "")]
                        + [int(v) for v in V.ravel()] + [f"{d:.3f}" for d in D.ravel()])
        self.deltas.append(D.copy())
        return len(self.deltas) >= self.n

    def finish(self):
        self.f.close()
        n = len(self.deltas)
        if n == 0:
            return {"label": self.label, "n": 0, "path": self.path}
        arr = np.array(self.deltas)
        mean = arr.mean(axis=0)
        r, c = np.unravel_index(int(np.argmax(np.abs(mean))), mean.shape)
        sd = float(arr[:, r, c].std(ddof=1)) if n > 1 else 0.0
        return {"label": self.label, "n": n, "path": self.path, "node": (r, c),
                "mean": float(mean[r, c]), "std": sd, "sem": sd / np.sqrt(n)}


# ---------- application ----------
class App:
    def __init__(self, args):
        self.args = args
        pygame.init()
        try:
            self.screen = pygame.display.set_mode((W, H), pygame.SCALED | pygame.RESIZABLE)
        except pygame.error:
            self.screen = pygame.display.set_mode((W, H))
        pygame.display.set_caption("Touch matrix — mutual capacitance")
        self.f_title = make_font(28, bold=True)
        self.f_big = make_font(20, bold=True)
        self.f = make_font(16)
        self.f_b = make_font(16, bold=True)
        self.f_s = make_font(13)
        self.f_cell = make_font(22, bold=True)
        self.clock = pygame.time.Clock()

        self.source = None
        self.proc = None
        self.tracker = Tracker()
        self.signed = False
        self.draw_mode = False
        self.show_strips = True
        self.help = False
        self.paused = False
        self.canvas = None
        self.stroke_prev = {}
        self.fps_times = deque(maxlen=60)
        self.last_frame_wall = None
        self.last_t = 0.0
        self.selected = None
        self.scale = 10.0
        self.threshold = None          # carried over when Processor is recreated
        self.threshold_manual = False
        self.polarity = "abs"
        self.input_active = False
        self.input_text = ""
        self.input_n = args.frames
        self.recorder = None
        self.record_result = None
        self.messages = deque(maxlen=3)
        self.port_error = None
        self.ports = []
        self.ports_sig = None
        self.next_scan = 0.0
        self.slider_drag = False
        self.slider_rect = pygame.Rect(0, 0, 0, 0)
        self.cell_rects = {}
        self.running = True

        if args.fake:
            self.source = FakeSource(faults=args.fake_faults,
                                     sign=1 if args.fake_sign == "+" else -1)
        elif serial is None:
            self.port_error = "pyserial is not installed: pip install -r requirements.txt"
        elif args.port:
            self.open_port(args.port)
        else:
            self.scan_ports(auto=True)

    # ---------- port ----------
    def scan_ports(self, auto):
        self.ports = list_ports()
        sig = tuple(p[0] for p in self.ports)
        changed = sig != self.ports_sig
        self.ports_sig = sig
        likes = [p for p in self.ports if p[2]]
        if auto and changed and len(likes) == 1:
            self.open_port(likes[0][0])

    def open_port(self, dev):
        try:
            self.source = SerialSource(dev)
            self.port_error = None
            self.msg(f"Connected {dev}. The Arduino is resetting (~2 s)…")
            print(f"[viewer] opened port {dev}")
        except Exception as e:
            self.source = None
            self.port_error = f"{dev}: {e}\n{port_hint(e)}"
            print(f"[viewer] failed to open {dev}: {e}")

    def msg(self, text):
        self.messages.append((time.time(), text))

    def send(self, text):
        if self.source:
            self.source.send(text)

    # ---------- processing ----------
    def ensure_proc(self, n_vals):
        info = self.source.info
        if info:
            nr, nc = info["nr"], info["nc"]
        elif self.proc:
            nr, nc = self.proc.nr, self.proc.nc
        else:
            k = int(round(np.sqrt(n_vals)))
            nr, nc = (k, k) if k * k == n_vals else (6, n_vals // 6 if n_vals % 6 == 0 else 0)
        if nr * nc != n_vals:
            self.source.bad_lines += 1
            return False
        if self.proc is None or (self.proc.nr, self.proc.nc) != (nr, nc):
            self.proc = Processor(nr, nc, cal_frames=self.args.cal_frames)
            self.proc.polarity = self.polarity
            if self.threshold is not None and self.threshold_manual:
                self.proc.threshold = self.threshold
                self.proc.threshold_manual = True
            self.canvas = None
            self.selected = None
        return True

    def update(self):
        if self.source is None:
            if time.time() > self.next_scan and serial is not None and not self.args.port:
                self.scan_ports(auto=True)
                self.next_scan = time.time() + 2.0
            return
        if self.source.error:
            err = self.source.error
            self.source.close()
            self.port_error = f"{self.source.name}: connection lost ({err})\n{port_hint(err)}"
            self.source = None
            self.ports_sig = None
            if self.recorder:
                self.stop_record()
            return
        for t, fms, vals in self.source.poll():
            if not self.ensure_proc(len(vals)):
                continue
            p = self.proc
            p.process(vals)
            self.fps_times.append(t)
            self.last_frame_wall = time.time()
            self.last_t = t
            self.tracker.update(p.touches, t)
            if self.draw_mode:
                self.add_strokes(t)
            if self.recorder and self.recorder.add(t, fms, p.V, p.D):
                self.stop_record()
            target = max(float(np.abs(p.D).max()) if not p.calibrating else 0.0,
                         2.0 * p.threshold, 5.0)
            self.scale = target if target > self.scale else 0.97 * self.scale + 0.03 * target
        if self.proc:
            self.threshold = self.proc.threshold

    def fps(self):
        if len(self.fps_times) < 2:
            return 0.0
        span = self.fps_times[-1] - self.fps_times[0]
        return (len(self.fps_times) - 1) / span if span > 0 else 0.0

    # ---------- recording ----------
    def start_record(self):
        label = self.input_text.strip() or "no label"
        self.recorder = Recorder(label, self.input_n, self.proc.nr, self.proc.nc,
                                 dict(self.source.info or {}))
        self.proc.freeze_baseline = True
        self.record_result = None
        self.msg(f"Recording \"{label}\": {self.input_n} frames…")

    def stop_record(self):
        res = self.recorder.finish()
        self.recorder = None
        if self.proc:
            self.proc.freeze_baseline = False
        self.record_result = res
        if res["n"]:
            r, c = res["node"]
            line = (f"[record] \"{res['label']}\": node R{r+1}C{c+1}  "
                    f"Δ = {res['mean']:+.2f} ± {res['std']:.2f} (σ), "
                    f"±{res['sem']:.2f} (std. error of mean), N = {res['n']}  → {res['path']}")
        else:
            line = "[record] no frames recorded"
        print(line)

    # ---------- drawing ----------
    def board_geometry(self):
        nr, nc = (self.proc.nr, self.proc.nc) if self.proc else (6, 6)
        cell = int(min(600 / nc, 600 / nr))
        gx, gy = 60, 95
        return gx, gy, cell, nr, nc

    def mm_to_px(self, x_mm, y_mm):
        gx, gy, cell, _, _ = self.board_geometry()
        return (gx + (x_mm / PITCH_MM + 0.5) * cell, gy + (y_mm / PITCH_MM + 0.5) * cell)

    def add_strokes(self, t):
        gx, gy, cell, nr, nc = self.board_geometry()
        if self.canvas is None:
            self.canvas = pygame.Surface((nc * cell, nr * cell), pygame.SRCALPHA)
        alive = set()
        for tid, tr in self.tracker.active(t).items():
            if tr["t"] != t:
                continue
            alive.add(tid)
            x, y = self.mm_to_px(tr["x"], tr["y"])
            p = (x - gx, y - gy)
            prev = self.stroke_prev.get(tid)
            col = FINGER_COLORS[(tid - 1) % len(FINGER_COLORS)]
            if prev:
                pygame.draw.line(self.canvas, col, prev, p, 7)
            pygame.draw.circle(self.canvas, col, p, 3)
            self.stroke_prev[tid] = p
        for tid in list(self.stroke_prev):
            if tid not in alive:
                del self.stroke_prev[tid]

    def text(self, s, pos, font=None, color=FG, anchor="topleft", surf=None):
        img = (font or self.f).render(s, True, color)
        r = img.get_rect(**{anchor: pos})
        (surf or self.screen).blit(img, r)
        return r

    def draw_board(self):
        gx, gy, cell, nr, nc = self.board_geometry()
        board = pygame.Rect(gx, gy, nc * cell, nr * cell)
        pygame.draw.rect(self.screen, BOARD, board.inflate(12, 12), border_radius=10)
        p = self.proc
        stuck, noisy = np.zeros((nr, nc), bool), np.zeros((nr, nc), bool)
        if p and not p.calibrating:
            stuck, noisy, _ = p.diagnostics()
        self.cell_rects = {}
        dim = self.draw_mode
        for r in range(nr):
            for c in range(nc):
                rect = pygame.Rect(gx + c * cell + 2, gy + r * cell + 2, cell - 4, cell - 4)
                self.cell_rects[(r, c)] = rect
                if p is None:
                    col, label = ZERO_C, ""
                elif p.calibrating:
                    col, label = ZERO_C, f"{p.V[r, c]:.0f}"
                else:
                    d = p.D[r, c]
                    if self.signed:
                        v = int(round(d))
                        col, label = signed_color(d / self.scale), (f"{v:+d}" if v else "0")
                    else:
                        col, label = mag_color(abs(d) / self.scale), f"{abs(d):.0f}"
                if dim:
                    col = lerp(ZERO_C, col, 0.35)
                pygame.draw.rect(self.screen, col, rect, border_radius=8)
                if label and not dim:
                    tc = (20, 20, 25) if luminance(col) > 140 else FG
                    if p and p.calibrating:
                        tc = DIM
                    self.text(label, rect.center, self.f_cell, tc, "center")
                if stuck[r, c]:
                    pygame.draw.rect(self.screen, RED, rect, 4, border_radius=8)
                    pygame.draw.line(self.screen, RED, rect.topleft, rect.bottomright, 2)
                elif noisy[r, c]:
                    pygame.draw.rect(self.screen, ORANGE, rect, 4, border_radius=8)
        # copper strips (5 mm): rows underneath, columns on top
        if self.show_strips:
            strip = pygame.Surface(board.size, pygame.SRCALPHA)
            wpx = max(2, int(5.0 / PITCH_MM * cell))
            for r in range(nr):
                y = int((r + 0.5) * cell)
                pygame.draw.rect(strip, (*COPPER, 16), (0, y - wpx // 2, board.w, wpx))
            for c in range(nc):
                x = int((c + 0.5) * cell)
                pygame.draw.rect(strip, (*COPPER, 24), (x - wpx // 2, 0, wpx, board.h))
            self.screen.blit(strip, board.topleft)
        # selected / active node
        sel = self.active_node()
        if sel and sel in self.cell_rects:
            pygame.draw.rect(self.screen, (255, 255, 255), self.cell_rects[sel].inflate(4, 4),
                             3, border_radius=10)
        # labels
        for c in range(nc):
            x = gx + (c + 0.5) * cell
            self.text(f"C{c+1}", (x, gy - 12), self.f_b, DIM, "midbottom")
            self.text(f"{c * PITCH_MM:.0f}", (x, board.bottom + 9), self.f_s, DIM, "midtop")
        for r in range(nr):
            y = gy + (r + 0.5) * cell
            self.text(f"R{r+1}", (gx - 14, y), self.f_b, DIM, "midright")
            self.text(f"{r * PITCH_MM:.0f}", (board.right + 10, y), self.f_s, DIM, "midleft")
        self.text("x, mm", (board.right + 10, board.bottom + 9), self.f_s, DIM)
        self.text("y, mm", (board.right + 10, gy - 12), self.f_s, DIM, "bottomleft")
        # 12 mm scale bar
        y = board.bottom + 58
        x0 = gx
        pygame.draw.line(self.screen, FG, (x0, y), (x0 + cell, y), 2)
        pygame.draw.line(self.screen, FG, (x0, y - 5), (x0, y + 5), 2)
        pygame.draw.line(self.screen, FG, (x0 + cell, y - 5), (x0 + cell, y + 5), 2)
        self.text("12 mm (pitch)", (x0 + cell + 10, y), self.f_s, FG, "midleft")
        self.draw_colorbar(gx + 2 * cell + 40, y - 8, nc * cell - 2 * cell - 40)
        # canvas and fingers
        if self.draw_mode and self.canvas is not None:
            self.screen.blit(self.canvas, board.topleft)
        self.draw_fingers(board)
        if self.draw_mode:
            self.text("Drawing mode · Space — clear · D — exit",
                      (board.centerx, gy - 40), self.f_b, YELLOW, "midbottom")

    def draw_colorbar(self, x, y, w):
        h = 16
        for i in range(w):
            t = i / (w - 1)
            col = signed_color(2 * t - 1) if self.signed else mag_color(t)
            pygame.draw.line(self.screen, col, (x + i, y), (x + i, y + h))
        pygame.draw.rect(self.screen, DIM, (x, y, w, h), 1)
        s = self.scale
        if self.signed:
            self.text(f"−{s:.0f}", (x, y + h + 2), self.f_s, BLUE)
            self.text("0", (x + w / 2, y + h + 2), self.f_s, DIM, "midtop")
            self.text(f"+{s:.0f}", (x + w, y + h + 2), self.f_s, RED, "topright")
            self.text("decrease", (x, y - 2), self.f_s, BLUE, "bottomleft")
            self.text("increase", (x + w, y - 2), self.f_s, RED, "bottomright")
        else:
            self.text("0", (x, y + h + 2), self.f_s, DIM)
            self.text(f"{s:.0f}", (x + w, y + h + 2), self.f_s, DIM, "topright")
            self.text("|Δ|, ADC units", (x + w, y - 2), self.f_s, DIM, "bottomright")
        if self.proc and s > 0:
            tx = x + min(1.0, self.proc.threshold / s) * (w - 1)
            if not self.signed:
                pygame.draw.line(self.screen, FG, (tx, y - 3), (tx, y + h + 3), 2)
                self.text("threshold", (tx, y - 2), self.f_s, FG, "midbottom")

    def draw_fingers(self, board):
        if self.last_frame_wall is None or time.time() - self.last_frame_wall > 1.0:
            return
        layer = pygame.Surface(self.screen.get_size(), pygame.SRCALPHA)
        now = self.last_t
        for tid, tr in self.tracker.tracks.items():
            col = FINGER_COLORS[(tid - 1) % len(FINGER_COLORS)]
            pts = list(tr["trail"])
            for (t0, x0, y0), (t1, x1, y1) in zip(pts, pts[1:]):
                if t1 - t0 > 0.25:
                    continue
                a = int(230 * max(0.0, 1 - (now - t1) / self.tracker.trail_s))
                pygame.draw.line(layer, (*col, a), self.mm_to_px(x0, y0),
                                 self.mm_to_px(x1, y1), 5)
        self.screen.blit(layer, (0, 0))
        for tid, tr in self.tracker.active(now).items():
            col = FINGER_COLORS[(tid - 1) % len(FINGER_COLORS)]
            pos = self.mm_to_px(tr["x"], tr["y"])
            pygame.draw.circle(self.screen, (0, 0, 0), pos, 17)
            pygame.draw.circle(self.screen, col, pos, 14)
            self.text(str(tid), pos, self.f_b, (0, 0, 0), "center")

    def active_node(self):
        if self.selected:
            return self.selected
        p = self.proc
        if p is None or p.calibrating:
            return None
        if p.touches:
            return p.touches[0]["node"]
        return tuple(int(i) for i in np.unravel_index(int(np.argmax(np.abs(p.D))), p.D.shape))

    def draw_panel(self):
        x0, w = 735, 525
        pygame.draw.rect(self.screen, PANEL, (x0 - 15, 10, w + 25, H - 20), border_radius=12)
        p = self.proc
        nr, nc = (p.nr, p.nc) if p else (6, 6)
        y = 22
        self.text(f"Touch matrix {nr}×{nc}", (x0, y), self.f_title)
        y += 38
        self.text("mutual capacitance · 12 mm pitch · Δ = V − B (ADC units, 1 unit ≈ 4.9 mV)",
                  (x0, y), self.f_s, DIM)
        y += 26
        info = self.source.info if self.source else None
        self.text(f"Source: {self.source.name}", (x0, y), self.f)
        y += 21
        if info:
            self.text(f"frames/s: {self.fps():.1f}  ·  averages [ / ]: {info['avg']}  ·  "
                      f"delay , / .: {info['delay_us']} µs", (x0, y), self.f)
        else:
            self.text(f"frames/s: {self.fps():.1f}  ·  waiting for the I line from the Arduino…",
                      (x0, y), self.f, DIM)
        y += 30
        # status banner
        stale = self.last_frame_wall is None or time.time() - self.last_frame_wall > 2.0
        if self.paused:
            banner, col = "PAUSED (P — resume)", YELLOW
        elif stale:
            banner, col = "No frames from Arduino (> 2 s)", RED
        elif p and p.calibrating:
            k, n = p.cal_progress
            banner, col = f"CALIBRATING {k}/{n} — do not touch the sensor!", YELLOW
        elif self.recorder:
            banner, col = (f"RECORDING \"{self.recorder.label}\": {len(self.recorder.deltas)}/"
                           f"{self.recorder.n}  (R — stop)"), ORANGE
        elif p and p.touched:
            banner, col = "Touch — baseline frozen", GREEN
        elif p and p.hold:
            banner, col = "Touch just ended — baseline frozen", GREEN
        else:
            banner, col = "No touch — baseline slowly adapting", DIM
        br = pygame.Rect(x0 - 4, y, w, 34)
        pygame.draw.rect(self.screen, lerp(PANEL, col, 0.18), br, border_radius=8)
        pygame.draw.rect(self.screen, col, br, 2, border_radius=8)
        self.text(banner, (x0 + 8, br.centery), self.f_big, col, "midleft")
        if self.recorder:
            frac = len(self.recorder.deltas) / max(1, self.recorder.n)
            pygame.draw.rect(self.screen, col, (br.x + 4, br.bottom - 5, (br.w - 8) * frac, 3))
        y += 46
        self.text("View [S]:", (x0, y), self.f_b)
        self.text("signed (red ↑, blue ↓)" if self.signed else "magnitude |Δ|",
                  (x0 + 85, y), self.f)
        y += 21
        self.text("Detection [M]:", (x0, y), self.f_b)
        self.text(POLARITY_NAMES[self.polarity], (x0 + 125, y), self.f)
        y += 25
        thr = p.threshold if p else (self.threshold or 0)
        mode = "manual" if (p and p.threshold_manual) else "auto = 5·noise"
        self.text(f"Threshold [+/−]: {thr:.1f} ADC units ({mode})", (x0, y), self.f_b)
        y += 24
        self.slider_rect = pygame.Rect(x0, y, w - 20, 14)
        self.draw_slider(thr)
        y += 30
        # touches + noise map
        col_x2 = x0 + 300
        y_sec = y
        self.text("Touches (3×3 centre of mass):", (x0, y), self.f_b)
        y += 22
        if p and p.touches:
            for i, tc in enumerate(p.touches[:4]):
                color = FG if i == 0 else DIM
                self.text(f"• x = {tc['x_mm']:5.1f} mm,  y = {tc['y_mm']:5.1f} mm",
                          (x0, y), self.f, color)
                y += 19
                self.text(f"   column {tc['c'] + 1:.2f}, row {tc['r'] + 1:.2f}, "
                          f"strength {tc['peak']:.0f}", (x0, y), self.f_s, DIM)
                y += 19
        else:
            self.text("— none (nothing above threshold)", (x0, y), self.f, DIM)
            y += 19
        y_after_touch = max(y, y_sec + 235)
        self.draw_noise_map(col_x2, y_sec)
        y = y_after_touch
        # active node
        node = self.active_node()
        how = "selected by click" if self.selected else "maximum |Δ|"
        if node and p and not p.calibrating:
            r, c = node
            nz = p.noise()
            self.text(f"Node R{r+1}·C{c+1} ({how}; right click — auto):", (x0, y), self.f_b)
            y += 21
            self.text(f"V = {p.V[r, c]:.0f}    B = {p.B[r, c]:.1f}    Δ = {p.D[r, c]:+.1f}    "
                      f"noise σ = {nz[r, c]:.2f}", (x0, y), self.f)
        else:
            self.text("Node: —", (x0, y), self.f_b, DIM)
        y += 28
        # warnings
        warns = []
        if p and not p.calibrating:
            warns = p.diagnostics()[2]
        if self.source and self.source.bad_lines:
            warns.append(f"Corrupted lines discarded: {self.source.bad_lines}")
        if warns:
            self.text("Warnings:", (x0, y), self.f_b, RED)
            y += 20
            for wtxt in warns[:4]:
                y = self.wrap(wtxt, x0 + 10, y, w - 20, self.f_s, RED)
            if len(warns) > 4:
                self.text(f"… {len(warns) - 4} more", (x0 + 10, y), self.f_s, RED)
                y += 17
            y += 6
        # recording result
        res = self.record_result
        if res and y < H - 120:
            pygame.draw.rect(self.screen, lerp(PANEL, ORANGE, 0.12), (x0 - 4, y, w, 74),
                             border_radius=8)
            self.text(f"Recording \"{res['label']}\", N = {res['n']}", (x0 + 6, y + 6), self.f_b,
                      ORANGE)
            if res["n"]:
                r, c = res["node"]
                self.text(f"R{r+1}·C{c+1}:  Δ = {res['mean']:+.2f} ± {res['std']:.2f} (σ)"
                          f"   ±{res['sem']:.2f} (std. err. of mean)", (x0 + 6, y + 28), self.f)
                self.text(f"file: data/{res['path'].name}", (x0 + 6, y + 50), self.f_s, DIM)
            y += 82
        # messages
        now = time.time()
        for t, m in self.messages:
            if now - t < 4 and y < H - 60:
                self.text(m, (x0, y), self.f_s, YELLOW)
                y += 17
        self.text("H — help   C — calibrate   S — sign   D — draw   R — record",
                  (x0, H - 36), self.f_s, DIM)

    def draw_slider(self, thr):
        r = self.slider_rect
        pygame.draw.rect(self.screen, BOARD, r, border_radius=7)
        lo, hi = np.log(1.0), np.log(300.0)
        t = (np.log(max(thr, 1.0)) - lo) / (hi - lo)
        pygame.draw.rect(self.screen, (90, 95, 130), (r.x, r.y, r.w * t, r.h), border_radius=7)
        pygame.draw.circle(self.screen, FG, (r.x + r.w * t, r.centery), 9)
        for v in (1, 3, 10, 30, 100, 300):
            tx = r.x + r.w * (np.log(v) - lo) / (hi - lo)
            self.text(str(v), (tx, r.bottom + 1), self.f_s, DIM, "midtop")

    def slider_set(self, mx):
        r = self.slider_rect
        t = min(max((mx - r.x) / r.w, 0.0), 1.0)
        val = float(np.exp(np.log(1.0) + t * (np.log(300.0) - np.log(1.0))))
        self.set_threshold(round(val, 1))

    def set_threshold(self, val):
        if self.proc:
            self.proc.threshold = max(0.5, min(1000.0, val))
            self.proc.threshold_manual = True
            self.threshold = self.proc.threshold
            self.threshold_manual = True

    def draw_noise_map(self, x, y):
        p = self.proc
        self.text("Noise σ (no touch):", (x, y), self.f_b)
        if p is None or p.calibrating or p.noise() is None:
            self.text("after calibration", (x, y + 22), self.f_s, DIM)
            return
        nz = p.noise()
        stuck, noisy, _ = p.diagnostics()
        cs = min(36, int(200 / max(p.nc, p.nr)))
        for r in range(p.nr):
            for c in range(p.nc):
                rect = pygame.Rect(x + c * cs, y + 22 + r * cs, cs - 2, cs - 2)
                if stuck[r, c]:
                    col = RED
                elif noisy[r, c]:
                    col = ORANGE
                else:
                    col = lerp((40, 70, 55), (60, 120, 80), min(1.0, nz[r, c] / 3.0))
                pygame.draw.rect(self.screen, col, rect, border_radius=4)
                v = nz[r, c]
                self.text(f"{v:.1f}" if v < 10 else f"{v:.0f}", rect.center, self.f_s,
                          FG, "center")

    def wrap(self, s, x, y, w, font, color):
        words, line = s.split(), ""
        for wd in words:
            test = (line + " " + wd).strip()
            if font.size(test)[0] > w and line:
                self.text(line, (x, y), font, color)
                y += font.get_linesize()
                line = wd
            else:
                line = test
        if line:
            self.text(line, (x, y), font, color)
            y += font.get_linesize()
        return y

    def draw_overlay_box(self, lines, title, width=760):
        shade = pygame.Surface((W, H), pygame.SRCALPHA)
        shade.fill((0, 0, 0, 170))
        self.screen.blit(shade, (0, 0))
        hgt = 70 + sum(28 if l is not None else 12 for l in lines)
        box = pygame.Rect(0, 0, width, hgt)
        box.center = (W // 2, H // 2)
        pygame.draw.rect(self.screen, PANEL, box, border_radius=14)
        pygame.draw.rect(self.screen, DIM, box, 2, border_radius=14)
        self.text(title, (box.x + 24, box.y + 18), self.f_big, YELLOW)
        y = box.y + 58
        for l in lines:
            if l is None:
                y += 12
                continue
            if isinstance(l, tuple):
                self.text(l[0], (box.x + 24, y), self.f_b)
                self.text(l[1], (box.x + 190, y), self.f)
            else:
                self.text(l, (box.x + 24, y), self.f)
            y += 28
        return box

    def draw_help(self):
        lines = [("C", "recalibrate (don't touch for ~1–2 s)"),
                 ("S", "view: magnitude |Δ|  /  signed"),
                 ("M", "detection: |Δ|  /  increase only  /  decrease only"),
                 ("+ / −, slider", "touch threshold"),
                 ("D", "drawing mode;  Space — clear canvas"),
                 ("R", "record a measurement to CSV (label, N frames)"),
                 ("[  /  ]", "less / more averaging on the Arduino"),
                 (",  /  .", "shorter / longer delay after switching rows"),
                 ("P", "pause the Arduino"),
                 ("G", "show / hide copper strips"),
                 ("left / right click", "select a node for diagnostics / auto"),
                 ("F", "full screen"),
                 ("H", "this help"),
                 ("Esc / Q", "quit")]
        self.draw_overlay_box(lines, "Keys")

    def draw_input(self):
        cursor = "▏" if (time.time() * 2) % 2 < 1 else " "
        lines = [("Label:", self.input_text + cursor),
                 ("Frames N:", f"{self.input_n}    (↑ / ↓  ±10,  Shift ±100)"),
                 None,
                 "Tip: remove your hand → C (calibrate) → place the object → Enter.",
                 "The baseline does NOT adapt while recording.",
                 None,
                 "Enter — start      Esc — cancel"]
        self.draw_overlay_box(lines, "Record measurement")

    def draw_no_source(self):
        self.screen.fill(BG)
        x, y = 80, 70
        self.text("Arduino not connected", (x, y), self.f_title, YELLOW)
        y += 55
        if self.port_error:
            for ln in self.port_error.split("\n"):
                y = self.wrap(ln, x, y, W - 160, self.f, RED)
            y += 15
        self.text("Ports found (press a number to select):", (x, y), self.f_b)
        y += 28
        if not self.ports:
            self.text("— none. Check the USB cable (some cables are charge-only!).",
                      (x + 20, y), self.f, DIM)
            y += 26
        for i, (dev, desc, like) in enumerate(self.ports[:9]):
            self.text(f"{i + 1}.  {dev}   {desc}" + ("   ← looks like an Arduino" if like else ""),
                      (x + 20, y), self.f, GREEN if like else FG)
            y += 26
        y += 20
        for s in ["The program looks for the Arduino automatically every 2 s.",
                  "Windows: a driver is needed (CH340 for clones). Close the Serial Monitor in the "
                  "Arduino IDE.",
                  "Linux: the user must be in the dialout group.",
                  "Run with a specific port:  python touch_viewer.py --port COM5",
                  "Without an Arduino (demo):  python touch_viewer.py --fake",
                  "Esc — quit"]:
            self.text(s, (x, y), self.f, DIM)
            y += 26

    def draw(self):
        if self.source is None:
            self.draw_no_source()
        else:
            self.screen.fill(BG)
            self.draw_board()
            self.draw_panel()
            if self.input_active:
                self.draw_input()
            elif self.help:
                self.draw_help()
        pygame.display.flip()

    # ---------- events ----------
    def handle(self, e):
        if e.type == pygame.QUIT:
            self.running = False
        elif e.type == pygame.TEXTINPUT and self.input_active:
            if len(self.input_text) < 60:
                self.input_text += e.text
        elif e.type == pygame.KEYDOWN:
            self.on_key(e)
        elif e.type == pygame.MOUSEBUTTONDOWN and self.source:
            if e.button == 1 and self.slider_rect.inflate(0, 16).collidepoint(e.pos):
                self.slider_drag = True
                self.slider_set(e.pos[0])
            elif e.button == 1:
                for node, rect in self.cell_rects.items():
                    if rect.collidepoint(e.pos):
                        self.selected = None if self.selected == node else node
            elif e.button == 3:
                self.selected = None
        elif e.type == pygame.MOUSEBUTTONUP:
            self.slider_drag = False
        elif e.type == pygame.MOUSEMOTION and self.slider_drag:
            self.slider_set(e.pos[0])

    def on_key(self, e):
        k, sc, L = e.key, getattr(e, "scancode", 0), scan_letter(e)
        shift = bool(e.mod & pygame.KMOD_SHIFT)
        if self.input_active:
            if k in (pygame.K_RETURN, pygame.K_KP_ENTER):
                self.input_active = False
                if self.proc and self.source:
                    self.start_record()
            elif k == pygame.K_ESCAPE:
                self.input_active = False
            elif k == pygame.K_BACKSPACE:
                self.input_text = self.input_text[:-1]
            elif k == pygame.K_UP:
                self.input_n = min(100000, self.input_n + (100 if shift else 10))
            elif k == pygame.K_DOWN:
                self.input_n = max(5, self.input_n - (100 if shift else 10))
            return
        if k == pygame.K_ESCAPE or L == "q":
            if self.help:
                self.help = False
            else:
                self.running = False
            return
        if self.source is None:
            if pygame.K_1 <= k <= pygame.K_9:
                i = k - pygame.K_1
                if i < len(self.ports):
                    self.open_port(self.ports[i][0])
            elif k == pygame.K_F5:
                self.scan_ports(auto=False)
            return
        if L == "h":
            self.help = not self.help
        elif L == "c":
            if self.proc:
                self.proc.start_calibration()
                self.tracker = Tracker()
                self.msg("Calibrating: do not touch the sensor")
        elif L == "s":
            self.signed = not self.signed
        elif L == "m":
            self.polarity = POLARITIES[(POLARITIES.index(self.polarity) + 1) % 3]
            if self.proc:
                self.proc.polarity = self.polarity
        elif L == "d":
            self.draw_mode = not self.draw_mode
            self.stroke_prev = {}
        elif k == pygame.K_SPACE:
            self.canvas = None
            self.stroke_prev = {}
        elif L == "r":
            if self.recorder:
                self.stop_record()
            elif self.proc is None or self.proc.calibrating:
                self.msg("Wait for calibration to finish first")
            else:
                self.input_active = True
                self.input_text = ""
                pygame.key.start_text_input()
        elif sc in (SC_EQUALS, SC_KP_PLUS) or k in (pygame.K_PLUS, pygame.K_KP_PLUS):
            if self.proc:
                self.set_threshold(round(self.proc.threshold * 1.25, 1))
        elif sc in (SC_MINUS, SC_KP_MINUS) or k in (pygame.K_MINUS, pygame.K_KP_MINUS):
            if self.proc:
                self.set_threshold(round(self.proc.threshold / 1.25, 1))
        elif L == "p":
            self.paused = not self.paused
            self.send("p\n")
        elif sc in (SC_LBR, SC_RBR):
            avg = (self.source.info or {}).get("avg", 8)
            avg = max(1, avg // 2) if sc == SC_LBR else min(64, avg * 2)
            self.send(f"a{avg}\n")
            self.msg(f"Averages: {avg} (recalibrate — C)")
        elif sc in (SC_COMMA, SC_PERIOD):
            d = (self.source.info or {}).get("delay_us", 30)
            step = 100 if shift else 10
            d = max(0, d - step) if sc == SC_COMMA else min(10000, d + step)
            self.send(f"d{d}\n")
            self.msg(f"Delay: {d} µs")
        elif L == "g":
            self.show_strips = not self.show_strips
        elif L == "f" or k == pygame.K_F11:
            pygame.display.toggle_fullscreen()
        elif L == "i":
            self.send("i\n")

    # ---------- main loop ----------
    def run(self, script=None, shot_dir=None):
        t_start = time.time()
        script = sorted(script or [], key=lambda s: s[0])
        while self.running:
            now = time.time() - t_start
            while script and script[0][0] <= now:
                _, action = script.pop(0)
                if isinstance(action, str):           # screenshot
                    self.draw()
                    pygame.image.save(self.screen, str(Path(shot_dir) / f"{action}.png"))
                elif callable(action):
                    action(self)
                else:
                    pygame.event.post(action)
            for e in pygame.event.get():
                self.handle(e)
            self.update()
            self.draw()
            self.clock.tick(60)
        if self.recorder:
            self.stop_record()
        if self.source:
            self.source.close()
        pygame.quit()


def selftest_script():
    """Automatic test with --fake: presses keys and takes screenshots."""
    def key(sc, k=0, mod=0):
        return pygame.event.Event(pygame.KEYDOWN, key=k, scancode=sc, mod=mod, unicode="")

    def letter(ch):
        return key(4 + ord(ch) - ord("a"), ord(ch))

    def click_cell(app):
        rect = app.cell_rects.get((2, 3))
        if rect:
            pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                                                 pos=rect.center))

    def drag_slider(app):
        r = app.slider_rect
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                                             pos=(r.x + r.w // 3, r.centery)))
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1,
                                             pos=(r.x + r.w // 3, r.centery)))

    return [
        (1.0, "00_calibrating"), (3.0, "01_calibrated"), (6.0, "02_touch_abs"),
        (6.5, letter("s")), (8.0, "03_signed"),
        (8.5, letter("m")), (8.7, letter("m")), (8.9, letter("m")),
        (9.0, key(SC_EQUALS, pygame.K_EQUALS)), (9.1, key(SC_MINUS, pygame.K_MINUS)),
        (9.5, letter("d")), (13.5, "04_draw"), (13.6, key(0, pygame.K_SPACE)),
        (13.8, letter("d")), (14.0, letter("s")),
        (14.5, letter("r")),
        (14.7, pygame.event.Event(pygame.TEXTINPUT, text="finger 1 mm")),
        (14.8, key(0, pygame.K_DOWN)), (14.9, key(0, pygame.K_DOWN)),
        (15.0, "05_input"), (15.1, key(0, pygame.K_RETURN)),
        (16.5, "06_recording"), (20.5, "07_result_two_fingers"),
        (21.0, letter("h")), (21.2, "08_help"), (21.4, letter("h")),
        (21.5, key(SC_LBR)), (21.6, key(SC_RBR)), (21.7, key(SC_RBR)),
        (21.8, key(SC_COMMA)), (21.9, key(SC_PERIOD)),
        (22.0, letter("p")), (22.5, "09_paused"), (22.6, letter("p")),
        (23.0, letter("g")), (23.1, letter("g")),
        (23.5, click_cell), (24.0, drag_slider), (24.5, "10_selected_node"),
        (24.6, letter("c")), (25.0, "11_recalibrating"),
        (27.0, letter("q")),
    ]


def main():
    ap = argparse.ArgumentParser(description="Touch matrix viewer (mutual capacitance)")
    ap.add_argument("--port", help="Arduino port, e.g. COM5 or /dev/ttyACM0")
    ap.add_argument("--list", action="store_true", help="list ports and exit")
    ap.add_argument("--fake", action="store_true", help="synthetic data without an Arduino")
    ap.add_argument("--fake-faults", action="store_true",
                    help="(with --fake) add a stuck node and a noisy node")
    ap.add_argument("--fake-sign", choices=["+", "-"], default="-",
                    help="(with --fake) sign of the change caused by a finger")
    ap.add_argument("--frames", type=int, default=100, help="default number of frames per recording")
    ap.add_argument("--cal-frames", type=int, default=30, help="frames for calibration")
    ap.add_argument("--selftest", metavar="DIR",
                    help="(for developers) automatic test with screenshots")
    args = ap.parse_args()

    if args.list:
        ports = list_ports()
        if not ports:
            print("No ports found.")
        for dev, desc, like in ports:
            print(f"{dev:20s} {desc}" + ("   <- looks like an Arduino" if like else ""))
        return
    app = App(args)
    if args.selftest:
        Path(args.selftest).mkdir(parents=True, exist_ok=True)
        script = selftest_script() if args.fake else [(1.0, "no_source"), (1.5, lambda a: setattr(a, "running", False))]
        app.run(script, args.selftest)
    else:
        app.run()


if __name__ == "__main__":
    sys.exit(main())
