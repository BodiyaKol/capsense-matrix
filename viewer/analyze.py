#!/usr/bin/env python3
"""Report analysis of CSV files recorded with the R key (complements plot_results.py).

    python analyze.py noise   ../data/*_noise.csv            # σ per node, median, fps
    python analyze.py snr     --noise ../data/*_noise.csv ../data/*_pt_*.csv
    python analyze.py heatmap ../data/*_touch_R1C1.csv       # mean Δ map 6×6
    python analyze.py points  ../data/*_pt_*.csv             # coordinate error (label "pt x18 y6")
    python analyze.py swipe   ../data/*_swipe_*.csv          # Δ vs time along the swipe line

PNG files and tables are written to data/ next to the CSV files.
"""
import argparse
import csv
import re
import sys
from pathlib import Path

import numpy as np

from processing import PITCH_MM, find_touches

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data"
BLUE, RED, GREY = "#257de0", "#e0452f", "#999999"
QUANT = 1 / np.sqrt(12)        # σ of ADC quantization, ADC units


def load(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [r for r in csv.reader(f)]
    h, rows = rows[0], [r for r in rows[1:] if len(r) == len(rows[0])]
    d = [i for i, x in enumerate(h) if x.startswith("D_")]
    names = [h[i][2:] for i in d]
    nr = max(int(re.match(r"R(\d+)", n).group(1)) for n in names)
    nc = len(names) // nr
    D = np.array([[float(r[i]) for i in d] for r in rows]).reshape(-1, nr, nc)
    col = lambda k: np.array([float(r[h.index(k)]) for r in rows])
    return {"D": D, "t": col("time_s"), "ms": col("frame_ms"), "label": rows[0][h.index("label")],
            "avg": rows[0][h.index("avg")], "delay": rows[0][h.index("delay_us")],
            "name": Path(path).stem}


def plt_setup():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 11,
                         "axes.spines.top": False, "axes.spines.right": False})
    return plt


def grid_plot(ax, M, title, cmap, vmin=None, vmax=None, fmt="{:.1f}"):
    nr, nc = M.shape
    im = ax.imshow(M, cmap=cmap, vmin=vmin, vmax=vmax)
    ax.set_xticks(range(nc), [f"C{c+1}" for c in range(nc)])
    ax.set_yticks(range(nr), [f"R{r+1}" for r in range(nr)])
    lim = max(abs(M.min()), abs(M.max())) or 1
    for r in range(nr):
        for c in range(nc):
            dark = abs(M[r, c]) > 0.6 * lim if vmin is not None and vmin < 0 else \
                (M[r, c] - (vmin or M.min())) > 0.6 * ((vmax or M.max()) - (vmin or M.min()))
            ax.text(c, r, fmt.format(M[r, c]), ha="center", va="center", fontsize=9,
                    color="white" if dark else "black")
    ax.set_title(title, loc="left", fontsize=11)
    return im


def noise_sigma(rec):
    return rec["D"].std(axis=0, ddof=1)


# ---------- commands ----------
def cmd_noise(a):
    plt = plt_setup()
    for p in a.files:
        rec = load(p)
        s = noise_sigma(rec)
        ms = rec["ms"]
        fps = (len(ms) - 1) / (ms[-1] - ms[0]) * 1000
        print(f"\n{rec['name']}  (N = {len(ms)}, avg = {rec['avg']}, delay = {rec['delay']} µs)")
        print("σ per node, ADC units:")
        print(np.array2string(s, precision=2, suppress_small=True))
        print(f"median σ = {np.median(s):.2f}, mean σ = {s.mean():.2f}, max σ = {s.max():.2f}  "
              f"(quantization limit 1/√12 = {QUANT:.2f})")
        print(f"frames/s = {fps:.1f}  (frame period {1000 / fps:.1f} ms)")
        fig, ax = plt.subplots(figsize=(5.6, 4.8), dpi=150)
        im = grid_plot(ax, s, f"Noise σ, ADC units — {rec['label']}\n"
                       f"median {np.median(s):.2f}, N = {len(ms)}", "Greens", 0, max(s.max(), 1e-9),
                       "{:.2f}")
        fig.colorbar(im, ax=ax, shrink=0.8)
        fig.tight_layout()
        out = OUT / f"noise_map_{rec['name']}.png"
        fig.savefig(out)
        print(f"Plot: {out}")


