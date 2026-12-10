# 6×6 mutual-capacitance touch matrix

Arduino Uno + CD74HC154E decoder + strips of copper tape.
The Arduino only scans the nodes and sends raw ADC numbers; the program on the computer
shows a heat map, finds fingers, draws, and records measurements for experiments.

```
firmware/touch_matrix/touch_matrix.ino   Arduino firmware
viewer/touch_viewer.py                   the windowed program (run this one)
viewer/plot_results.py                   report plots from recorded CSV files
viewer/processing.py, viewer/sources.py  helper modules (no need to run them)
viewer/requirements.txt                  list of Python libraries
data/                                    the program writes CSV files and plots here
```

> **What has been tested and what hasn't.** The firmware compiles for the Arduino Uno (`arduino:avr:uno`).
> The computer program has been tested in the `--fake` demo mode (synthetic data) and against a test
> "virtual Arduino". **Nothing has been tested on the real sensor.** So the first
> run on the hardware is the real test. Steps below.

---

## 1. Installation

### 1.1 Python and libraries (once)

**Windows**
1. Download Python 3 from <https://www.python.org/downloads/>. During installation
   **tick the "Add Python to PATH" checkbox**.
2. Open the project folder, click the File Explorer address bar, type `cmd`, press Enter.
3. In the black window run, one after another:
   ```
   py -m venv .venv
   .venv\Scripts\activate
   pip install -r viewer\requirements.txt
   ```

**macOS / Linux**
```
cd path/to/project/folder
python3 -m venv .venv
source .venv/bin/activate
pip install -r viewer/requirements.txt
```
(Ubuntu/Mint: if `venv` doesn't work, first run `sudo apt install python3-venv python3-pip`.
To let Linux open the Arduino port: `sudo usermod -a -G dialout $USER`, then log out and log back in.)

`.venv` is a separate "box" for the project's libraries. **Every time** you open
a new terminal window, activate it first (`.venv\Scripts\activate` or `source .venv/bin/activate`).

### 1.2 Testing the program without an Arduino

```
cd viewer
python touch_viewer.py --fake
```
A window should open with a synthetic finger "walking" across the sensor. If it does, Python
is installed correctly. (`--fake --fake-faults` adds broken nodes so you can see the warnings.)

### 1.3 Uploading the sketch to the Arduino (Arduino IDE)

1. Open the Arduino IDE → **File → Open** → `firmware/touch_matrix/touch_matrix.ino`.
2. **Tools → Board → Arduino AVR Boards → Arduino Uno**.
3. **Tools → Port** → the Arduino port (Windows: `COM3`, `COM5`…; Linux: `/dev/ttyACM0` or `/dev/ttyUSB0`;
   macOS: `/dev/cu.usbmodem…`).
4. Click **Upload** (the → arrow). "Done uploading" should appear at the bottom.
5. Check: **Tools → Serial Monitor**, in the bottom right select **115200 baud** and **Newline**.
   Lines like these should be scrolling by:
   ```
   F,12345,37,35,40,...
   ```
   Send `i`: you'll get `I,6,6,8,30` (rows, columns, averaging, delay in µs).
6. **Close the Serial Monitor before starting the program**, because only one program can open the port.

(On Linux you can also do it from the terminal:
`arduino-cli compile --fqbn arduino:avr:uno firmware/touch_matrix` and
`arduino-cli upload -p /dev/ttyACM0 --fqbn arduino:avr:uno firmware/touch_matrix`.)

### 1.4 Running the program with the Arduino

```
cd viewer
python touch_viewer.py
```
The program looks for the Arduino by itself. If there are several ports, it shows a list and you can pick
one by number. You can also give the port directly: `python touch_viewer.py --port COM5`.
Show all ports: `python touch_viewer.py --list`.

After connecting, the Arduino resets (~2 s). Then **calibration** runs for ~1–2 s:
**do not touch the sensor** during this time.

---

## 2. First test, step by step

**Step 0. Carrier frequency.** With a multimeter in DC voltage mode, measure D3 relative to GND.
It should read **≈ 2.5 V** (a 4 MHz signal with a 50 % duty cycle; the multimeter shows the average).
0 V or 5 V means the carrier isn't working.

**Step 1. A single node only.** Connect only row **R1** (Y0, pin 1) and column **C1** (A0,
with a 100 kΩ resistor to GND). Don't connect the other strips yet.
1. Open the Serial Monitor (115200). Watch the **first number after the timestamp** in the `F,...` line:
   that's node (1,1) (R1·C1).
2. Note its value with no touch, and how it changes when you put a finger on the crossing.
   The number may go down or up: the sign is exactly what the experiment is about.
3. If the numbers "jump around", send `a32` (more averaging) and look again.
4. Close the Serial Monitor and run `python touch_viewer.py`. On the map only the
   R1·C1 cell should respond. The other nodes aren't connected, so the program may show
   warnings for them, and that's fine.

**Step 2. One row and all columns**, then **all rows**. After each connection press `C`
(calibration) and run your finger over all the crossings.

**Step 3. Demo.** `S` — signed view, `D` — drawing, `F` — full screen.

---

## 3. What I see → why → what to do

