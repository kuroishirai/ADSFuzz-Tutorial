"""Mutations of the HD map handed to the ADS (``map`` fuzz target).

The simulator (SS2 / AWSIM) and the oracles keep the original map -- that is the
real world.  Autoware gets a mutated copy, i.e. its map no longer matches the
world (construction, outdated map, mis-registered point cloud ...).

Operations (``ops`` list, applied in order)::

  {"op": "speed_limit", "scale": 0.3..2.0, "scope": "route" | "all"}
  {"op": "drop_signal", "k": int}        # remove the k-th traffic light on the route
  {"op": "move_stop_line", "k": int, "d": m}   # shift a stop line along the lane
  {"op": "warp", "s": m, "amp": m, "radius": m, "angle": deg}
                                         # bend the road geometry around route point s
  {"op": "pcd_shift", "dx": m, "dy": m, "dz": m}   # whole point-cloud map offset (NDT)
  {"op": "pcd_drop", "s": m, "radius": m}          # remove points around route point s

The point-cloud ops only matter when Autoware localises with NDT (AWSIM); in the
SS2 setup localisation is simulated.
"""
from __future__ import annotations

import math
import os
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

M_PER_DEG = 111_320.0


def _tags(el) -> Dict[str, ET.Element]:
    return {t.get("k"): t for t in el.findall("tag")}


class OsmMap:
    def __init__(self, path: str):
        self.tree = ET.parse(path)
        self.root = self.tree.getroot()
        self.nodes = {int(n.get("id")): n for n in self.root.findall("node")}
        self.ways = {int(w.get("id")): w for w in self.root.findall("way")}
        self.rels = {int(r.get("id")): r for r in self.root.findall("relation")}

    # node coordinates are kept in local_x/local_y (used by Autoware) AND lat/lon
    def xy(self, nid: int) -> Tuple[float, float]:
        t = _tags(self.nodes[nid])
        return float(t["local_x"].get("v")), float(t["local_y"].get("v"))

    def move(self, nid: int, dx: float, dy: float) -> None:
        n = self.nodes[nid]
        t = _tags(n)
        if "local_x" in t:
            t["local_x"].set("v", f"{float(t['local_x'].get('v')) + dx:.4f}")
            t["local_y"].set("v", f"{float(t['local_y'].get('v')) + dy:.4f}")
        lat = float(n.get("lat"))
        n.set("lat", repr(lat + dy / M_PER_DEG))
        n.set("lon", repr(float(n.get("lon")) + dx / (M_PER_DEG * math.cos(math.radians(lat)))))

    def write(self, path: str) -> None:
        self.tree.write(path, encoding="UTF-8", xml_declaration=True)


def _route_pose(route_poly: Sequence[Tuple[float, float]], s: float):
    acc = 0.0
    for a, b in zip(route_poly, route_poly[1:]):
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        if acc + L >= s:
            t = (s - acc) / (L or 1e-9)
            return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, math.atan2(b[1] - a[1], b[0] - a[0])
        acc += L
    a, b = route_poly[-2], route_poly[-1]
    return b[0], b[1], math.atan2(b[1] - a[1], b[0] - a[0])


def mutate_lanelet2(src: str, dst: str, ops: List[dict], route_lanelets: Sequence[int],
                    route_poly: Sequence[Tuple[float, float]], route_signals: Sequence[int]) -> List[str]:
    """Write a mutated copy of ``src`` (lanelet2_map.osm) to ``dst``; return a log of what changed."""
    m = OsmMap(src)
    log: List[str] = []
    on_route = set(int(x) for x in route_lanelets)
    for op in ops:
        kind = op.get("op")
        if kind == "speed_limit":
            n = 0
            for rid, r in m.rels.items():
                t = _tags(r)
                if "speed_limit" not in t or (op.get("scope", "route") == "route" and rid not in on_route):
                    continue
                v = float(t["speed_limit"].get("v")) * float(op["scale"])
                t["speed_limit"].set("v", f"{max(1.0, v):.1f}")
                n += 1
            log.append(f"speed_limit x{op['scale']:.2f} on {n} lanelets ({op.get('scope', 'route')})")
        elif kind == "drop_signal":
            if not route_signals:
                log.append("drop_signal: no traffic light on the route")
                continue
            rid = int(route_signals[int(op["k"]) % len(route_signals)])
            for r in m.rels.values():
                for mem in list(r.findall("member")):
                    if mem.get("role") == "regulatory_element" and int(mem.get("ref")) == rid:
                        r.remove(mem)
            if rid in m.rels:
                m.root.remove(m.rels.pop(rid))
            log.append(f"drop_signal: removed traffic-light regulatory element {rid}")
        elif kind == "move_stop_line":
            if not route_signals:
                log.append("move_stop_line: no traffic light on the route")
                continue
            rid = int(route_signals[int(op["k"]) % len(route_signals)])
            rel = m.rels.get(rid)
            ref = None if rel is None else next(
                (int(x.get("ref")) for x in rel.findall("member") if x.get("role") == "ref_line"), None)
            if ref is None or ref not in m.ways:
                log.append(f"move_stop_line: signal {rid} has no stop line")
                continue
            nids = [int(nd.get("ref")) for nd in m.ways[ref].findall("nd")]
            # along the route direction at the stop line
            cx = sum(m.xy(n)[0] for n in nids) / len(nids)
            cy = sum(m.xy(n)[1] for n in nids) / len(nids)
            best = min(range(len(route_poly) - 1),
                       key=lambda i: (route_poly[i][0] - cx) ** 2 + (route_poly[i][1] - cy) ** 2)
            a, b = route_poly[best], route_poly[best + 1]
            yaw = math.atan2(b[1] - a[1], b[0] - a[0])
            d = float(op["d"])
            for n in nids:
                m.move(n, math.cos(yaw) * d, math.sin(yaw) * d)
            log.append(f"move_stop_line: stop line of signal {rid} moved {d:+.2f} m along the lane")
        elif kind == "warp":
            x0, y0, _ = _route_pose(route_poly, float(op["s"]))
            R = max(1.0, float(op["radius"]))
            ang = math.radians(float(op.get("angle", 90.0)))
            ux, uy = math.cos(ang), math.sin(ang)
            n = 0
            moved = set()
            for w in m.ways.values():
                for nd in w.findall("nd"):
                    nid = int(nd.get("ref"))
                    if nid in moved or nid not in m.nodes or "local_x" not in _tags(m.nodes[nid]):
                        continue
                    x, y = m.xy(nid)
                    r2 = (x - x0) ** 2 + (y - y0) ** 2
                    if r2 > (3 * R) ** 2:
                        continue
                    k = float(op["amp"]) * math.exp(-r2 / (R * R))
                    m.move(nid, ux * k, uy * k)
                    moved.add(nid)
                    n += 1
            log.append(f"warp: {n} nodes bent by up to {op['amp']:.2f} m around s={op['s']:.0f} m "
                       f"(radius {R:.0f} m)")
    m.write(dst)
    return log