def cmd_snr(a):
    noise = load(a.noise)
    s = noise_sigma(noise)
    med = float(np.median(s))
    print(f"Noise from {noise['name']}: median σ = {med:.2f}\n")
    print(f"{'label':22s} {'node':6s} {'mean Δ':>8s} {'σ touch':>8s} {'σ noise':>8s} "
          f"{'SNR(node)':>10s} {'SNR(median)':>12s} {'sign':>9s}")
    rows = []
    for p in a.files:
        rec = load(p)
        m = rec["D"].mean(axis=0)
        r, c = np.unravel_index(int(np.argmax(np.abs(m))), m.shape)
        sd = float(rec["D"][:, r, c].std(ddof=1))
        sn = max(float(s[r, c]), QUANT)       # σ = 0 means below one ADC step
        row = [rec["label"], f"R{r+1}C{c+1}", m[r, c], sd, float(s[r, c]),
               abs(m[r, c]) / sn, abs(m[r, c]) / max(med, QUANT),
               "increase" if m[r, c] > 0 else "decrease"]
        rows.append(row)
        print(f"{row[0][:22]:22s} {row[1]:6s} {row[2]:+8.1f} {row[3]:8.2f} {row[4]:8.2f} "
              f"{row[5]:10.0f} {row[6]:12.0f} {row[7]:>9s}")
    print(f"\nσ noise = 0 is replaced by the quantization limit {QUANT:.2f} for SNR(node).")
    out = OUT / "snr_table.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["label", "node", "mean_delta", "std_touch", "std_noise", "snr_node",
                    "snr_median_noise", "sign"])
        for r in rows:
            w.writerow([r[0], r[1], f"{r[2]:.2f}", f"{r[3]:.2f}", f"{r[4]:.2f}", f"{r[5]:.1f}",
                        f"{r[6]:.1f}", r[7]])
    print(f"Table: {out}")


def cmd_heatmap(a):
    plt = plt_setup()
    for p in a.files:
        rec = load(p)
        m = rec["D"].mean(axis=0)
        lim = float(np.abs(m).max()) or 1
        fig, ax = plt.subplots(figsize=(5.8, 4.8), dpi=150)
        im = grid_plot(ax, m, f"Mean Δ, ADC units — {rec['label']}\nN = {len(rec['D'])}",
                       "RdBu_r", -lim, lim, "{:+.0f}")
        fig.colorbar(im, ax=ax, shrink=0.8, label="Δ (red ↑, blue ↓)")
        fig.tight_layout()
        out = OUT / f"heatmap_{rec['name']}.png"
        fig.savefig(out)
        print(f"Plot: {out}")


