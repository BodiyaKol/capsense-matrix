#!/usr/bin/env python3
"""Plot "mean Δ ± error" per label from CSV files recorded with the R key.

Examples:
    python plot_results.py                       # all CSV files in data/
    python plot_results.py --x --xlabel "Cover thickness, mm"
                                                 # number from the label -> x axis (Δ(thickness))
    python plot_results.py ../data/*spoon*.csv ../data/*pencil*.csv --node R3C4
    python plot_results.py --err sem             # standard error of the mean instead of σ

For each label the node with the largest |mean Δ| is used (or --node for all).
Error: --err std (σ of frames, noise, default) or --err sem (σ/√N).
"""
import argparse
import csv
import datetime
import re
import sys
from collections import OrderedDict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
COLOR = "#257de0"


def read_csv(path):
    """Returns {label: list of D-arrays (n_nodes,)}, node_names."""
    out = OrderedDict()
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.reader(f)
        header = next(rd)
        d_idx = [i for i, h in enumerate(header) if h.startswith("D_")]
        names = [header[i][2:] for i in d_idx]
        li = header.index("label")
        for row in rd:
            if len(row) < len(header):
                continue
            out.setdefault(row[li], []).append([float(row[i]) for i in d_idx])
    return out, names


def parse_node(s, names):
    m = re.fullmatch(r"\s*[Rr]?(\d+)\s*[,·\s]?\s*[Cc]?(\d+)\s*", s)
    if not m:
        sys.exit(f"Cannot parse --node {s!r}. Example: R3C4 or 3,4")
    name = f"R{int(m.group(1))}C{int(m.group(2))}"
    if name not in names:
        sys.exit(f"Node {name} is not in the files ({names[0]}…{names[-1]})")
    return names.index(name)


def first_number(label):
    m = re.search(r"[-+]?\d+(?:[.,]\d+)?", label)
    return float(m.group(0).replace(",", ".")) if m else None


def main():
    ap = argparse.ArgumentParser(description="Plot of mean Δ ± error per label")
    ap.add_argument("inputs", nargs="*", help="CSV files or folders (default: data/)")
    ap.add_argument("--node", help="one node for all labels, e.g. R3C4")
    ap.add_argument("--err", choices=["std", "sem"], default="std",
                    help="std = σ of frames (noise), sem = standard error of the mean σ/√N")
    ap.add_argument("--abs", action="store_true", help="plot |Δ| instead of signed Δ")
    ap.add_argument("--x", action="store_true",
                    help="take the number from the label as x (e.g. \"cover 1 mm\" -> 1)")
    ap.add_argument("--xlabel", default=None, help="x axis label")
    ap.add_argument("--title", default="", help="plot title")
    ap.add_argument("--out", help="PNG file (default: data/plot_<time>.png)")
    ap.add_argument("--show", action="store_true", help="also open a window with the plot")
    args = ap.parse_args()

    paths = []
    for p in (args.inputs or [str(ROOT / "data")]):
        p = Path(p)
        paths += sorted(p.glob("*.csv")) if p.is_dir() else [p]
    paths = [p for p in paths if not p.name.startswith("summary_")]
    if not paths:
        sys.exit("No CSV files found. First record some measurements with the R key in touch_viewer.py")

    data, names = OrderedDict(), None
    for p in paths:
        d, nm = read_csv(p)
        if names is None:
            names = nm
        elif nm != names:
            print(f"Skipping {p.name}: different matrix size")
            continue
        for lab, rows in d.items():
            data.setdefault(lab, []).extend(rows)
    if not data:
        sys.exit("The files contain no frames.")

    fixed = parse_node(args.node, names) if args.node else None
    rows = []
    for lab, frames in data.items():
        arr = np.array(frames)
        if args.abs:
            arr = np.abs(arr)
        mean = arr.mean(axis=0)
        k = fixed if fixed is not None else int(np.argmax(np.abs(mean)))
        n = arr.shape[0]
        sd = float(arr[:, k].std(ddof=1)) if n > 1 else 0.0
        rows.append({"label": lab, "node": names[k], "n": n, "mean": float(mean[k]),
                     "std": sd, "sem": sd / np.sqrt(n), "x": first_number(lab)})

    if args.x:
        missing = [r["label"] for r in rows if r["x"] is None]
        if missing:
            sys.exit(f"These labels have no number for --x: {missing}")
        rows.sort(key=lambda r: r["x"])

    # table to the console + summary CSV
    print(f"{'label':30s} {'node':7s} {'N':>5s} {'mean Δ':>10s} {'σ':>7s} {'σ/√N':>7s}")
    for r in rows:
        print(f"{r['label'][:30]:30s} {r['node']:7s} {r['n']:5d} {r['mean']:10.2f} "
              f"{r['std']:7.2f} {r['sem']:7.2f}")

    import matplotlib
    if not args.show:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 11,
                         "axes.spines.top": False, "axes.spines.right": False,
                         "axes.edgecolor": "#666666", "axes.labelcolor": "#191919",
                         "xtick.color": "#666666", "ytick.color": "#666666"})
    fig, ax = plt.subplots(figsize=(max(6.0, 1.2 * len(rows) + 2), 4.5), dpi=150)
    y = [r["mean"] for r in rows]
    e = [r[args.err] for r in rows]
    if args.x:
        xs = [r["x"] for r in rows]
        ax.errorbar(xs, y, yerr=e, color=COLOR, lw=2, marker="o", ms=8, capsize=5,
                    capthick=1.5, elinewidth=1.5, markeredgecolor="white", markeredgewidth=2)
        ax.set_xlabel(args.xlabel or "value from label")
    else:
        xs = np.arange(len(rows))
        ax.errorbar(xs, y, yerr=e, color=COLOR, lw=0, marker="o", ms=9, capsize=6,
                    capthick=1.5, elinewidth=1.5, markeredgecolor="white", markeredgewidth=2)
        ax.set_xticks(xs)
        ax.set_xticklabels([f"{r['label']}\n{r['node']}, N={r['n']}" for r in rows])
        ax.set_xlim(-0.6, len(rows) - 0.4)
        if args.xlabel:
            ax.set_xlabel(args.xlabel)
    lo = min(m - s for m, s in zip(y, e))
    hi = max(m + s for m, s in zip(y, e))
    if lo < 0 < hi or not args.abs:
        ax.axhline(0, color="#999999", lw=1, zorder=0)
    ax.grid(axis="y", color="#e6e6e6", lw=0.8)
    ax.set_axisbelow(True)
    q = "|Δ|" if args.abs else "Δ = V − B"
    errname = "σ of frames" if args.err == "std" else "standard error of the mean σ/√N"
    ax.set_ylabel(f"{q}, ADC units")
    node_txt = f"node {names[fixed]}" if fixed is not None else "node with max |Δ| for each label"
    ax.set_title(args.title or f"Mean {q} ± {errname}\n{node_txt}", fontsize=11,
                 loc="left", color="#191919")
    fig.tight_layout()

    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    out = Path(args.out) if args.out else ROOT / "data" / f"plot_{stamp}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out)
    summ = out.with_name(f"summary_{out.stem}.csv")
    with open(summ, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["label", "x", "node", "n", "mean_delta", "std", "sem"])
        for r in rows:
            w.writerow([r["label"], r["x"], r["node"], r["n"], f"{r['mean']:.3f}",
                        f"{r['std']:.3f}", f"{r['sem']:.3f}"])
    print(f"Plot: {out}\nTable: {summ}")
    if args.show:
        plt.show()


if __name__ == "__main__":
    main()
