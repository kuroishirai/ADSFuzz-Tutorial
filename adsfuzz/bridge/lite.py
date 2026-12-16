"""LiteBridge: in-process kinematic simulator implementing the bridge protocol.

This is NOT a substitute for Autoware.  Its purpose is to let you develop and
debug Scenic scenarios, oracles and fuzzing strategies in seconds, on any
machine, with exactly the same code path as the real SS2/AWSIM backend.

The ego is driven by a deliberately simple "LiteADS" (route following + IDM
car-following + red-light stopping with a limited perception corridor).  Its
knobs (``ads`` config) are fuzzable too, which is handy for sanity-checking that
the fuzzer actually finds the planted weaknesses.
"""
from __future__ import annotations

import math
import random
import zlib
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..map.lanelet2 import LaneletMap, load_map, project_to_polyline
from .base import PROTOCOL_VERSION, Bridge

DEFAULT_ADS = {
    "max_speed": 13.9,        # m/s cap (also limited by lanelet speed_limit)
    "max_accel": 1.5,
    "comfort_decel": 2.0,
    "max_decel": 8.0,
    "time_headway": 1.5,
    "min_gap": 3.0,
    "perception_range": 80.0,
    "corridor_margin": 0.4,   # lateral margin of the perception corridor [m]
    "yellow_is_stop": True,
    # perception faults (``perception`` fuzz target)
    "miss_prob": 0.0,         # probability of missing an object in one step
    "pos_noise": 0.0,         # stddev of the perceived position [m]
}


def _wrap(a: float) -> float:
    return math.atan2(math.sin(a), math.cos(a))


def _corners(x, y, yaw, L, W):
    c, s = math.cos(yaw), math.sin(yaw)
    hl, hw = L / 2, W / 2
    return [(x + c * dx - s * dy, y + s * dx + c * dy)
            for dx, dy in ((hl, hw), (hl, -hw), (-hl, -hw), (-hl, hw))]


def _sat_overlap(A, B) -> bool:
    for poly in (A, B):
        for i in range(4):
            x1, y1 = poly[i]
            x2, y2 = poly[(i + 1) % 4]
            nx, ny = y2 - y1, x1 - x2
            pa = [nx * px + ny * py for px, py in A]
            pb = [nx * px + ny * py for px, py in B]
            if max(pa) < min(pb) or max(pb) < min(pa):
                return False
    return True


def rect_distance(A, B) -> float:
    """Approximate min distance between two convex quads (0 if overlapping)."""
    if _sat_overlap(A, B):
        return 0.0
    best = float("inf")
    for P, Q in ((A, B), (B, A)):
        for p in P:
            for i in range(4):
                a, b = Q[i], Q[(i + 1) % 4]
                dx, dy = b[0] - a[0], b[1] - a[1]
                L2 = dx * dx + dy * dy or 1e-9
                t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
                best = min(best, math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy))
    return best


@dataclass
class Ent:
    name: str
    kind: str
    x: float
    y: float
    z: float
    yaw: float
    length: float
    width: float
    height: float
    v: float = 0.0
    a: float = 0.0
    target_v: Optional[float] = None
    mode: str = "lane"          # lane | goto | straight | traj | static
    lanelet: Optional[int] = None
    s: float = 0.0
    offset: float = 0.0
    target_offset: float = 0.0
    goto: Optional[Tuple[float, float]] = None
    traj: List[Tuple[float, float]] = field(default_factory=list)
    alive: bool = True
    rng: random.Random = field(default_factory=random.Random)


