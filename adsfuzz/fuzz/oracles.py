"""Test oracles + continuous safety metrics computed from a run trace.

Violations (discrete, "bugs"):
  collision         ego footprint overlaps another entity
  near_miss         min footprint distance below threshold (no collision)
  hard_brake        ego deceleration beyond threshold
  red_light         ego leaves a signalised lanelet while its signal is red
  off_road          ego centre outside any road/crosswalk lanelet for > t
  speeding          ego faster than lanelet speed limit * factor
  stuck             ego stands still for > t without reaching the goal
  goal_not_reached  run ended (timeout) without arriving
  mrm               Autoware entered a minimum-risk-maneuver / emergency state

Metrics (continuous, used as fuzzing feedback):
  min_dist, min_ttc, max_decel, max_jerk, progress, ...
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..bridge.lite import _corners, rect_distance
from ..map.lanelet2 import LaneletMap

DEFAULT_ORACLE_CFG = {
    "near_miss_m": 0.3,
    "hard_brake_mps2": 6.0,
    "off_road_s": 1.0,
    "speeding_factor": 1.2,
    "stuck_s": 30.0,
    "ttc_horizon_s": 6.0,
    "ignore_first_s": 0.5,
    "mrm_ignore_first_s": 3.0,   # Autoware reports a stale MRM state right after engaging
    "mrm_min_duration_s": 0.5,   # one MRM episode at least this long -> violation
    "mrm_total_s": 1.0,          # ...or MRM accumulated over the run at least this long
    "enabled": ["collision", "near_miss", "hard_brake", "red_light", "off_road",
                "speeding", "stuck", "goal_not_reached", "mrm"],
}

_OK_MRM = {"", "NORMAL", "UNKNOWN", "NONE", "MRM_NORMAL", "MRM_UNKNOWN"}


@dataclass
class Violation:
    kind: str
    time: float
    detail: Dict[str, Any] = field(default_factory=dict)

    def signature(self) -> str:
        """Coarse signature for de-duplication (kind + counterpart kind + where)."""
        d = self.detail
        parts = [self.kind, str(d.get("other_kind", "")), str(d.get("lanelet", ""))]
        return "|".join(parts)

    def to_dict(self):
        return {"kind": self.kind, "time": round(self.time, 3), "detail": self.detail,
                "signature": self.signature()}


@dataclass
class Verdict:
    violations: List[Violation]
    metrics: Dict[str, float]
    fitness: float

    @property
    def failed(self) -> bool:
        return bool(self.violations)

    def to_dict(self):
        return {"failed": self.failed, "fitness": self.fitness, "metrics": self.metrics,
                "violations": [v.to_dict() for v in self.violations]}


def _ttc(e, o, ego_len, ego_w, o_len, o_w, horizon) -> float:
    """Constant-velocity time to collision using circle approximations."""
    px, py = o["x"] - e["x"], o["y"] - e["y"]
    vx = o.get("speed", 0) * math.cos(o["yaw"]) - e.get("speed", 0) * math.cos(e["yaw"])
    vy = o.get("speed", 0) * math.sin(o["yaw"]) - e.get("speed", 0) * math.sin(e["yaw"])
    R = 0.5 * math.hypot(ego_len, ego_w) * 0.75 + 0.5 * math.hypot(o_len, o_w) * 0.75
    a = vx * vx + vy * vy
    b = 2 * (px * vx + py * vy)
    c = px * px + py * py - R * R
    if c <= 0:
        return 0.0
    if a < 1e-9:
        return math.inf
    disc = b * b - 4 * a * c
    if disc < 0:
        return math.inf
    t = (-b - math.sqrt(disc)) / (2 * a)
    return t if 0 <= t <= horizon else math.inf


def evaluate(trace: dict, lmap: Optional[LaneletMap] = None, cfg: Optional[dict] = None) -> Verdict:
    cfg = {**DEFAULT_ORACLE_CFG, **(cfg or {})}
    enabled = set(cfg["enabled"])
    frames = trace.get("frames", [])
    ents = trace.get("entities", {})
    dt = trace.get("dt", 0.05)
    egod = ents.get("ego", {}).get("dims", {"length": 4.89, "width": 1.92})
    V: List[Violation] = []
    seen = set()

    def add(kind, t, **detail):
        key = (kind, detail.get("other"), detail.get("lanelet"))
        if kind in enabled and key not in seen:
            seen.add(key)
            V.append(Violation(kind, t, detail))

    min_dist, min_ttc = math.inf, math.inf
    max_decel = max_jerk = 0.0
    prev_v = prev_a = None
    still_since = None
    longest_still = 0.0
    off_since = None
    prev_lanelet = None
    goal_reached = False
    max_speed_ratio = 0.0
    closest = None
    mrm_since = None
    mrm_total = 0.0
    mrm_first = None

    for f in frames:
        t = f["t"]
        e = f["ents"].get("ego")
        if e is None:
            continue
        egod_l, egod_w = egod.get("length", 4.89), egod.get("width", 1.92)
        er = _corners(e["x"], e["y"], e["yaw"], egod_l, egod_w)
        for pair in f.get("col", []):
            other = pair[1] if pair[0] == "ego" else pair[0]
            add("collision", t, other=other, other_kind=ents.get(other, {}).get("kind", "?"),
                ego_speed=round(e.get("speed", 0), 2), lanelet=e.get("lanelet_id"))
        for n, o in f["ents"].items():
            if n == "ego":
                continue
            od = ents.get(n, {}).get("dims", {"length": 1.0, "width": 1.0})
            orr = _corners(o["x"], o["y"], o["yaw"], od.get("length", 1), od.get("width", 1))
            d = rect_distance(er, orr)
            if d < min_dist:
                min_dist, closest = d, n
            if t >= cfg["ignore_first_s"]:
                tt = _ttc(e, o, egod_l, egod_w, od.get("length", 1), od.get("width", 1),
                          cfg["ttc_horizon_s"])
                min_ttc = min(min_ttc, tt)
        # kinematics
        v = e.get("speed", 0.0)
        if prev_v is not None and t >= cfg["ignore_first_s"]:
            a = (v - prev_v) / dt
            max_decel = max(max_decel, -a)
            if prev_a is not None:
                max_jerk = max(max_jerk, abs(a - prev_a) / dt)
            if -a > cfg["hard_brake_mps2"]:
                add("hard_brake", t, decel=round(-a, 2), lanelet=e.get("lanelet_id"))
            prev_a = a
        prev_v = v
        # standstill
        if v < 0.1:
            still_since = t if still_since is None else still_since
            longest_still = max(longest_still, t - still_since)
        else:
            still_since = None
        egoinfo = f.get("ego", {})
        goal_reached = goal_reached or bool(egoinfo.get("goal_reached"))
        mrm = str(egoinfo.get("mrm_state", "")).upper()
        if mrm not in _OK_MRM and t >= cfg["mrm_ignore_first_s"]:
            mrm_since = t if mrm_since is None else mrm_since
            mrm_total += dt
            mrm_first = t if mrm_first is None else mrm_first
            if t - mrm_since >= cfg["mrm_min_duration_s"] or mrm_total >= cfg["mrm_total_s"]:
                add("mrm", mrm_first, state=mrm, episode_s=round(t - mrm_since, 2),
                    total_s=round(mrm_total, 2))
        else:
            mrm_since = None
        # map-based oracles
        if lmap is not None:
            lid = e.get("lanelet_id")
            if not lmap.on_road((e["x"], e["y"])):
                off_since = t if off_since is None else off_since
                if t - off_since > cfg["off_road_s"]:
                    add("off_road", t, x=round(e["x"], 1), y=round(e["y"], 1))
            else:
                off_since = None
            ll = lmap.lanelets.get(lid) if lid is not None else None
            if ll is not None and ll.speed_limit_kmh:
                ratio = v / (ll.speed_limit_kmh / 3.6)
                max_speed_ratio = max(max_speed_ratio, ratio)
                if ratio > cfg["speeding_factor"]:
                    add("speeding", t, lanelet=lid, speed=round(v, 2))
            if prev_lanelet is not None and lid != prev_lanelet and prev_lanelet in lmap.lanelets:
                tl = lmap.traffic_light_for_lanelet(prev_lanelet)
                if tl is not None and lid in lmap.lanelets[prev_lanelet].successors:
                    st = str(f.get("sig", {}).get(tl.id, f.get("sig", {}).get(str(tl.id), "")))
                    if "red" in st:
                        add("red_light", t, lanelet=prev_lanelet, signal=tl.id)
            prev_lanelet = lid

    end_t = frames[-1]["t"] if frames else 0.0
    collided = any(v.kind == "collision" for v in V)
    if not goal_reached and not collided:
        if longest_still > cfg["stuck_s"]:
            add("stuck", end_t, still_s=round(longest_still, 1))
        add("goal_not_reached", end_t)
    if min_dist < cfg["near_miss_m"] and not collided:
        add("near_miss", end_t, other=closest, other_kind=ents.get(closest, {}).get("kind", "?"),
            min_dist=round(min_dist, 3))

    metrics = {
        "min_dist": min_dist if min_dist < math.inf else 1e3,
        "min_ttc": min_ttc if min_ttc < math.inf else 1e3,
        "max_decel": max_decel,
        "max_jerk": max_jerk,
        "longest_still_s": longest_still,
        "max_speed_ratio": max_speed_ratio,
        "goal_reached": float(goal_reached),
        "mrm_total_s": mrm_total,
        "sim_time": end_t,
        "closest": closest,
    }
    return Verdict(V, metrics, fitness(metrics, V))


SEVERITY = {"collision": 10.0, "red_light": 4.0, "near_miss": 3.0, "off_road": 3.0,
            "mrm": 3.0, "hard_brake": 2.0, "speeding": 1.0, "stuck": 1.0,
            "goal_not_reached": 0.5}


def fitness(m: dict, V: List[Violation]) -> float:
    """Higher = more dangerous/interesting.  Smooth part guides search before any
    violation is found (AV-Fuzzer / DriveFuzz style feedback)."""
    smooth = (2.0 / (1.0 + m["min_dist"])
              + max(0.0, 3.0 - min(m["min_ttc"], 3.0)) / 3.0
              + min(m["max_decel"], 10.0) / 10.0)
    return smooth + sum(SEVERITY.get(v.kind, 1.0) for v in V)