# ------------------------------------------------------------------ point cloud
def _pcd_dtype(header: Dict[str, List[str]]):
    import numpy as np

    names, used = [], {}
    fmt = []
    for f, s, t, c in zip(header["FIELDS"], header["SIZE"], header["TYPE"], header["COUNT"]):
        base = f if f not in used else f"{f}{used[f]}"
        used[f] = used.get(f, 0) + 1
        kind = {"F": "f", "U": "u", "I": "i"}[t] + s
        fmt.append((base, np.dtype(kind), (int(c),) if int(c) > 1 else ()))
    return np.dtype([(n, k, sh) if sh else (n, k) for n, k, sh in fmt])


def _poly_length(poly) -> float:
    import math

    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(poly, poly[1:]))


def mutate_pcd(src: str, dst: str, ops: List[dict], route_poly) -> List[str]:
    import numpy as np

    with open(src, "rb") as f:
        raw = f.read()
    end = raw.index(b"DATA binary\n") + len(b"DATA binary\n")
    lines = raw[:end].decode().splitlines()
    header = {ln.split()[0]: ln.split()[1:] for ln in lines if ln and not ln.startswith("#")}
    pts = np.frombuffer(raw[end:], dtype=_pcd_dtype(header)).copy()
    log = []
    for op in ops:
        if op["op"] == "pcd_shift":
            pts["x"] += float(op.get("dx", 0.0))
            pts["y"] += float(op.get("dy", 0.0))
            pts["z"] += float(op.get("dz", 0.0))
            log.append(f"pcd_shift: point cloud moved by ({op.get('dx', 0):+.2f}, "
                       f"{op.get('dy', 0):+.2f}, {op.get('dz', 0):+.2f}) m")
        elif op["op"] == "pcd_drop":
            r2 = float(op["radius"]) ** 2
            s_req = float(op["s"])
            # the point cloud does not cover every road: if nothing is there, use the
            # nearest place along the route that has points (searching both ways)
            length = _poly_length(route_poly)
            s_used, keep = None, None
            for ds in [0.0] + [d * sgn for d in range(5, int(length) + 5, 5) for sgn in (-1, 1)]:
                s_try = s_req + ds
                if not 0.0 <= s_try <= length:
                    continue
                x0, y0, _ = _route_pose(route_poly, s_try)
                k = (pts["x"] - x0) ** 2 + (pts["y"] - y0) ** 2 > r2
                if (~k).sum() >= 200:
                    s_used, keep = s_try, k
                    break
            if keep is None:
                log.append(f"pcd_drop: the point cloud has no points along this route (nothing removed)")
                continue
            moved = "" if s_used == s_req else f" (moved from s={s_req:.0f} m: no points there)"
            log.append(f"pcd_drop: removed {int((~keep).sum())} points within "
                       f"{op['radius']:.0f} m of s={s_used:.0f} m{moved}")
            pts = pts[keep]
    out_lines = []
    for ln in lines:
        k = ln.split()[0] if ln else ""
        if k == "WIDTH":
            ln = f"WIDTH {len(pts)}"
        elif k == "POINTS":
            ln = f"POINTS {len(pts)}"
        elif k == "HEIGHT":
            ln = "HEIGHT 1"
        out_lines.append(ln)
    with open(dst, "wb") as f:
        f.write(("\n".join(out_lines) + "\n").encode())
        f.write(pts.tobytes())
    return log


def build_ads_map(src_dir: str, dst_dir: str, ops: List[dict], route_lanelets, route_poly,
                  route_signals, lanelet2_file: str = "lanelet2_map.osm") -> List[str]:
    """Create ``dst_dir`` with the mutated map (unchanged files are symlinked)."""
    src, dst = Path(src_dir), Path(dst_dir)
    dst.mkdir(parents=True, exist_ok=True)
    ll_ops = [o for o in ops if not o.get("op", "").startswith("pcd_")]
    pcd_ops = [o for o in ops if o.get("op", "").startswith("pcd_")]
    log: List[str] = []
    for f in src.iterdir():
        target = dst / f.name
        if target.exists() or target.is_symlink():
            target.unlink()
        if f.name == lanelet2_file and ll_ops:
            log += mutate_lanelet2(str(f), str(target), ll_ops, route_lanelets, route_poly, route_signals)
        elif f.suffix == ".pcd" and pcd_ops:
            log += mutate_pcd(str(f), str(target), pcd_ops, route_poly)
        else:
            os.symlink(f.resolve(), target)
    return log