def cmd_points(a):
    plt = plt_setup()
    res = []
    for p in a.files:
        rec = load(p)
        mt = re.search(r"x\s*([-\d.]+)\D+y\s*([-\d.]+)", rec["label"])
        if not mt:
            print(f"Skipping {rec['name']}: label needs 'x.. y..' (e.g. 'pt x18 y6')")
            continue
        x0, y0 = float(mt.group(1)), float(mt.group(2))
        xs, ys = [], []
        for D in rec["D"]:
            tc = find_touches(np.abs(D), a.threshold)
            if tc:
                xs.append(tc[0]["x_mm"])
                ys.append(tc[0]["y_mm"])
        if not xs:
            print(f"{rec['label']}: no touch above threshold {a.threshold}")
            continue
        x, y = float(np.mean(xs)), float(np.mean(ys))
        peak = float(np.abs(rec["D"].mean(axis=0)).max())
        res.append({"label": rec["label"], "x0": x0, "y0": y0, "x": x, "y": y,
                    "sx": float(np.std(xs)), "sy": float(np.std(ys)), "err": np.hypot(x - x0, y - y0),
                    "frames": len(xs), "n": len(rec["D"]), "peak": peak})
    if not res:
        sys.exit("No points.")
    print(f"{'label':16s} {'true x,y':>12s} {'measured x,y':>14s} {'spread':>10s} "
          f"{'error, mm':>9s} {'peak Δ':>7s} {'frames':>7s}")
    for r in res:
        print(f"{r['label'][:16]:16s} {r['x0']:5.0f},{r['y0']:5.0f}  {r['x']:6.1f},{r['y']:6.1f}  "
              f"±{r['sx']:3.1f},{r['sy']:3.1f}  {r['err']:9.1f} {r['peak']:7.0f} "
              f"{r['frames']:3d}/{r['n']}")
    errs = np.array([r["err"] for r in res])
    on = [r["err"] for r in res if r["x0"] % PITCH_MM == 0 and r["y0"] % PITCH_MM == 0]
    off = [r["err"] for r in res if not (r["x0"] % PITCH_MM == 0 and r["y0"] % PITCH_MM == 0)]
    print(f"\nMean error = {errs.mean():.1f} mm, max = {errs.max():.1f} mm, "
          f"RMS = {np.sqrt((errs ** 2).mean()):.1f} mm  (threshold {a.threshold})")
    if on and off:
        print(f"  on nodes: {np.mean(on):.1f} mm ({len(on)} pts);  "
              f"between nodes: {np.mean(off):.1f} mm ({len(off)} pts)")
    out = OUT / "points_table.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["label", "x_true_mm", "y_true_mm", "x_meas_mm", "y_meas_mm", "sx_mm", "sy_mm",
                    "error_mm", "peak_delta", "frames_with_touch", "frames"])
        for r in res:
            w.writerow([r["label"], r["x0"], r["y0"], f"{r['x']:.2f}", f"{r['y']:.2f}",
                        f"{r['sx']:.2f}", f"{r['sy']:.2f}", f"{r['err']:.2f}", f"{r['peak']:.1f}",
                        r["frames"], r["n"]])
    fig, ax = plt.subplots(figsize=(6, 6), dpi=150)
    g = np.arange(0, 6) * PITCH_MM
    for v in g:
        ax.axvline(v, color="#c87d3c", lw=3, alpha=0.25)
        ax.axhline(v, color="#c87d3c", lw=3, alpha=0.25)
    for r in res:
        ax.annotate("", (r["x"], r["y"]), (r["x0"], r["y0"]),
                    arrowprops=dict(arrowstyle="->", color=GREY, lw=1.2))
    ax.scatter([r["x0"] for r in res], [r["y0"] for r in res], s=70, facecolors="none",
               edgecolors="black", lw=1.5, label="true point", zorder=3)
    ax.scatter([r["x"] for r in res], [r["y"] for r in res], s=45, color=BLUE,
               label="measured (mean)", zorder=4)
    for r in res:
        ax.text(r["x0"] + 1.5, r["y0"] - 1.5, f"{r['err']:.1f}", fontsize=8, color="#444444")
    ax.set_xlim(-8, 68)
    ax.set_ylim(68, -8)                     # y grows downwards like on the screen (R1 on top)
    ax.set_aspect("equal")
    ax.set_xlabel("x, mm (from centre of C1)")
    ax.set_ylabel("y, mm (from centre of R1)")
    ax.set_title(f"Coordinate accuracy: mean error {errs.mean():.1f} mm", loc="left", fontsize=11)
    ax.legend(loc="lower left", fontsize=9, framealpha=0.9)
    fig.tight_layout()
    png = OUT / "points_accuracy.png"
    fig.savefig(png)
    print(f"Table: {out}\nPlot: {png}")


