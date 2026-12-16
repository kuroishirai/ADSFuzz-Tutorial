"""Map helpers usable from Scenic programs (Lanelet2 -> Scenic regions/points).

Scenic's built-in driving domain is OpenDRIVE-based; Autoware/SS2/AWSIM use
Lanelet2.  This module exposes the few things scenario authors (and the
scenario generator) need:

* ``road``/``crosswalk`` regions and ``roadDirection`` vector field
* ``lanePoint(lanelet_id, frac, offset)`` / ``laneHeading(...)`` usable with
  random arguments (they are Scenic ``distributionFunction`` s)
* deterministic catalogues of *ego routes* and of *hazard anchors* on a route
  (crossing lanes at intersections, crosswalks, adjacent lanes for cut-ins,
  lanes ahead for lead vehicles, oncoming lanes).  Fuzzers pick indices into
  these catalogues, which keeps every generated scenario physically meaningful.

Headings: Scenic measures heading counter-clockwise from +y; ROS/SS2 from +x.
``scenic_heading = map_yaw - pi/2``.
"""
from __future__ import annotations

import functools
import math
import os
import random
from typing import Dict, List, Optional, Tuple

from ..map.lanelet2 import LaneletMap, load_map, project_to_polyline

DEFAULT_MAP_CANDIDATES = [
    os.environ.get("ADSFUZZ_LANELET2_MAP", ""),
    "/opt/adsfuzz/maps/shinjuku_map/map/lanelet2_map.osm",
    "/mnt/hdd8t/shirai/adsfuzz/assets/shinjuku_map/shinjuku_map/map/lanelet2_map.osm",
]

_MAP_PATH: Optional[str] = None


def default_map_path() -> str:
    for p in DEFAULT_MAP_CANDIDATES:
        if p and os.path.exists(p):
            return p
    raise FileNotFoundError("No Lanelet2 map found; set ADSFUZZ_LANELET2_MAP")


def set_map(path: str) -> LaneletMap:
    global _MAP_PATH
    _MAP_PATH = path
    return load_map(path)


def get_map() -> LaneletMap:
    return load_map(_MAP_PATH or default_map_path())


def to_scenic_heading(yaw: float) -> float:
    return yaw - math.pi / 2


def to_map_yaw(heading: float) -> float:
    return heading + math.pi / 2


# --------------------------------------------------------------- Scenic glue
def _scenic():
    from scenic.core.distributions import distributionFunction
    from scenic.core.regions import PolygonalRegion
    from scenic.core.vectors import Vector, VectorField

    return distributionFunction, PolygonalRegion, Vector, VectorField


@functools.lru_cache(maxsize=None)
def _region(subtypes: Tuple[str, ...], path: str):
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    _, PolygonalRegion, _, _ = _scenic()
    m = load_map(path)
    polys = []
    for l in m.lanelets.values():
        if l.subtype in subtypes and len(l.polygon) >= 3:
            p = Polygon(l.polygon)
            if not p.is_valid:
                p = p.buffer(0)
            if not p.is_empty:
                polys.append(p)
    return PolygonalRegion(polygon=unary_union(polys).buffer(0.05), name="/".join(subtypes))


def road_region():
    return _region(("road", "road_shoulder"), _MAP_PATH or default_map_path())


def crosswalk_region():
    return _region(("crosswalk",), _MAP_PATH or default_map_path())


def road_direction():
    _, _, _, VectorField = _scenic()
    m = get_map()
    return VectorField("roadDirection",
                       lambda pos: to_scenic_heading(m.heading_at((pos.x, pos.y))))


def _lane_point(lanelet_id, frac, offset=0.0):
    _, _, Vector, _ = _scenic()
    m = get_map()
    l = m.lanelets[int(lanelet_id)]
    x, y, _ = l.pose_at(float(frac) * l.length, float(offset))
    return Vector(x, y, 0)


def _lane_heading(lanelet_id, frac):
    m = get_map()
    l = m.lanelets[int(lanelet_id)]
    return to_scenic_heading(l.pose_at(float(frac) * l.length)[2])


