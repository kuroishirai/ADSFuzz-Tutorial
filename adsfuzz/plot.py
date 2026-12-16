"""Render a run trace (trace.json.gz) as a PNG: lanelets, trajectories, collisions.

    adsfuzz plot /data/runs/ss2/failures/<hash>            -> <dir>/trajectory.png
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path


def plot_run(run_dir: str, out: str | None = None, margin: float = 40.0) -> Path:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection

    from .map.lanelet2 import load_map
    from .scenic_ss2.mapapi import default_map_path

    d = Path(run_dir)
    trace = json.load(gzip.open(d / "trace.json.gz"))
    res = json.loads((d / "result.json").read_text()) if (d / "result.json").exists() else {}
    map_path = trace.get("params", {}).get("lanelet2_map") or default_map_path()
    if not Path(map_path).exists():
        map_path = default_map_path()
    m = load_map(map_path)
    frames = trace["frames"]

    tracks: dict = {}
    for f in frames:
        for n, e in f["ents"].items():
            tracks.setdefault(n, []).append((f["t"], e["x"], e["y"], e.get("speed", 0.0)))
    xs = [p[1] for tr in tracks.values() for p in tr]
    ys = [p[2] for tr in tracks.values() for p in tr]
    x0, x1, y0, y1 = min(xs) - margin, max(xs) + margin, min(ys) - margin, max(ys) + margin

    fig, (ax, axv) = plt.subplots(1, 2, figsize=(15, 7), gridspec_kw={"width_ratios": [1.3, 1]})
    for l in m.lanelets.values():
        bx0, by0, bx1, by1 = l.bbox
        if bx1 < x0 or bx0 > x1 or by1 < y0 or by0 > y1:
            continue
        color = "#d9d9d9" if l.subtype == "road" else "#f2e2b8" if l.subtype == "crosswalk" else "#eeeeee"
        ax.fill(*zip(*l.polygon), color=color, lw=0)
        ax.plot(*zip(*l.left), color="#bbbbbb", lw=0.4)
        ax.plot(*zip(*l.right), color="#bbbbbb", lw=0.4)
    palette = ["#d62728", "#1f77b4", "#2ca02c", "#9467bd", "#ff7f0e", "#8c564b", "#17becf"]
    for i, (n, tr) in enumerate(sorted(tracks.items(), key=lambda kv: kv[0] != "ego")):
        c = palette[i % len(palette)]
        pts = [(p[1], p[2]) for p in tr]
        ax.add_collection(LineCollection([pts], colors=c, linewidths=2.5 if n == "ego" else 1.6))
        ax.plot(*pts[0], "o", color=c, ms=6)
        ax.annotate(n, pts[0], color=c, fontsize=9, xytext=(4, 4), textcoords="offset points")
        axv.plot([p[0] for p in tr], [p[3] for p in tr], color=c, label=n, lw=2 if n == "ego" else 1.2)
    for f in frames:
        if f.get("col"):
            e = f["ents"].get("ego")
            if e:
                ax.plot(e["x"], e["y"], "X", color="black", ms=14)
                axv.axvline(f["t"], color="black", ls="--", lw=1)
            break
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    ax.set_aspect("equal")
    kinds = ", ".join(v["kind"] for v in res.get("violations", [])) or "none"
    ax.set_title(f"{d.name}  backend={trace.get('backend')}  violations: {kinds}", fontsize=10)
    axv.set_xlabel("time [s]")
    axv.set_ylabel("speed [m/s]")
    axv.legend(fontsize=8)
    axv.grid(alpha=0.3)
    mtr = res.get("metrics", {})
    if mtr:
        axv.set_title("min_dist={:.2f} m  min_ttc={:.2f} s  max_decel={:.2f} m/s2".format(
            mtr.get("min_dist", 0), mtr.get("min_ttc", 0), mtr.get("max_decel", 0)), fontsize=10)
    fig.tight_layout()
    out_path = Path(out) if out else d / "trajectory.png"
    fig.savefig(out_path, dpi=110)
    plt.close(fig)
    return out_path