def cmd_swipe(a):
    plt = plt_setup()
    for p in a.files:
        rec = load(p)
        D, t = rec["D"], rec["t"]
        nr, nc = D.shape[1:]
        mcol = re.search(r"column\D*(\d+)", rec["label"], re.I)
        mrow = re.search(r"row\D*(\d+)", rec["label"], re.I)
        if mcol:
            k = int(mcol.group(1)) - 1
            lines = {f"R{r+1}C{k+1}": D[:, r, k] for r in range(nr)}
            along, axis_name = "row", "R"
        elif mrow:
            k = int(mrow.group(1)) - 1
            lines = {f"R{k+1}C{c+1}": D[:, k, c] for c in range(nc)}
            along, axis_name = "column", "C"
        else:
            print(f"Skipping {rec['name']}: label needs 'column N' or 'row N'")
            continue
        flat = np.abs(D).reshape(len(D), -1)
        top = flat.argmax(axis=1)
        top_r, top_c = top // nc, top % nc
        thr = a.threshold
        active = (flat > thr).sum(axis=1)

        fig, axs = plt.subplots(3, 1, figsize=(9, 8.5), dpi=150, sharex=True,
                                gridspec_kw={"height_ratios": [3, 2, 1.4]})
        cmap = plt.get_cmap("viridis")
        for i, (name, y) in enumerate(lines.items()):
            axs[0].plot(t, y, lw=1.6, color=cmap(i / max(1, len(lines) - 1)), label=name)
        axs[0].axhline(0, color=GREY, lw=0.8)
        axs[0].set_ylabel("Δ, ADC units")
        axs[0].legend(ncol=6, fontsize=8, loc="upper right")
        axs[0].set_title(f"{rec['label']}: Δ of the nodes on the swipe line", loc="left",
                         fontsize=11)
        idx = top_r if along == "row" else top_c
        other = top_c if along == "row" else top_r
        on_line = other == k
        axs[1].step(t, idx + 1, where="mid", color=GREY, lw=1)
        axs[1].scatter(t[on_line], idx[on_line] + 1, s=10, color=BLUE, label="on the line",
                       zorder=3)
        axs[1].scatter(t[~on_line], idx[~on_line] + 1, s=14, color=RED, label="off the line",
                       zorder=3)
        axs[1].set_yticks(range(1, (nr if along == "row" else nc) + 1),
                          [f"{axis_name}{i}" for i in range(1, (nr if along == "row" else nc) + 1)])
        axs[1].invert_yaxis()
        axs[1].set_ylabel("node with max |Δ|")
        axs[1].legend(fontsize=8, loc="upper right")
        axs[2].plot(t, active, color=BLUE, lw=1.4)
        axs[2].set_ylabel(f"nodes |Δ|>{thr:g}")
        axs[2].set_xlabel("time, s")
        for ax in axs:
            ax.grid(color="#e6e6e6", lw=0.8)
            ax.set_axisbelow(True)
        fig.tight_layout()
        out = OUT / f"swipe_{rec['name']}.png"
        fig.savefig(out)
        jumps = int((np.abs(np.diff(idx)) > 0).sum())
        back = int((np.diff(idx) < 0).sum())
        print(f"{rec['label']}: {len(t)} frames, {t[-1]:.1f} s; max moved {jumps} times "
              f"({back} backwards); off the line in {int((~on_line).sum())} frames; "
              f"up to {active.max()} nodes above {thr:g} at once")
        print(f"Plot: {out}")


def main():
    ap = argparse.ArgumentParser(description="Analysis of recorded CSV files")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("noise", help="σ per node, median, frames/s")
    s.add_argument("files", nargs="+")
    s = sub.add_parser("snr", help="SNR table for touch recordings")
    s.add_argument("--noise", required=True, help="noise CSV (no touch)")
    s.add_argument("files", nargs="+")
    s = sub.add_parser("heatmap", help="mean Δ map 6×6")
    s.add_argument("files", nargs="+")
    s = sub.add_parser("points", help="coordinate error from labels 'pt x.. y..'")
    s.add_argument("files", nargs="+")
    s.add_argument("--threshold", type=float, default=8.0, help="touch threshold, ADC units")
    s = sub.add_parser("swipe", help="Δ vs time for 'swipe column N' / 'swipe row N'")
    s.add_argument("files", nargs="+")
    s.add_argument("--threshold", type=float, default=8.0, help="threshold for counting nodes")
    a = ap.parse_args()
    {"noise": cmd_noise, "snr": cmd_snr, "heatmap": cmd_heatmap, "points": cmd_points,
     "swipe": cmd_swipe}[a.cmd](a)


if __name__ == "__main__":
    main()