def _lane_end_beyond(lanelet_id, extra_m=3.0, at_start=False):
    """Point `extra_m` metres beyond the end (or before the start) of a lanelet's
    centerline -- e.g. the sidewalk just past a crosswalk, so that a crossing
    pedestrian really leaves the crosswalk."""
    _, _, Vector, _ = _scenic()
    l = get_map().lanelets[int(lanelet_id)]
    c = l.centerline
    if at_start:
        (x0, y0), (x1, y1) = c[1], c[0]
    else:
        (x0, y0), (x1, y1) = c[-2], c[-1]
    d = math.hypot(x1 - x0, y1 - y0) or 1.0
    return Vector(x1 + (x1 - x0) / d * extra_m, y1 + (y1 - y0) / d * extra_m, 0)


def laneEndBeyond(lanelet_id, extra_m=3.0, at_start=False):
    distributionFunction, *_ = _scenic()
    return distributionFunction(_lane_end_beyond)(lanelet_id, extra_m, at_start)


def lanePoint(lanelet_id, frac, offset=0.0):
    distributionFunction, *_ = _scenic()
    return distributionFunction(_lane_point)(lanelet_id, frac, offset)


def laneHeading(lanelet_id, frac):
    distributionFunction, *_ = _scenic()
    return distributionFunction(_lane_heading)(lanelet_id, frac)


def _route_point(route_idx, s, offset=0.0):
    _, _, Vector, _ = _scenic()
    r = ego_routes()[int(route_idx)]
    x, y, _ = r.pose_at(float(s), float(offset))
    return Vector(x, y, 0)


def _route_heading(route_idx, s):
    return to_scenic_heading(ego_routes()[int(route_idx)].pose_at(float(s))[2])


def routePoint(route_idx, s, offset=0.0):
    distributionFunction, *_ = _scenic()
    return distributionFunction(_route_point)(route_idx, s, offset)


def routeHeading(route_idx, s):
    distributionFunction, *_ = _scenic()
    return distributionFunction(_route_heading)(route_idx, s)


# ---------------------------------------------------------------- catalogues
class Route:
    def __init__(self, m: LaneletMap, lanelets: List[int]):
        self.lanelets = lanelets
        poly = []
        for lid in lanelets:
            c = m.lanelets[lid].centerline
            poly.extend(c if not poly else c[1:])
        self.poly = poly
        self.length = sum(math.dist(a, b) for a, b in zip(poly, poly[1:]))
        self.signals = []
        acc = 0.0
        for lid in lanelets:
            tl = m.traffic_light_for_lanelet(lid)
            if tl is not None:
                self.signals.append((acc + m.lanelets[lid].length, tl.id))
            acc += m.lanelets[lid].length

    def pose_at(self, s: float, offset: float = 0.0):
        s = max(0.0, min(s, self.length))
        acc = 0.0
        for a, b in zip(self.poly, self.poly[1:]):
            L = math.dist(a, b)
            if acc + L >= s:
                t = 0.0 if L < 1e-9 else (s - acc) / L
                yaw = math.atan2(b[1] - a[1], b[0] - a[0])
                return (a[0] + (b[0] - a[0]) * t - math.sin(yaw) * offset,
                        a[1] + (b[1] - a[1]) * t + math.cos(yaw) * offset, yaw)
            acc += L
        a, b = self.poly[-2], self.poly[-1]
        return (b[0], b[1], math.atan2(b[1] - a[1], b[0] - a[0]))

    def lanelet_at(self, s: float) -> Tuple[int, float]:
        m = get_map()
        acc = 0.0
        for lid in self.lanelets:
            L = m.lanelets[lid].length
            if acc + L >= s:
                return lid, s - acc
            acc += L
        return self.lanelets[-1], m.lanelets[self.lanelets[-1]].length

    def to_dict(self):
        return {"lanelets": self.lanelets, "length": self.length, "signals": self.signals}


def _is_lane(m: LaneletMap, lid: int) -> bool:
    l = m.lanelets[lid]
    return l.subtype == "road" and l.turn_direction is None and m.traffic_light_for_lanelet(lid) is None


@functools.lru_cache(maxsize=4)
def _ego_routes(path: str, n: int, min_len: float, max_len: float, seed: int) -> List[Route]:
    m = load_map(path)
    rng = random.Random(seed)
    starts = sorted(l.id for l in m.road_lanelets() if _is_lane(m, l.id) and l.length > 15
                    and l.successors)
    routes, seen = [], set()
    tries = 0
    while len(routes) < n and tries < n * 200:
        tries += 1
        cur = rng.choice(starts)
        path_ids, length = [cur], 0.0
        ok = False
        while length < max_len:
            succ = sorted(m.lanelets[cur].successors)
            if not succ:
                break
            cur = rng.choice(succ)
            if cur in path_ids:
                break
            path_ids.append(cur)
            length += m.lanelets[cur].length
            if length >= min_len and _is_lane(m, cur) and m.lanelets[cur].length > 15:
                ok = True
                break
        if not ok:
            continue
        r = Route(m, path_ids)
        if not r.signals:
            continue  # we want routes that traverse at least one signalised intersection
        key = (path_ids[0], path_ids[-1])
        if key in seen:
            continue
        seen.add(key)
        routes.append(r)
    return routes