class LiteBridge(Bridge):
    backend_name = "lite"

    def __init__(self, lanelet2_map: str, dt: float = 0.05, ads: Optional[dict] = None,
                 seed: int = 0, **_):
        self.map: LaneletMap = load_map(lanelet2_map)
        self.dt = dt
        self.ads = {**DEFAULT_ADS, **(ads or {})}
        self.seed = seed
        self._prng = random.Random(seed)
        self.t = 0.0
        self.ents: Dict[str, Ent] = {}
        self.signals: Dict[int, str] = {}
        self.npc_started = False
        # ego state
        self.route: List[int] = []
        self.route_poly: List[Tuple[float, float]] = []
        self.route_len = 0.0
        self.goal_s: Optional[float] = None
        self.ego_s = 0.0
        self.engaged = False
        self.goal_reached = False
        self.ego_action = "WAITING_FOR_ROUTE"
        self._stop_lines: List[Tuple[float, int]] = []  # (s along route, traffic regelem id)

    # ------------------------------------------------------------- protocol
    def request(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        op = msg.get("op")
        try:
            fn = getattr(self, f"_op_{op}")
        except AttributeError:
            return {"ok": False, "error": f"unknown op {op}"}
        return fn(msg)

    def _op_hello(self, _):
        return {"ok": True, "backend": "lite", "version": PROTOCOL_VERSION}

    def _op_close(self, _):
        return {"ok": True}

    def _op_spawn(self, m):
        p, d = m["pose"], m.get("dims", {})
        kind = m["kind"]
        defaults = {"pedestrian": (0.6, 0.6, 1.8), "misc": (1.0, 1.0, 1.0)}.get(kind, (4.5, 2.1, 1.8))
        e = Ent(name=m["name"], kind=kind, x=p["x"], y=p["y"], z=p.get("z", 0.0), yaw=p["yaw"],
                length=d.get("length", defaults[0]), width=d.get("width", defaults[1]),
                height=d.get("height", defaults[2]), v=float(m.get("speed", 0.0)))
        e.rng.seed(zlib.crc32(f"{self.seed}:{e.name}".encode()))
        if kind in ("vehicle", "ego"):
            n = self.map.nearest_lanelet((e.x, e.y), e.yaw)
            if n:
                e.lanelet, e.s, e.offset = n
                e.target_offset = e.offset
            e.mode = "lane"
        elif kind == "pedestrian":
            e.mode = "straight"
            e.target_v = e.v
        else:
            e.mode = "static"
        self.ents[e.name] = e
        return {"ok": True}

    def _op_ego_route(self, m):
        ego = self.ents.get("ego")
        if ego is None:
            return {"ok": False, "error": "ego not spawned"}
        g = m["goals"][-1]
        gn = self.map.nearest_lanelet((g["x"], g["y"]), g.get("yaw"))
        if gn is None or ego.lanelet is None:
            return {"ok": False, "error": "goal/ego not on a lanelet"}
        route = self.map.shortest_route(ego.lanelet, gn[0])
        if route is None:
            return {"ok": False, "error": f"no route {ego.lanelet}->{gn[0]}"}
        self.route = route
        poly: List[Tuple[float, float]] = []
        for lid in route:
            c = self.map.lanelets[lid].centerline
            poly.extend(c if not poly else c[1:])
        self.route_poly = poly
        self.route_len = sum(math.dist(a, b) for a, b in zip(poly, poly[1:]))
        self.ego_s = project_to_polyline((ego.x, ego.y), poly)[0]
        self.goal_s = project_to_polyline((g["x"], g["y"]), poly)[0]
        # stop lines of signalised lanelets along the route
        self._stop_lines = []
        acc = 0.0
        for lid in route:
            ll = self.map.lanelets[lid]
            tl = self.map.traffic_light_for_lanelet(lid)
            if tl is not None:
                if tl.stop_line:
                    mid = tuple(sum(c) / len(tl.stop_line) for c in zip(*tl.stop_line))
                    s_stop = project_to_polyline(mid, poly)[0]
                else:
                    s_stop = acc + ll.length
                self._stop_lines.append((s_stop, tl.id))
            acc += ll.length
        self.ego_action = "ROUTE_SET"
        return {"ok": True, "route": route}

    def _op_engage(self, m):
        if not self.route:
            return {"ok": False, "error": "no route"}
        if m.get("max_speed") is not None:
            self.ads["max_speed"] = float(m["max_speed"])
        self.engaged = True
        self.ego_action = "DRIVING"
        return {"ok": True, "elapsed": 0.0}

    def _op_start_npc_logic(self, _):
        self.npc_started = True
        return {"ok": True}

    def _op_step(self, m):
        for c in m.get("commands", []):
            self._apply(c)
        if self.npc_started:
            for e in self.ents.values():
                if not e.alive:
                    continue
                if e.kind == "ego":
                    self._ego_update(e)
                else:
                    self._npc_update(e)
            self.t += self.dt
        return self._state()

    # ------------------------------------------------------------- commands
    def _apply(self, c):
        typ = c["type"]
        if typ == "signal":
            self.signals[int(c["signal_id"])] = str(c["state"])
            return
        e = self.ents.get(c.get("entity", ""))
        if e is None or not e.alive:
            return
        if typ == "speed":
            e.target_v = float(c["target"])
            if not c.get("continuous", True):
                e.v = e.target_v
        elif typ == "accel":
            e.v = max(0.0, e.v + float(c["value"]) * self.dt)
            e.target_v = e.v
        elif typ == "follow_lane":
            if e.kind == "vehicle":
                n = self.map.nearest_lanelet((e.x, e.y), e.yaw)
                if n:
                    e.lanelet, e.s, e.offset = n
                    e.target_offset = 0.0
                e.mode = "lane"
        elif typ == "lane_change":
            if e.lanelet is not None:
                ll = self.map.lanelets[e.lanelet]
                adj = ll.adjacent_left if c.get("direction", "left") == "left" else ll.adjacent_right
                if adj is not None:
                    s, off, _, _ = project_to_polyline((e.x, e.y), self.map.lanelets[adj].centerline)
                    e.lanelet, e.s, e.offset, e.target_offset = adj, s, off, 0.0
        elif typ == "follow_trajectory":
            e.traj = [tuple(p[:2]) for p in c["points"]]
            e.mode = "traj"
            if c.get("speed") is not None:
                e.target_v = float(c["speed"])
        elif typ == "drive_to":
            e.goto = (float(c["x"]), float(c["y"]))
            e.mode = "goto"
            if c.get("speed") is not None:
                e.target_v = float(c["speed"])
        elif typ == "drive_straight":
            e.mode = "straight"
        elif typ == "set_pose":
            e.x, e.y, e.yaw = float(c["x"]), float(c["y"]), float(c["yaw"])
            if c.get("speed") is not None:
                e.v = e.target_v = float(c["speed"])
            if e.mode == "lane":
                n = self.map.nearest_lanelet((e.x, e.y), e.yaw)
                if n:
                    e.lanelet, e.s, e.offset = n
                    e.target_offset = e.offset
        elif typ == "stop":
            e.target_v = 0.0
        elif typ == "despawn":
            e.alive = False

    # --------------------------------------------------------------- physics
    def _track_speed(self, e: Ent, amax=3.0, dmax=6.0):
        if e.target_v is None:
            return
        if e.kind == "pedestrian":
            e.a = (e.target_v - e.v) / self.dt
            e.v = e.target_v
            return
        dv = e.target_v - e.v
        a = max(-dmax, min(amax, dv / self.dt))
        e.a = a
        e.v = max(0.0, e.v + a * self.dt)

    def _npc_update(self, e: Ent):
        self._track_speed(e)
        ds = e.v * self.dt
        if e.mode == "lane" and e.lanelet is not None:
            e.s += ds
            rate = 1.2 * self.dt
            e.offset += max(-rate, min(rate, e.target_offset - e.offset))
            while e.s > self.map.lanelets[e.lanelet].length:
                ll = self.map.lanelets[e.lanelet]
                if not ll.successors:
                    e.s = ll.length
                    e.target_v = 0.0
                    e.v = 0.0
                    break
                e.s -= ll.length
                e.lanelet = e.rng.choice(sorted(ll.successors))
            e.x, e.y, e.yaw = self.map.lanelets[e.lanelet].pose_at(e.s, e.offset)
        elif e.mode == "goto" and e.goto is not None:
            dx, dy = e.goto[0] - e.x, e.goto[1] - e.y
            d = math.hypot(dx, dy)
            if d < max(ds, 0.2):
                e.x, e.y = e.goto
                e.v = 0.0
                e.target_v = 0.0
                e.mode = "static"
            else:
                desired = math.atan2(dy, dx)
                if e.kind == "pedestrian":
                    e.yaw = desired
                else:
                    max_rate = (e.v / 3.0) * self.dt + 1e-3
                    e.yaw += max(-max_rate, min(max_rate, _wrap(desired - e.yaw)))
                e.x += math.cos(e.yaw) * ds
                e.y += math.sin(e.yaw) * ds
        elif e.mode == "traj" and e.traj:
            remaining = ds
            while remaining > 0 and e.traj:
                tx, ty = e.traj[0]
                d = math.hypot(tx - e.x, ty - e.y)
                if d <= remaining:
                    e.x, e.y = tx, ty
                    e.traj.pop(0)
                    remaining -= d
                else:
                    e.yaw = math.atan2(ty - e.y, tx - e.x)
                    e.x += math.cos(e.yaw) * remaining
                    e.y += math.sin(e.yaw) * remaining
                    remaining = 0
            if not e.traj:
                e.mode = "straight"
        elif e.mode == "straight":
            e.x += math.cos(e.yaw) * ds
            e.y += math.sin(e.yaw) * ds

    # ------------------------------------------------------------ lite ADS
    def _ego_update(self, e: Ent):
        if not self.engaged or self.goal_reached or not self.route_poly:
            e.v, e.a = 0.0, 0.0
            return
        ads = self.ads
        ll = self.map.lanelets.get(e.lanelet) if e.lanelet else None
        v0 = ads["max_speed"]
        if ll is not None and ll.speed_limit_kmh:
            v0 = min(v0, ll.speed_limit_kmh / 3.6)
        gap = float("inf")
        lead_v = 0.0
        # perception: entities inside the route corridor ahead
        for o in self.ents.values():
            if o is e or not o.alive:
                continue
            if math.hypot(o.x - e.x, o.y - e.y) > ads["perception_range"]:
                continue
            if ads["miss_prob"] > 0 and self._prng.random() < ads["miss_prob"]:
                continue
            ox, oy = o.x, o.y
            if ads["pos_noise"] > 0:
                ox += self._prng.gauss(0, ads["pos_noise"])
                oy += self._prng.gauss(0, ads["pos_noise"])
            s, off, _, _ = project_to_polyline((ox, oy), self.route_poly)
            ahead = s - self.ego_s
            if ahead <= 0:
                continue
            if abs(off) < e.width / 2 + o.width / 2 + ads["corridor_margin"]:
                g = ahead - e.length / 2 - o.length / 2
                if g < gap:
                    gap, lead_v = g, o.v * math.cos(_wrap(o.yaw - e.yaw))
        # red light -> virtual stopped obstacle at the stop line
        for s_stop, tl_id in self._stop_lines:
            d = s_stop - self.ego_s - e.length / 2
            if d < -0.5:
                continue
            st = self.signals.get(tl_id, "green")
            stop = "red" in st or (ads["yellow_is_stop"] and ("yellow" in st or "amber" in st))
            if stop and e.v * e.v / (2 * ads["max_decel"]) < d + 0.5:
                if d < gap:
                    gap, lead_v = d, 0.0
        # goal -> virtual obstacle at goal
        if self.goal_s is not None:
            d = self.goal_s - self.ego_s
            if d < gap + ads["min_gap"]:
                gap, lead_v = d + ads["min_gap"] - 0.5, 0.0
            if d < 1.0 and e.v < 0.3:
                self.goal_reached = True
                self.ego_action = "ARRIVED_GOAL"
        # IDM
        a_max, b = ads["max_accel"], ads["comfort_decel"]
        dv = e.v - lead_v
        s_star = ads["min_gap"] + e.v * ads["time_headway"] + e.v * dv / (2 * math.sqrt(a_max * b))
        acc = a_max * (1 - (e.v / max(v0, 0.1)) ** 4)
        if gap < float("inf"):
            acc -= a_max * (max(s_star, 0.0) / max(gap, 0.1)) ** 2
        acc = max(-ads["max_decel"], min(a_max, acc))
        e.a = acc
        e.v = max(0.0, e.v + acc * self.dt)
        self.ego_s = min(self.ego_s + e.v * self.dt, self.route_len)
        # pose on route polyline
        x, y, yaw = self._pose_on_route(self.ego_s)
        e.x, e.y, e.yaw = x, y, yaw
        n = self.map.nearest_lanelet((x, y), yaw, radius=5.0)
        if n:
            e.lanelet = n[0]

    def _pose_on_route(self, s):
        acc = 0.0
        P = self.route_poly
        for a, b in zip(P, P[1:]):
            L = math.dist(a, b)
            if acc + L >= s:
                t = 0.0 if L < 1e-9 else (s - acc) / L
                return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, math.atan2(b[1] - a[1], b[0] - a[0])
            acc += L
        a, b = P[-2], P[-1]
        return b[0], b[1], math.atan2(b[1] - a[1], b[0] - a[0])

    # ----------------------------------------------------------------- state
    def _state(self):
        ents = {}
        rects = {}
        for e in self.ents.values():
            if not e.alive:
                continue
            ents[e.name] = {"x": e.x, "y": e.y, "z": e.z, "yaw": e.yaw, "speed": e.v,
                            "accel": e.a, "lanelet_id": e.lanelet or -1, "s": e.s,
                            "offset": e.offset}
            rects[e.name] = _corners(e.x, e.y, e.yaw, e.length, e.width)
        collisions = []
        ego = rects.get("ego")
        if ego is not None:
            for n, r in rects.items():
                if n != "ego" and _sat_overlap(ego, r):
                    collisions.append(["ego", n])
        return {
            "ok": True,
            "time": self.t,
            "entities": ents,
            "collisions": collisions,
            "ego": {"action": self.ego_action, "mrm_state": "NORMAL", "emergency": "NORMAL",
                    "engaged": self.engaged, "goal_reached": self.goal_reached,
                    "route": self.route},
            "signals": {str(k): v for k, v in self.signals.items()},
        }
