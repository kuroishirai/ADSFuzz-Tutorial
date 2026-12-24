"""Top-down animation of a run (trace.json.gz) -> MP4.

    adsfuzz animate /data/runs/<run>            -> <run>/topdown.mp4

Works for every backend (lite / SS2 / AWSIM).  The view follows the ego.
"""
from __future__ import annotations

import gzip
import json
import math
from pathlib import Path


def _box(x, y, yaw, L, W):
    c, s = math.cos(yaw), math.sin(yaw)
    return [(x + c * dx - s * dy, y + s * dx + c * dy)
            for dx, dy in ((L / 2, W / 2), (L / 2, -W / 2), (-L / 2, -W / 2), (-L / 2, W / 2))]


def animate_run(run_dir: str, out: str | None = None, fps: int = 10, view_m: float = 70.0,
                speedup: float = 1.0) -> Path:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.animation import FFMpegWriter
    from matplotlib.patches import Polygon

    from .map.lanelet2 import load_map
    from .scenic_ss2.mapapi import default_map_path

    d = Path(run_dir)
    trace = json.load(gzip.open(d / "trace.json.gz"))
    map_path = trace.get("params", {}).get("lanelet2_map") or default_map_path()
    if not Path(map_path).exists():
        map_path = default_map_path()
    m = load_map(map_path)
    frames = trace["frames"]
    if not frames:
        raise ValueError("empty trace")
    dims = {n: e.get("dims", {}) for n, e in trace.get("entities", {}).items()}
    dt = trace.get("dt", 0.05)
    stride = max(1, int(round(speedup / (fps * dt))))

    fig, ax = plt.subplots(figsize=(8, 8))
    ax.set_aspect("equal")
    for l in m.lanelets.values():
        color = "#d9d9d9" if l.subtype == "road" else "#f2e2b8" if l.subtype == "crosswalk" else None
        if color:
            ax.fill(*zip(*l.polygon), color=color, lw=0, zorder=0)
    # signals: colour the stop lines by state
    stop_lines = {tl.id: tl.stop_line for tl in m.traffic_lights.values() if tl.stop_line}
    sig_artists = {sid: ax.plot(*zip(*pts), lw=4, color="gray", zorder=1)[0]
                   for sid, pts in stop_lines.items()}
    palette = {"ego": "#d62728", "vehicle": "#1f77b4", "pedestrian": "#2ca02c", "misc": "#8c564b"}
    kinds = {n: e.get("kind", "misc") for n, e in trace.get("entities", {}).items()}
    patches, labels = {}, {}
    trail_x, trail_y = [], []
    dots: dict = {}
    (trail,) = ax.plot([], [], color=palette["ego"], lw=1.5, alpha=0.6, zorder=2)
    title = ax.set_title("")
    sig_color = {"red": "#e41a1c", "yellow": "#ffbf00", "amber": "#ffbf00", "green": "#4daf4a"}

    out_path = Path(out) if out else d / "topdown.mp4"
    writer = FFMpegWriter(fps=fps, bitrate=2500)
    with writer.saving(fig, str(out_path), dpi=100):
        for f in frames[::stride]:
            ents = f["ents"]
            for n, e in ents.items():
                dd = dims.get(n, {})
                L = dd.get("length", 0.6 if kinds.get(n) == "pedestrian" else 4.5)
                W = dd.get("width", 0.6 if kinds.get(n) == "pedestrian" else 2.0)
                pts = _box(e["x"], e["y"], e["yaw"], L, W)
                if n not in patches:
                    patches[n] = Polygon(pts, closed=True, zorder=3,
                                         color=palette.get(kinds.get(n, "misc"), "#555555"))
                    ax.add_patch(patches[n])
                    labels[n] = ax.text(e["x"], e["y"], n, fontsize=8, zorder=4)
                    if kinds.get(n) == "pedestrian":
                        # a 0.6 m box is a dot at this scale: add a marker so people can be seen
                        (dots[n],) = ax.plot([], [], "o", ms=9, color=palette["pedestrian"],
                                             mec="white", mew=1.2, zorder=5)
                if n in dots:
                    dots[n].set_data([e["x"]], [e["y"]])
                    dots[n].set_visible(True)
                patches[n].set_xy(pts)
                patches[n].set_visible(True)
                labels[n].set_position((e["x"] + 1.5, e["y"] + 1.5))
                labels[n].set_text(f"{n} {e.get('speed', 0):.1f}m/s")
                labels[n].set_visible(True)
            for n in patches:
                if n not in ents:
                    patches[n].set_visible(False)
                    labels[n].set_visible(False)
                    if n in dots:
                        dots[n].set_visible(False)
            for sid, art in sig_artists.items():
                st = str(f.get("sig", {}).get(str(sid), f.get("sig", {}).get(sid, "")))
                art.set_color(next((c for k, c in sig_color.items() if k in st), "gray"))
            ego = ents.get("ego")
            if ego:
                trail_x.append(ego["x"])
                trail_y.append(ego["y"])
                trail.set_data(trail_x, trail_y)
                ax.set_xlim(ego["x"] - view_m / 2, ego["x"] + view_m / 2)
                ax.set_ylim(ego["y"] - view_m / 2, ego["y"] + view_m / 2)
            st = f.get("ego", {})
            col = " COLLISION" if f.get("col") else ""
            title.set_text(f"t={f['t']:5.1f}s  ego {ego.get('speed', 0) if ego else 0:4.1f} m/s  "
                           f"{st.get('action', '')}  MRM={st.get('mrm_state', '')}{col}")
            writer.grab_frame()
    plt.close(fig)
    return out_path