def ego_routes(n: int = 64, min_len: float = 120.0, max_len: float = 350.0, seed: int = 7) -> List[Route]:
    """Deterministic catalogue of ego routes (start lane -> goal lane, via >=1 signal)."""
    return _ego_routes(_MAP_PATH or default_map_path(), n, min_len, max_len, seed)


def _seg_intersection(p1, p2, q1, q2):
    d = (p2[0] - p1[0]) * (q2[1] - q1[1]) - (p2[1] - p1[1]) * (q2[0] - q1[0])
    if abs(d) < 1e-9:
        return None
    t = ((q1[0] - p1[0]) * (q2[1] - q1[1]) - (q1[1] - p1[1]) * (q2[0] - q1[0])) / d
    u = ((q1[0] - p1[0]) * (p2[1] - p1[1]) - (q1[1] - p1[1]) * (p2[0] - p1[0])) / d
    if 0 <= t <= 1 and 0 <= u <= 1:
        return t, u
    return None


def _poly_crossings(P, Q):
    """Yield (s_on_P, s_on_Q) for crossings of polylines P and Q."""
    sp = 0.0
    for a, b in zip(P, P[1:]):
        La = math.dist(a, b)
        sq = 0.0
        for c, d in zip(Q, Q[1:]):
            Lc = math.dist(c, d)
            r = _seg_intersection(a, b, c, d)
            if r:
                yield sp + r[0] * La, sq + r[1] * Lc
            sq += Lc
        sp += La


@functools.lru_cache(maxsize=256)
def _hazards(path: str, route_idx: int) -> Dict[str, list]:
    m = load_map(path)
    r = ego_routes()[route_idx]
    on_route = set(r.lanelets)
    out = {"crossing": [], "crosswalk": [], "adjacent": [], "oncoming": []}
    x0 = min(p[0] for p in r.poly) - 5
    x1 = max(p[0] for p in r.poly) + 5
    y0 = min(p[1] for p in r.poly) - 5
    y1 = max(p[1] for p in r.poly) + 5
    for l in m.lanelets.values():
        if l.id in on_route:
            continue
        bx0, by0, bx1, by1 = l.bbox
        if bx1 < x0 or bx0 > x1 or by1 < y0 or by0 > y1:
            continue
        if l.subtype == "road":
            for s_route, s_lane in _poly_crossings(r.poly, l.centerline):
                # crossing traffic: heading differs significantly from route at the crossing
                yaw_r = r.pose_at(s_route)[2]
                yaw_l = l.pose_at(s_lane)[2]
                ang = abs(math.atan2(math.sin(yaw_r - yaw_l), math.cos(yaw_r - yaw_l)))
                if ang < math.radians(60):
                    continue  # merging/diverging lanes are not crossing traffic
                # spawn upstream: walk predecessors to get some run-up distance
                up = [l.id]
                run = s_lane
                cur = l.id
                while run < 60 and m.lanelets[cur].predecessors:
                    cur = sorted(m.lanelets[cur].predecessors)[0]
                    up.insert(0, cur)
                    run += m.lanelets[cur].length
                tl = m.traffic_light_for_lanelet(up[0]) or m.traffic_light_for_lanelet(l.id)
                out["crossing"].append({
                    "lanelet": l.id, "upstream": up, "run_up": run, "s_route": s_route,
                    "s_lane": s_lane, "angle_deg": math.degrees(ang),
                    "signal_id": tl.id if tl else None})
                break
        elif l.subtype == "crosswalk":
            for s_route, s_cw in _poly_crossings(r.poly, l.centerline):
                out["crosswalk"].append({"lanelet": l.id, "s_route": s_route,
                                         "length": l.length, "s_cross": s_cw})
                break
    acc = 0.0
    for lid in r.lanelets:
        l = m.lanelets[lid]
        for side, adj in (("left", l.adjacent_left), ("right", l.adjacent_right)):
            if adj is not None:
                out["adjacent"].append({"lanelet": adj, "side": side, "s_route": acc,
                                        "length": m.lanelets[adj].length})
        acc += l.length
    out["crossing"].sort(key=lambda h: h["s_route"])
    out["crosswalk"].sort(key=lambda h: h["s_route"])
    return out