| I see | Likely cause | What to do |
|---|---|---|
| **All numbers are 0** (or 0–2) | No carrier: D3 not connected to pin 18; pin 19 not on GND; decoder not powered (24 → +5 V, 12 → GND); columns not on A0–A5 | Step 0 (D3 ≈ 2.5 V). With a multimeter: pin 24 = 5 V, pin 19 = 0 V. Continuity-test the wires to A0–A5 |
| All zeros, even though D3 ≈ 2.5 V and power is present | The signal through ~6 pF is too small, or the rows aren't connected to Y0–Y5 | Check decoder pins 1–6; touch a row and a column at the same time with your finger; try `a32`; send me the lines from the Serial Monitor |
| **A whole column ~1023**, or a red node "stuck at 1023" | Row shorted to column (film punctured) or column shorted to +5 V | Find where the film is damaged; continuity-test the column against the rows (resistance should be "infinite") |
| **A column or row is all zeros** (warning in the program) | Break in that strip, wire, or resistor | Continuity-test the strip end to end; check the solder joint or the tape-to-wire contact |
| **A whole row / column responds** | The finger touches the strip itself (the whole strip "sees" the body); crosstalk between columns; threshold too low | Partly normal. Make the protective plastic thicker; raise the threshold `+`; increase the delay `.`; look at the signed view `S` |
| **One node is always large** (even without touch) | The strips are closer at that spot (thinner film, a fold) or there's a bad contact there | After `C` the baseline compensates for it; if the node is orange (noisy), check the contact |
| **Numbers jump around**, orange nodes | The ADC samples the 4 MHz signal at a random phase; 50 Hz pickup (100 kΩ is a high resistance); long wires; USB noise from a laptop on its charger | More averaging `]` (or `a32`); short wires; run the laptop on battery; touch GND with your other hand (as a test) |
| **Weak response** (Δ only a few units) | Thick cover; the sign differs in different places and the changes cancel each other out; the body is poorly grounded | Lower the threshold `−`; view `S`; try detection `M` "decrease only" / "increase only"; compare resistors (a separate experiment) |
| Program: "No frames from Arduino" | Sketch not uploaded, Serial Monitor open, wrong port | Close the Serial Monitor; re-upload the sketch; `--list` and `--port` |
| Program: "No access to the port" (Linux) | User is not in the `dialout` group | `sudo usermod -a -G dialout $USER`, log in again |

---

## 4. Program keys

| Key | Action |
|---|---|
| `C` | recalibrate (don't touch for ~1–2 s) |
| `S` | view: magnitude `|Δ|` / signed (red = increase, blue = decrease) |
| `M` | what counts as a touch: any change / increase only / decrease only |
| `+` / `−` or the slider with the mouse | touch threshold (set automatically after calibration = 5 × noise) |
| `D` | drawing mode; `Space` clears the canvas |
| `R` | record a measurement to CSV: enter a label, `↑`/`↓` changes the number of frames N, `Enter` — start; `R` while recording — stop |
| `[` / `]` | less / more averaging on the Arduino (1…64) |
| `,` / `.` | shorter / longer delay after switching rows (±10 µs, with Shift ±100) |
| `P` | pause the Arduino |
| `G` | show / hide the copper strips on the map |
| left / right click | select a node for diagnostics / return to automatic selection |
| `F` | full screen |
| `H` | in-window help |
| `Esc` / `Q` | quit |

Keys also work with a non-Latin (e.g. Ukrainian) keyboard layout (the program looks at the physical key).

**What's on the screen.** On the left is the grid to scale (12 mm pitch; x — along a row, from the centre
of column C1; y — from the centre of row R1). The cells show Δ = V − B in ADC units
(1 unit ≈ 4.9 mV). White circles are fingers with a trail over the last second. On the right:
frame rate, threshold, finger coordinates (mm and fractional node indices, 3×3 centre of mass),
raw V, baseline B and noise of the selected node, the noise map σ, and warnings.

**How the baseline works.** The first 30 frames are calibration (B = mean). After that, when there is no touch,
B slowly follows V (compensating for drift). During a touch, for ~15 frames after it, and
**while recording**, the baseline does not change.

---

## 5. Experiments and plots

1. Remove your hand → `C` → place the object (cover, pencil, spoon…) → `R`.
2. Enter a label, e.g. `cover 1 mm`, `pencil`, `resistor 470k`, and press `Enter`.
3. The file appears in `data/`, e.g. `data/2026-12-09_14-30-05_cover_1_mm.csv`
   (it contains the time, the label, all V and all Δ for every frame). The screen shows mean Δ ± σ at the node with the maximum.
4. Repeat for other labels (it's best to repeat each measurement 2–3 times; identical labels are merged).

Plot for the report:
```
cd viewer
python plot_results.py                                        # all files in data/, points per label
python plot_results.py --x --xlabel "Cover thickness, mm"     # number from the label -> x axis
python plot_results.py ../data/*pencil*.csv ../data/*spoon*.csv ../data/*finger*.csv
python plot_results.py --node R3C4                            # the same node for all labels
python plot_results.py --err sem                              # standard error of the mean σ/√N instead of σ
```
The script saves a PNG and a `summary_...csv` table in `data/` and prints the table in the terminal.
**σ** shows how much the signal "jitters" (noise). **σ/√N** is the standard error of the mean; it is
usually what goes on the plot as the measurement uncertainty.

---

## 6. Changing the matrix size

At the top of the firmware: `NR` (rows, up to 16) and `NC` (columns). The Uno has only 6 analog inputs
(A0–A5), so `NC` > 6 requires a different board. The computer program learns the size by itself
from the `I,...` line.

## 7. Protocol (for reference)

Serial 115200. Arduino → PC: `F,<millis>,v00,...,v55` (raw averaged values 0–1023,
row by row), `I,NR,NC,avg,delay_us`, lines starting with `#` are comments.
PC → Arduino: `a<number>\n`, `d<number>\n`, `p\n`, `i\n`.
