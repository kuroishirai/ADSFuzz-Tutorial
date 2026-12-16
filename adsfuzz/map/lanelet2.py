"""Minimal, dependency-free Lanelet2 (.osm) reader.

We do NOT depend on the C++ lanelet2 python bindings so that the fuzzer core
(and the lite backend) run anywhere.  Coordinates are the Autoware "local"
frame (``local_x``/``local_y`` node tags, MGRS-grid-local), i.e. the same
``map`` frame that scenario_simulator_v2 / Autoware / AWSIM use.

Provides:
  * lanelets (road / crosswalk / walkway) with left/right bounds + centerline
  * successor graph for routing (shared bound endpoints)
  * traffic-light regulatory elements (traffic light way ids per lanelet,
    stop line), used by Scenic (signal control) and the oracles
  * fast geometric queries (nearest lanelet, point-in-road, lane heading)
"""
from __future__ import annotations

import bisect
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import cached_property
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

Point = Tuple[float, float]


def _dist(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _resample(poly: Sequence[Point], n: int) -> List[Point]:
    """Resample a polyline to n points equally spaced in arc length."""
    if len(poly) == 1:
        return [poly[0]] * n
    cum = [0.0]
    for a, b in zip(poly, poly[1:]):
        cum.append(cum[-1] + _dist(a, b))
    total = cum[-1] or 1e-9
    out = []
    for i in range(n):
        s = total * i / (n - 1)
        j = min(bisect.bisect_right(cum, s), len(poly) - 1)
        j = max(j, 1)
        seg = (cum[j] - cum[j - 1]) or 1e-9
        t = (s - cum[j - 1]) / seg
        a, b = poly[j - 1], poly[j]
        out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    return out


def point_in_polygon(p: Point, poly: Sequence[Point]) -> bool:
    x, y = p
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def project_to_polyline(p: Point, poly: Sequence[Point]) -> Tuple[float, float, float, float]:
    """Return (s, signed lateral offset (+left), squared distance, heading) of p on poly."""
    best = (0.0, 0.0, float("inf"), 0.0)
    s_acc = 0.0
    for a, b in zip(poly, poly[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        L2 = dx * dx + dy * dy
        L = math.sqrt(L2) or 1e-9
        t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (L2 or 1e-9)
        t = min(1.0, max(0.0, t))
        qx, qy = a[0] + t * dx, a[1] + t * dy
        d2 = (p[0] - qx) ** 2 + (p[1] - qy) ** 2
        if d2 < best[2]:
            cross = dx * (p[1] - a[1]) - dy * (p[0] - a[0])
            best = (s_acc + t * L, math.copysign(math.sqrt(d2), cross), d2, math.atan2(dy, dx))
        s_acc += L
    return best


@dataclass
class Lanelet:
    id: int
    subtype: str  # road | crosswalk | walkway | road_shoulder | ...
    left: List[Point]
    right: List[Point]
    left_way: int
    right_way: int
    speed_limit_kmh: Optional[float] = None
    turn_direction: Optional[str] = None
    reg_elems: List[int] = field(default_factory=list)
    successors: List[int] = field(default_factory=list)
    predecessors: List[int] = field(default_factory=list)
    adjacent_left: Optional[int] = None
    adjacent_right: Optional[int] = None

    @cached_property
    def centerline(self) -> List[Point]:
        n = max(len(self.left), len(self.right), 2)
        n = min(max(n, int(self.approx_length / 2.0) + 2), 200)
        L = _resample(self.left, n)
        R = _resample(self.right, n)
        return [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in zip(L, R)]

    @cached_property
    def approx_length(self) -> float:
        def plen(p):
            return sum(_dist(a, b) for a, b in zip(p, p[1:]))

        return 0.5 * (plen(self.left) + plen(self.right))

    @cached_property
    def length(self) -> float:
        c = self.centerline
        return sum(_dist(a, b) for a, b in zip(c, c[1:]))

    @cached_property
    def polygon(self) -> List[Point]:
        return list(self.left) + list(reversed(self.right))

    @cached_property
    def bbox(self) -> Tuple[float, float, float, float]:
        xs = [p[0] for p in self.polygon]
        ys = [p[1] for p in self.polygon]
        return (min(xs), min(ys), max(xs), max(ys))

    @property
    def width(self) -> float:
        return _dist(self.left[0], self.right[0]) * 0.5 + _dist(self.left[-1], self.right[-1]) * 0.5

    def contains(self, p: Point) -> bool:
        x0, y0, x1, y1 = self.bbox
        if not (x0 <= p[0] <= x1 and y0 <= p[1] <= y1):
            return False
        return point_in_polygon(p, self.polygon)

    def pose_at(self, s: float, offset: float = 0.0) -> Tuple[float, float, float]:
        """(x, y, yaw) at arc length s along the centerline, lateral offset (+left)."""
        c = self.centerline
        s = max(0.0, min(s, self.length))
        acc = 0.0
        for a, b in zip(c, c[1:]):
            L = _dist(a, b)
            if acc + L >= s or b is c[-1]:
                t = 0.0 if L < 1e-9 else (s - acc) / L
                yaw = math.atan2(b[1] - a[1], b[0] - a[0])
                x = a[0] + (b[0] - a[0]) * t - math.sin(yaw) * offset
                y = a[1] + (b[1] - a[1]) * t + math.cos(yaw) * offset
                return (x, y, yaw)
            acc += L
        a, b = c[-2], c[-1]
        return (b[0], b[1], math.atan2(b[1] - a[1], b[0] - a[0]))


@dataclass
class TrafficLightRegElem:
    id: int
    light_way_ids: List[int]  # the "traffic_light" ways (these ids are what SS2 uses)
    stop_line: Optional[List[Point]]
    lanelets: List[int] = field(default_factory=list)


class LaneletMap:
    def __init__(self, path: str):
        self.path = path
        self.nodes: Dict[int, Tuple[float, float, float]] = {}
        self.ways: Dict[int, dict] = {}
        self.lanelets: Dict[int, Lanelet] = {}
        self.traffic_lights: Dict[int, TrafficLightRegElem] = {}
        self._ll_nodes: Dict[int, List[Tuple[float, float, float]]] = {}
        self._parse(path)
        self._build_topology()
        self._build_grid()

    # ------------------------------------------------------------------ parse
    def _parse(self, path: str) -> None:
        root = ET.parse(path).getroot()
        for n in root.iter("node"):
            tags = {t.get("k"): t.get("v") for t in n.iter("tag")}
            if "local_x" in tags:
                x, y = float(tags["local_x"]), float(tags["local_y"])
            else:  # fall back to lat/lon in a crude local tangent plane
                x, y = float(n.get("lon")), float(n.get("lat"))
            self.nodes[int(n.get("id"))] = (x, y, float(tags.get("ele", 0.0)))
        for w in root.iter("way"):
            self.ways[int(w.get("id"))] = {
                "nodes": [int(nd.get("ref")) for nd in w.iter("nd")],
                "tags": {t.get("k"): t.get("v") for t in w.iter("tag")},
            }
        relations = []
        for r in root.iter("relation"):
            tags = {t.get("k"): t.get("v") for t in r.iter("tag")}
            members = [(m.get("type"), int(m.get("ref")), m.get("role")) for m in r.iter("member")]
            relations.append((int(r.get("id")), tags, members))

        for rid, tags, members in relations:
            if tags.get("type") != "lanelet":
                continue
            left = next((ref for t, ref, role in members if role == "left"), None)
            right = next((ref for t, ref, role in members if role == "right"), None)
            if left not in self.ways or right not in self.ways:
                continue
            regs = [ref for t, ref, role in members if role == "regulatory_element"]
            sl = tags.get("speed_limit")
            self.lanelets[rid] = Lanelet(
                id=rid,
                subtype=tags.get("subtype", "road"),
                left=self._way_xy(left),
                right=self._way_xy(right),
                left_way=left,
                right_way=right,
                speed_limit_kmh=float(sl) if sl else None,
                turn_direction=tags.get("turn_direction"),
                reg_elems=regs,
            )
            self._ll_nodes[rid] = [self.nodes[n] for w in (left, right)
                                   for n in self.ways[w]["nodes"] if n in self.nodes]

        for rid, tags, members in relations:
            if tags.get("type") == "regulatory_element" and tags.get("subtype") == "traffic_light":
                lights = [ref for t, ref, role in members if role == "refers"]
                sl = next((ref for t, ref, role in members if role == "ref_line"), None)
                self.traffic_lights[rid] = TrafficLightRegElem(
                    id=rid, light_way_ids=lights,
                    stop_line=self._way_xy(sl) if sl in self.ways else None)
        for ll in self.lanelets.values():
            for r in ll.reg_elems:
                if r in self.traffic_lights:
                    self.traffic_lights[r].lanelets.append(ll.id)

    def _way_xy(self, wid: int) -> List[Point]:
        return [self.nodes[n][:2] for n in self.ways[wid]["nodes"] if n in self.nodes]

    # --------------------------------------------------------------- topology
    def _build_topology(self) -> None:
        road = [l for l in self.lanelets.values() if l.subtype in ("road", "road_shoulder")]
        start_index: Dict[Tuple[int, int], List[int]] = {}
        for l in road:
            key = (self.ways[l.left_way]["nodes"][0], self.ways[l.right_way]["nodes"][0])
            start_index.setdefault(key, []).append(l.id)
        for l in road:
            key = (self.ways[l.left_way]["nodes"][-1], self.ways[l.right_way]["nodes"][-1])
            for s in start_index.get(key, []):
                if s != l.id:
                    l.successors.append(s)
                    self.lanelets[s].predecessors.append(l.id)
        # adjacency: shared bound way with same direction
        by_left = {l.left_way: l.id for l in road}
        by_right = {l.right_way: l.id for l in road}
        for l in road:
            if l.left_way in by_right:
                l.adjacent_left = by_right[l.left_way]
            if l.right_way in by_left:
                l.adjacent_right = by_left[l.right_way]

    def _build_grid(self, cell: float = 20.0) -> None:
        self._cell = cell
        self._grid: Dict[Tuple[int, int], List[int]] = {}
        for l in self.lanelets.values():
            x0, y0, x1, y1 = l.bbox
            for i in range(int(x0 // cell), int(x1 // cell) + 1):
                for j in range(int(y0 // cell), int(y1 // cell) + 1):
                    self._grid.setdefault((i, j), []).append(l.id)

    # ---------------------------------------------------------------- queries
    def road_lanelets(self) -> List[Lanelet]:
        return [l for l in self.lanelets.values() if l.subtype == "road"]

    def crosswalks(self) -> List[Lanelet]:
        return [l for l in self.lanelets.values() if l.subtype == "crosswalk"]

    def _candidates(self, p: Point, radius: float = 0.0) -> Iterable[int]:
        c = self._cell
        r = int(radius // c) + 1
        seen = set()
        for i in range(int(p[0] // c) - r, int(p[0] // c) + r + 1):
            for j in range(int(p[1] // c) - r, int(p[1] // c) + r + 1):
                for lid in self._grid.get((i, j), ()):
                    if lid not in seen:
                        seen.add(lid)
                        yield lid

    def lanelets_at(self, p: Point, subtypes=("road",)) -> List[int]:
        return [lid for lid in self._candidates(p)
                if self.lanelets[lid].subtype in subtypes and self.lanelets[lid].contains(p)]

    def on_road(self, p: Point) -> bool:
        return bool(self.lanelets_at(p, ("road", "road_shoulder", "crosswalk")))

    def nearest_lanelet(self, p: Point, yaw: Optional[float] = None, subtypes=("road",),
                        radius: float = 10.0) -> Optional[Tuple[int, float, float]]:
        """Nearest lanelet -> (id, s, lateral offset). Penalises heading mismatch if yaw given."""
        best, best_cost = None, float("inf")
        for lid in self._candidates(p, radius):
            l = self.lanelets[lid]
            if l.subtype not in subtypes:
                continue
            s, off, d2, hdg = project_to_polyline(p, l.centerline)
            cost = math.sqrt(d2)
            if yaw is not None:
                cost += 5.0 * abs(math.atan2(math.sin(yaw - hdg), math.cos(yaw - hdg)))
            if cost < best_cost:
                best_cost, best = cost, (lid, s, off)
        return best

    def elevation_at(self, p: Point) -> float:
        """Ground elevation (z) at p from the nearest lanelet bound node."""
        n = self.nearest_lanelet(p, subtypes=("road", "road_shoulder", "crosswalk", "walkway"),
                                 radius=30.0)
        if n is None:
            return 0.0
        pts = self._ll_nodes.get(n[0]) or [(0.0, 0.0, 0.0)]
        return min(pts, key=lambda q: (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2)[2]

    def heading_at(self, p: Point) -> float:
        n = self.nearest_lanelet(p)
        if n is None:
            return 0.0
        l = self.lanelets[n[0]]
        return l.pose_at(n[1])[2]

    def shortest_route(self, start: int, goal: int, max_expand: int = 20000) -> Optional[List[int]]:
        import heapq

        pq = [(0.0, start, [start])]
        best = {start: 0.0}
        while pq and max_expand > 0:
            max_expand -= 1
            c, u, path = heapq.heappop(pq)
            if u == goal:
                return path
            for v in self.lanelets[u].successors:
                nc = c + self.lanelets[v].length
                if nc < best.get(v, float("inf")):
                    best[v] = nc
                    heapq.heappush(pq, (nc, v, path + [v]))
        return None

    def traffic_light_for_lanelet(self, lid: int) -> Optional[TrafficLightRegElem]:
        for r in self.lanelets[lid].reg_elems:
            if r in self.traffic_lights:
                return self.traffic_lights[r]
        return None

    @cached_property
    def bounds(self) -> Tuple[float, float, float, float]:
        xs = [p[0] for p in self.nodes.values()]
        ys = [p[1] for p in self.nodes.values()]
        return (min(xs), min(ys), max(xs), max(ys))

    def describe(self) -> dict:
        return {
            "lanelets": len(self.lanelets),
            "road": len(self.road_lanelets()),
            "crosswalk": len(self.crosswalks()),
            "traffic_light_regelems": len(self.traffic_lights),
            "bounds": self.bounds,
        }


_CACHE: Dict[str, LaneletMap] = {}


def load_map(path: str) -> LaneletMap:
    if path not in _CACHE:
        _CACHE[path] = LaneletMap(path)
    return _CACHE[path]