def hazards(route_idx: int) -> Dict[str, list]:
    """Hazard anchors for an ego route: crossing lanes, crosswalks, adjacent lanes."""
    return _hazards(_MAP_PATH or default_map_path(), int(route_idx))


def routes_with(kind: str) -> List[int]:
    """Indices of ego routes having at least one hazard anchor of ``kind``."""
    return [i for i in range(len(ego_routes())) if hazards(i)[kind]]


def _along(lanelet_ids, s):
    m = get_map()
    ids = [int(i) for i in lanelet_ids]
    s = max(0.0, float(s))
    for lid in ids:
        L = m.lanelets[lid].length
        if s <= L or lid == ids[-1]:
            return m.lanelets[lid].pose_at(min(s, L))
        s -= L
    return m.lanelets[ids[-1]].pose_at(m.lanelets[ids[-1]].length)


def _along_point(lanelet_ids, s, offset=0.0):
    _, _, Vector, _ = _scenic()
    x, y, yaw = _along(lanelet_ids, s)
    return Vector(x - math.sin(yaw) * offset, y + math.cos(yaw) * offset, 0)


def _along_heading(lanelet_ids, s):
    return to_scenic_heading(_along(lanelet_ids, s)[2])


def alongPoint(lanelet_ids, s, offset=0.0):
    """Point at arc length s along a chain of lanelets (random s allowed)."""
    distributionFunction, *_ = _scenic()
    return distributionFunction(_along_point)(tuple(lanelet_ids), s, offset)


def alongHeading(lanelet_ids, s):
    distributionFunction, *_ = _scenic()
    return distributionFunction(_along_heading)(tuple(lanelet_ids), s)


def chain_points(lanelet_ids, s_start: float = 0.0, extend_m: float = 40.0, step: float = 2.0):
    """Points along a lanelet chain from arc length s_start to its end, continued
    `extend_m` metres through first successors.  Used for trajectory following
    (SS2 trajectory following ignores traffic lights => red-light runners)."""
    m = get_map()
    ids = [int(i) for i in lanelet_ids]
    cur = ids[-1]
    ext = 0.0
    while ext < extend_m and m.lanelets[cur].successors:
        cur = sorted(m.lanelets[cur].successors)[0]
        ids.append(cur)
        ext += m.lanelets[cur].length
    total = sum(m.lanelets[i].length for i in ids)
    pts, s = [], float(s_start)
    while s <= total:
        x, y, _ = _along(ids, s)
        pts.append((x, y))
        s += step
    return pts


def line_points(a, b, step: float = 1.0):
    """Points every `step` m on the segment a->b (excluding a, including b).
    SS2 trajectory following is unreliable with a single far waypoint."""
    ax, ay = float(a[0] if not hasattr(a, "x") else a.x), float(a[1] if not hasattr(a, "y") else a.y)
    bx, by = float(b[0] if not hasattr(b, "x") else b.x), float(b[1] if not hasattr(b, "y") else b.y)
    n = max(1, int(math.hypot(bx - ax, by - ay) / step))
    return [(ax + (bx - ax) * k / n, ay + (by - ay) * k / n) for k in range(1, n + 1)]


def chainPoints(lanelet_ids, s_start, extend_m=40.0, step=2.0):
    """Scenic-friendly ``chain_points`` (s_start may be random)."""
    distributionFunction, *_ = _scenic()
    return distributionFunction(lambda ids, s0, e, st: chain_points(ids, s0, e, st))(
        tuple(lanelet_ids), s_start, extend_m, step)


def route_goal(route_idx: int, back_off: float = 8.0):
    """(x, y, yaw_map) near the end of the route (goal for Autoware)."""
    r = ego_routes()[int(route_idx)]
    return r.pose_at(r.length - back_off)


def route_conflict_point(route_idx: int, s_route: float):
    _, _, Vector, _ = _scenic()
    x, y, _ = ego_routes()[int(route_idx)].pose_at(s_route)
    return Vector(x, y, 0)


def all_signal_ids() -> List[int]:
    return sorted(get_map().traffic_lights)


def signals_on_route(route_idx: int) -> List[int]:
    return [sid for _, sid in ego_routes()[int(route_idx)].signals]
