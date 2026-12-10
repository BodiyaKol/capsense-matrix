"""Frame sources: a real Arduino (Serial) or a synthetic generator (--fake)."""
import queue
import threading
import time
from collections import deque

import numpy as np

try:
    import serial
    import serial.tools.list_ports
except ImportError:          # allow --fake without pyserial
    serial = None

BAUD = 115200
# USB VIDs of known Arduino boards and common USB-UART bridges on clones
ARDUINO_VIDS = {0x2341: "Arduino", 0x2A03: "Arduino", 0x1A86: "CH340 (clone)",
                0x0403: "FTDI", 0x10C4: "CP210x"}


def list_ports():
    """List of (device, description, is_arduino_like)."""
    if serial is None:
        return []
    out = []
    for p in serial.tools.list_ports.comports():
        desc = p.description or ""
        if desc == "n/a" and (p.hwid or "n/a") == "n/a":
            continue          # "empty" system ports (/dev/ttyS* on Linux)
        like = (p.vid in ARDUINO_VIDS) or any(
            k in desc.lower() for k in ("arduino", "ch340", "usb serial", "usb-serial"))
        out.append((p.device, desc, like))
    # Arduino-like ports first
    out.sort(key=lambda x: (not x[2], x[0]))
    return out


def parse_line(line):
    """Returns ('F', frame_ms, values) | ('I', dict) | ('T', text) | None."""
    line = line.strip()
    if not line:
        return None
    if line.startswith("F,"):
        try:
            parts = line.split(",")
            return ("F", int(parts[1]), [int(v) for v in parts[2:]])
        except ValueError:
            return None
    if line.startswith("I,"):
        try:
            nr, nc, avg, d = (int(v) for v in line.split(",")[1:5])
            return ("I", {"nr": nr, "nc": nc, "avg": avg, "delay_us": d})
        except ValueError:
            return None
    return ("T", line)


class SerialSource:
    def __init__(self, port, baud=BAUD):
        self.name = port
        self.ser = serial.Serial(port, baud, timeout=0.05)
        self.q = queue.Queue()
        self.info = None
        self.log = deque(maxlen=10)
        self.error = None
        self.bad_lines = 0
        self._running = True
        self.t_open = time.time()
        self._th = threading.Thread(target=self._run, daemon=True)
        self._th.start()

    def _run(self):
        buf = b""
        last_info_req = 0.0
        while self._running:
            try:
                # The Arduino resets when the port is opened (~2 s), then we ask for info
                now = time.time()
                if self.info is None and now - self.t_open > 2.0 and now - last_info_req > 2.0:
                    self.ser.write(b"i\n")
                    last_info_req = now
                data = self.ser.read(512)
            except Exception as e:          # cable unplugged etc.
                self.error = str(e)
                break
            if not data:
                continue
            buf += data
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                msg = parse_line(raw.decode("ascii", errors="replace"))
                if msg is None:
                    self.bad_lines += 1
                elif msg[0] == "F":
                    self.q.put((time.time(), msg[1], msg[2]))
                elif msg[0] == "I":
                    self.info = msg[1]
                else:
                    self.log.append(msg[1])

    def poll(self):
        frames = []
        while True:
            try:
                frames.append(self.q.get_nowait())
            except queue.Empty:
                return frames

    def send(self, text):
        try:
            self.ser.write(text.encode("ascii"))
        except Exception as e:
            self.error = str(e)

    def close(self):
        self._running = False
        try:
            self.ser.close()
        except Exception:
            pass


class FakeSource:
    """Synthetic frames: a "finger" moves across the sensor, sometimes a second one appears.

    faults=True adds a stuck node and a noisy node — for testing the diagnostics.
    """

    def __init__(self, nr=6, nc=6, fps=25.0, sign=-1, faults=False, seed=1):
        self.name = "DEMO (--fake)"
        self.nr, self.nc, self.fps = nr, nc, fps
        self.sign = sign
        self.faults = faults
        self.rng = np.random.default_rng(seed)
        self.base = self.rng.uniform(300, 500, (nr, nc))
        self.avg, self.delay_us = 8, 30
        self.paused = False
        self.info = {"nr": nr, "nc": nc, "avg": self.avg, "delay_us": self.delay_us}
        self.log = deque(["# touch_matrix ready (fake)"], maxlen=10)
        self.error = None
        self.bad_lines = 0
        self.t0 = time.time()
        self.next_t = self.t0 + 0.5        # no frames for the first half second
        self._pending = ""

    def _frame(self, t):
        nr, nc = self.nr, self.nc
        yy, xx = np.mgrid[0:nr, 0:nc] * 12.0
        span = 12.0 * (max(nr, nc) - 1)
        v = self.base + 3.0 * np.sin(t / 40.0)          # slow drift
        # First ~4 s with no touch (calibration), then 7 s cycles: finger present for 5 s
        tt = t - 4.0
        fingers = []
        if tt > 0 and (tt % 7.0) < 5.0:
            ph = min(1.0, (tt % 7.0) / 0.3, (5.0 - tt % 7.0) / 0.3)
            fingers.append((span / 2 + 0.42 * span * np.sin(0.7 * t),
                            span / 2 + 0.42 * span * np.sin(1.1 * t + 0.5), 40.0 * ph))
        if tt > 0 and 14.0 < (tt % 21.0) < 18.5:
            fingers.append((span * 0.2 + 0.1 * span * np.cos(1.3 * t),
                            span * 0.8 + 0.1 * span * np.sin(1.3 * t), 32.0))
        for fx, fy, amp in fingers:
            d2 = (xx - fx) ** 2 + (yy - fy) ** 2
            v = v + self.sign * amp * np.exp(-d2 / (2 * 7.0 ** 2))
        sigma = 3.4 / np.sqrt(self.avg)
        v = v + self.rng.normal(0, sigma, (nr, nc))
        if self.faults:
            v[1, 4] = 1023
            v[3, 0] += self.rng.normal(0, 12)
        return np.clip(np.round(v), 0, 1023).astype(int).ravel().tolist()

    def poll(self):
        frames = []
        now = time.time()
        while self.next_t <= now:
            if not self.paused:
                frames.append((self.next_t, int((self.next_t - self.t0) * 1000),
                               self._frame(self.next_t - self.t0)))
            self.next_t += 1.0 / self.fps
        return frames[-10:]

    def send(self, text):
        # emulate the firmware
        self._pending += text
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            line = line.strip().lower()
            if line.startswith("a") and line[1:].isdigit():
                self.avg = max(1, min(64, int(line[1:])))
            elif line.startswith("d") and line[1:].isdigit():
                self.delay_us = max(0, min(10000, int(line[1:])))
            elif line == "p":
                self.paused = not self.paused
                self.log.append("# paused" if self.paused else "# running")
            self.info = {"nr": self.nr, "nc": self.nc, "avg": self.avg,
                         "delay_us": self.delay_us}

    def close(self):
        pass
