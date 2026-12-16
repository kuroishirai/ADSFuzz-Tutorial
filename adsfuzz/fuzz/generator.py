"""Structural fuzzing: scenario *genomes* -> generated Scenic programs.

Parameter fuzzing (space.py) explores the distribution a fixed Scenic program
describes.  Structural fuzzing changes the program itself: which actors exist,
what they do, where they are anchored, how signals behave
(DriveFuzz / ScenarioFuzz-style seed mutation, but the seed is a Scenic program).

A genome has three sections, one per fuzz target (``targets/generated.py``)::

    {"ego":     {"route": 12, "start_s": 10.0, "goal_back_off": 8.0,
                 "timeout_s": 75, "end": "timeout", "end_frac": 1.0},
     "signals": {"ego": [["green", 8.0], ["yellow", 3.0], ["red", 20.0]],
                 "cross": [["red", 1e6]], "offset_s": 0.0},
     "actors":  [{"type": "violator", "anchor": 0, "vehicle": "Car",
                  "params": {"speed": 10.0, "runup": 35.0, "ttc_margin": 0.3},
                  "appear_t": null, "despawn_t": null}, ...]}

The older flat format ({"route", "ego_start_s", "timeout_s", "signals":
{"ego": "green", "cross": "red"}, "actors"}) is still accepted.

Anchors index the hazard catalogue of the route (mapapi.hazards): crossing
lanes, crosswalks, adjacent lanes, or arc-length positions on the route.  This
keeps generated programs physically meaningful while the *structure* varies.

Because the genome is concrete, the generated Scenic code contains no random
branching, sidestepping Scenic's "object existence can't depend on random
values" limitation (slide 13).  Objects that appear during the run are spawned
far away and moved in with SetPositionAction at ``appear_t`` (the slide's
work-around); ``despawn_t`` removes them with DespawnEntityAction.
"""
from __future__ import annotations

import copy
import json
import math
import random
from typing import Any, Dict, List, Optional

from .space import ParamSpec

VEHICLES = ["Car", "Truck", "Bus", "Motorcycle"]

# actor type -> (anchor kind, param specs)
ACTOR_SPECS: Dict[str, Dict[str, Any]] = {
    "violator": {"anchor": "crossing", "params": [
        ParamSpec("speed", "float", 4.0, 16.0), ParamSpec("runup", "float", 15.0, 60.0),
        ParamSpec("ttc_margin", "float", -1.5, 2.0)]},
    "ped_cross": {"anchor": "crosswalk", "params": [
        ParamSpec("speed", "float", 0.6, 3.0), ParamSpec("trigger", "float", 5.0, 50.0),
        ParamSpec("reverse", "bool")]},
    "lead_brake": {"anchor": "route", "params": [
        ParamSpec("gap", "float", 10.0, 60.0), ParamSpec("speed", "float", 3.0, 14.0),
        ParamSpec("trigger", "float", 5.0, 40.0)]},
    "cut_in": {"anchor": "adjacent", "params": [
        ParamSpec("frac", "float", 0.1, 0.9), ParamSpec("speed", "float", 4.0, 15.0),
        ParamSpec("trigger", "float", 5.0, 30.0)]},
    "static_obstacle": {"anchor": "route", "params": [
        ParamSpec("gap", "float", 20.0, 120.0), ParamSpec("offset", "float", -1.8, 1.8)]},
    "cruise": {"anchor": "route", "params": [
        ParamSpec("gap", "float", 8.0, 80.0), ParamSpec("speed", "float", 2.0, 14.0)]},
    # free-form actors: a short program of Actions (covers every Action of slide 7)
    "scripted_vehicle": {"anchor": "any", "params": [
        ParamSpec("gap", "float", -30.0, 90.0), ParamSpec("offset", "float", -3.5, 3.5),
        ParamSpec("speed", "float", 0.0, 15.0)]},
    "scripted_pedestrian": {"anchor": "any", "params": [
        ParamSpec("gap", "float", 5.0, 90.0), ParamSpec("offset", "float", -6.0, 6.0),
        ParamSpec("speed", "float", 0.0, 3.0)]},
}

# Actions usable by scripted actors (slide 7).  Pedestrians: walk_to / stop.
VEHICLE_ACTIONS = ["speed", "accel", "follow_lane", "lane_change", "follow_trajectory",
                   "drive_to", "drive_straight", "set_pose", "despawn"]
PEDESTRIAN_ACTIONS = ["speed", "follow_trajectory", "walk_to", "set_pose", "stop", "despawn"]

SIGNAL_STATES = ["green", "yellow", "red"]


# ------------------------------------------------------------------ sections
def sample_ego(rng: random.Random, n_routes: int, timeout_s: float = 75.0) -> Dict[str, Any]:
    return {"route": rng.randrange(n_routes), "start_s": rng.uniform(3.0, 25.0),
            "goal_back_off": rng.uniform(5.0, 30.0), "timeout_s": timeout_s,
            "end": rng.choice(["timeout", "timeout", "reach"]), "end_frac": rng.uniform(0.5, 1.0)}


def mutate_ego(g: Dict[str, Any], rng: random.Random, n_routes: int) -> Dict[str, Any]:
    g = dict(g)
    op = rng.choice(["start", "start", "goal", "end", "route"])
    if op == "start":
        g["start_s"] = min(30.0, max(2.0, g["start_s"] + rng.gauss(0, 5)))
    elif op == "goal":
        g["goal_back_off"] = min(60.0, max(3.0, g.get("goal_back_off", 8.0) + rng.gauss(0, 8)))
    elif op == "end":
        g["end"] = "reach" if g.get("end") == "timeout" else "timeout"
        g["end_frac"] = min(1.0, max(0.3, g.get("end_frac", 1.0) + rng.gauss(0, 0.15)))
    else:
        g["route"] = rng.randrange(n_routes)
    return g


def _program(rng: random.Random, first: Optional[str] = None) -> List[list]:
    n = rng.choice([1, 1, 2, 3, 4])
    prog = []
    for i in range(n):
        st = first if (i == 0 and first) else rng.choice(SIGNAL_STATES)
        prog.append([st, round(rng.uniform(2.0, 25.0), 2) if i < n - 1 else 1e6])
    return prog


def sample_signals(rng: random.Random) -> Dict[str, Any]:
    return {"ego": _program(rng, "green") if rng.random() < 0.6 else _program(rng),
            "cross": _program(rng), "offset_s": rng.uniform(0.0, 10.0)}


def mutate_signals(g: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
    g = copy.deepcopy(g)
    k = rng.choice(["ego", "cross"])
    prog = g[k]
    op = rng.choice(["color", "duration", "add", "remove", "new", "offset"])
    if op == "color":
        i = rng.randrange(len(prog))
        prog[i][0] = rng.choice([s for s in SIGNAL_STATES if s != prog[i][0]])
    elif op == "duration" and len(prog) > 1:
        i = rng.randrange(len(prog) - 1)
        prog[i][1] = round(min(40.0, max(0.5, prog[i][1] + rng.gauss(0, 4))), 2)
    elif op == "add" and len(prog) < 5:
        prog.insert(len(prog) - 1, [rng.choice(SIGNAL_STATES), round(rng.uniform(1.0, 15.0), 2)])
    elif op == "remove" and len(prog) > 1:
        prog.pop(rng.randrange(len(prog) - 1))
    elif op == "offset":
        g["offset_s"] = min(20.0, max(0.0, g.get("offset_s", 0.0) + rng.gauss(0, 3)))
    else:
        g[k] = _program(rng)
    return g


class ActorGen:
    """Sampling / mutation of the actor list for a given route."""

    def __init__(self, max_actors: int = 5, types: Optional[List[str]] = None,
                 lifecycle_prob: float = 0.25):
        from ..scenic_ss2 import mapapi

        self.mapapi = mapapi
        self.max_actors = max_actors
        self.types = list(types or ACTOR_SPECS)
        self.lifecycle_prob = lifecycle_prob

    def _anchors(self, route: int, kind: str) -> int:
        if kind in ("route", "any"):
            return 1
        return len(self.mapapi.hazards(route)[kind])

    def _steps(self, t: str, rng: random.Random) -> List[dict]:
        acts = VEHICLE_ACTIONS if t == "scripted_vehicle" else PEDESTRIAN_ACTIONS
        steps = []
        for _ in range(rng.randint(1, 3)):
            a = rng.choice(acts)
            steps.append({"trig": rng.choice(["time", "dist"]),
                          "at": round(rng.uniform(0.0, 20.0), 2),
                          "dist": round(rng.uniform(5.0, 60.0), 2),
                          "a": a, "v": round(rng.uniform(0.0, 15.0 if "vehicle" in t else 3.0), 2),
                          "acc": round(rng.uniform(-6.0, 4.0), 2),
                          "dir": rng.choice(["left", "right"]),
                          "ds": round(rng.uniform(-20.0, 60.0), 2),
                          "doff": round(rng.uniform(-4.0, 4.0), 2)})
        return steps

    def random_actor(self, route: int, rng: random.Random) -> Dict[str, Any]:
        types = [t for t in self.types if self._anchors(route, ACTOR_SPECS[t]["anchor"]) > 0]
        t = rng.choice(types)
        spec = ACTOR_SPECS[t]
        a = {"type": t, "anchor": rng.randrange(max(1, self._anchors(route, spec["anchor"]))),
             "vehicle": rng.choice(VEHICLES),
             "params": {p.name: p.sample(rng) for p in spec["params"]},
             "appear_t": None, "despawn_t": None}
        if t.startswith("scripted"):
            a["steps"] = self._steps(t, rng)
        if rng.random() < self.lifecycle_prob:
            a["appear_t"] = round(rng.uniform(1.0, 30.0), 2)
        if rng.random() < self.lifecycle_prob:
            a["despawn_t"] = round(rng.uniform(5.0, 60.0), 2)
        return a

    def sample(self, route: int, rng: random.Random) -> List[dict]:
        n = rng.randint(1, max(1, self.max_actors - 2))
        return [self.random_actor(route, rng) for _ in range(n)]

    def mutate(self, acts: List[dict], route: int, rng: random.Random) -> List[dict]:
        acts = copy.deepcopy(acts)
        ops = ["perturb", "perturb", "perturb", "add", "remove", "retype", "reanchor",
               "vehicle", "lifecycle", "steps"]
        op = rng.choice(ops)
        if op == "add" and len(acts) < self.max_actors:
            acts.append(self.random_actor(route, rng))
        elif op == "remove" and len(acts) > 1:
            acts.pop(rng.randrange(len(acts)))
        elif op == "retype" and acts:
            acts[rng.randrange(len(acts))] = self.random_actor(route, rng)
        elif op == "reanchor" and acts:
            a = rng.choice(acts)
            n = self._anchors(route, ACTOR_SPECS[a["type"]]["anchor"])
            a["anchor"] = rng.randrange(max(1, n))
        elif op == "vehicle" and acts:
            rng.choice(acts)["vehicle"] = rng.choice(VEHICLES)
        elif op == "lifecycle" and acts:
            a = rng.choice(acts)
            k = rng.choice(["appear_t", "despawn_t"])
            a[k] = None if a.get(k) is not None and rng.random() < 0.5 else \
                round(rng.uniform(1.0, 30.0 if k == "appear_t" else 60.0), 2)
        elif op == "steps" and any(a["type"].startswith("scripted") for a in acts):
            a = rng.choice([a for a in acts if a["type"].startswith("scripted")])
            if rng.random() < 0.5 or not a.get("steps"):
                a["steps"] = self._steps(a["type"], rng)
            else:
                i = rng.randrange(len(a["steps"]))
                a["steps"][i] = self._steps(a["type"], rng)[0]
        elif acts:  # perturb
            a = rng.choice(acts)
            spec = {p.name: p for p in ACTOR_SPECS[a["type"]]["params"]}
            name = rng.choice(list(spec))
            a["params"][name] = spec[name].mutate(a["params"][name], rng)
        return acts

    def crossover(self, a: List[dict], b: List[dict], rng: random.Random) -> List[dict]:
        pool = copy.deepcopy(a + b)
        rng.shuffle(pool)
        return pool[: max(1, min(self.max_actors, (len(a) + len(b)) // 2))]


class GenomeSpace:
    """All three sections together (``adsfuzz fuzz --structural``)."""

    def __init__(self, n_routes: int = 64, max_actors: int = 5, timeout_s: float = 75.0):
        from ..scenic_ss2 import mapapi

        self.n_routes = min(n_routes, len(mapapi.ego_routes()))
        self.timeout_s = timeout_s
        self.actors = ActorGen(max_actors)

    def sample(self, rng: random.Random) -> Dict[str, Any]:
        ego = sample_ego(rng, self.n_routes, self.timeout_s)
        return {"ego": ego, "signals": sample_signals(rng),
                "actors": self.actors.sample(ego["route"], rng)}

    def mutate(self, g: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
        g = normalize(copy.deepcopy(g))
        r = rng.random()
        if r < 0.15:
            old = g["ego"]["route"]
            g["ego"] = mutate_ego(g["ego"], rng, self.n_routes)
            if g["ego"]["route"] != old:
                g["actors"] = self.actors.sample(g["ego"]["route"], rng)
        elif r < 0.3:
            g["signals"] = mutate_signals(g["signals"], rng)
        else:
            g["actors"] = self.actors.mutate(g["actors"], g["ego"]["route"], rng)
        return g

    def crossover(self, a: Dict[str, Any], b: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
        a, b = normalize(a), normalize(b)
        if a["ego"]["route"] != b["ego"]["route"]:
            return copy.deepcopy(a if rng.random() < 0.5 else b)
        c = copy.deepcopy(a)
        c["actors"] = self.actors.crossover(a["actors"], b["actors"], rng)
        c["signals"] = copy.deepcopy((a if rng.random() < 0.5 else b)["signals"])
        return c


# ------------------------------------------------------------------ codegen
DEFAULT_EGO = {"route": 0, "start_s": 10.0, "goal_back_off": 8.0, "timeout_s": 75.0,
               "end": "timeout", "end_frac": 1.0}
DEFAULT_SIGNALS = {"ego": [["green", 1e6]], "cross": [["red", 1e6]], "offset_s": 0.0}


def normalize(g: Dict[str, Any]) -> Dict[str, Any]:
    """Accept the old flat genome and fill missing sections with defaults."""
    if "ego" in g and isinstance(g["ego"], dict):
        out = dict(g)
    else:  # old format
        sig = g.get("signals", {}) or {}
        out = {"ego": {**DEFAULT_EGO, "route": int(g.get("route", 0)),
                       "start_s": float(g.get("ego_start_s", 10.0)),
                       "timeout_s": float(g.get("timeout_s", 70.0))},
               "signals": {"ego": [[sig.get("ego", "green"), 1e6]],
                           "cross": [[sig.get("cross", "red"), 1e6]], "offset_s": 0.0},
               "actors": list(g.get("actors", []))}
    out.setdefault("ego", dict(DEFAULT_EGO))
    out["ego"] = {**DEFAULT_EGO, **out["ego"]}
    out.setdefault("signals", copy.deepcopy(DEFAULT_SIGNALS))
    out.setdefault("actors", [])
    return out


def _f(x: float) -> str:
    return repr(round(float(x), 4))


def _xy(p) -> List[float]:
    return [round(float(p[0]), 3), round(float(p[1]), 3)]


def _route_xy(R, s: float, off: float = 0.0):
    s = min(max(0.5, s), R.length - 0.5)
    x, y, yaw = R.pose_at(s, off)
    return x, y, yaw


def _step_spec(st: dict, R, ego_s: float, home_s: float, is_ped: bool) -> dict:
    """Concrete Action spec (coordinates resolved on the route)."""
    a = st["a"]
    spec = {"trig": st.get("trig", "time"), "at": float(st.get("at", 0.0)),
            "dist": float(st.get("dist", 30.0)), "a": a}
    target_s = home_s + float(st.get("ds", 20.0))
    if a == "speed":
        spec["v"] = float(st.get("v", 5.0))
    elif a == "accel":
        spec["acc"] = float(st.get("acc", 1.0))
    elif a == "lane_change":
        spec["dir"] = st.get("dir", "left")
    elif a in ("drive_to", "walk_to"):
        x, y, yaw = _route_xy(R, target_s, float(st.get("doff", 0.0)))
        spec.update({"x": x, "y": y, "h": yaw - math.pi / 2,
                     "v": float(st.get("v", 1.4 if is_ped else 8.0))})
    elif a == "set_pose":
        # jump to a point relative to where ego is expected (cut-in / sudden appearance)
        x, y, yaw = _route_xy(R, ego_s + 15.0 + float(st.get("ds", 20.0)) * 0.5,
                              float(st.get("doff", 0.0)))
        spec.update({"x": x, "y": y, "h": yaw - math.pi / 2, "v": float(st.get("v", 0.0))})
    elif a == "follow_trajectory":
        # cross the route laterally (pedestrians) / swerve across lanes (vehicles)
        x0, y0, yaw = _route_xy(R, target_s, float(st.get("doff", 0.0)))
        nx, ny = -math.sin(yaw), math.cos(yaw)
        span = 8.0 if is_ped else 4.0
        pts = [[x0 + nx * span * (1 - 2 * k / 4), y0 + ny * span * (1 - 2 * k / 4)]
               for k in range(5)]
        if not is_ped:
            pts = [[x0 + math.cos(yaw) * 6 * k + nx * (k - 2) * 0.9,
                    y0 + math.sin(yaw) * 6 * k + ny * (k - 2) * 0.9] for k in range(5)]
        spec.update({"pts": [_xy(p) for p in pts], "v": max(0.5, float(st.get("v", 2.0)))})
    return spec


def to_scenic(g: Dict[str, Any]) -> str:
    """Render a genome as a self-contained Scenic program."""
    from ..scenic_ss2 import mapapi

    g = normalize(g)
    E, S = g["ego"], g["signals"]
    routes = mapapi.ego_routes()
    route = int(E["route"]) % len(routes)
    H = mapapi.hazards(route)
    R = routes[route]
    ego_s = float(E["start_s"])
    gx, gy, gyaw = R.pose_at(max(ego_s + 10.0, R.length - float(E.get("goal_back_off", 8.0))))
    L: List[str] = [
        "# AUTO-GENERATED by adsfuzz.fuzz.generator -- genome:",
        "# " + json.dumps(g, sort_keys=True),
        "model adsfuzz.scenic_ss2.model",
        "from adsfuzz.scenic_ss2 import mapapi",
        f"param domain_timeout_s = {_f(E.get('timeout_s', 75))}",
        f"ROUTE = {route}",
        f"ego = new EgoCar at mapapi.routePoint(ROUTE, {_f(ego_s)}), "
        f"facing mapapi.routeHeading(ROUTE, {_f(ego_s)}), "
        f"with goal ({_f(gx)}, {_f(gy)}, {_f(gyaw)})",
    ]
    bx0, by0, _, _ = mapapi.get_map().bounds
    cross_signals = set()
    for i, a in enumerate(g["actors"]):
        t, p, veh = a["type"], a["params"], a.get("vehicle", "Car")
        name = f"a{i}"
        obj = None        # (class, position expr, heading expr, behavior expr)
        if t == "violator" and H["crossing"]:
            C = H["crossing"][a["anchor"] % len(H["crossing"])]
            s = max(0.0, C["run_up"] - p["runup"])
            obj = (veh, f"mapapi.alongPoint({C['upstream']}, {_f(s)})",
                   f"mapapi.alongHeading({C['upstream']}, {_f(s)})",
                   f"SignalViolator({_f(p['speed'])}, "
                   f"mapapi.route_conflict_point(ROUTE, {_f(C['s_route'])}), 60.0, {_f(p['ttc_margin'])}, "
                   f"mapapi.chainPoints({C['upstream']}, {_f(s)}))")
            if C["signal_id"] is not None:
                cross_signals.add(C["signal_id"])
        elif t == "ped_cross" and H["crosswalk"]:
            C = H["crosswalk"][a["anchor"] % len(H["crosswalk"])]
            rev = bool(p.get("reverse"))
            f0 = 0.98 if rev else 0.02
            # walk all the way across and ~3 m onto the sidewalk (leave the crosswalk)
            obj = ("Pedestrian", f"mapapi.lanePoint({C['lanelet']}, {f0})",
                   f"mapapi.laneHeading({C['lanelet']}, {f0})",
                   f"CrossRoad({_f(p['speed'])}, mapapi.laneEndBeyond({C['lanelet']}, 3.0, {rev}), "
                   f"{_f(p['trigger'])})")
        elif t == "cut_in" and H["adjacent"]:
            C = H["adjacent"][a["anchor"] % len(H["adjacent"])]
            direction = "right" if C["side"] == "left" else "left"
            obj = (veh, f"mapapi.lanePoint({C['lanelet']}, {_f(p['frac'])})",
                   f"mapapi.laneHeading({C['lanelet']}, {_f(p['frac'])})",
                   f"CutIn({_f(p['speed'])}, {_f(p['trigger'])}, \"{direction}\")")
        elif t in ("lead_brake", "cruise", "static_obstacle"):
            s = min(R.length - 5.0, ego_s + float(p["gap"]))
            if t == "static_obstacle":
                obj = ("Obstacle", f"mapapi.routePoint(ROUTE, {_f(s)}, {_f(p['offset'])})",
                       f"mapapi.routeHeading(ROUTE, {_f(s)})", None)
            elif t == "lead_brake":
                obj = (veh, f"mapapi.routePoint(ROUTE, {_f(s)})", f"mapapi.routeHeading(ROUTE, {_f(s)})",
                       f"SuddenBrake({_f(p['speed'])}, {_f(p['trigger'])})")
            else:
                obj = (veh, f"mapapi.routePoint(ROUTE, {_f(s)})", f"mapapi.routeHeading(ROUTE, {_f(s)})",
                       f"Cruise({_f(p['speed'])})")
        elif t.startswith("scripted"):
            is_ped = t == "scripted_pedestrian"
            s = min(R.length - 3.0, max(1.0, ego_s + float(p["gap"])))
            # don't spawn on top of ego
            off = float(p["offset"])
            if abs(s - ego_s) < 8.0 and abs(off) < 2.5:
                s = ego_s + 8.0
            steps = [_step_spec(st, R, ego_s, s, is_ped) for st in a.get("steps", [])]
            obj = ("Pedestrian" if is_ped else veh,
                   f"mapapi.routePoint(ROUTE, {_f(s)}, {_f(off)})",
                   f"mapapi.routeHeading(ROUTE, {_f(s)})",
                   f"Scripted({_f(p['speed'])}, {json.dumps(steps)})")
        if obj is None:
            continue
        cls, pos, hdg, beh = obj
        appear, despawn = a.get("appear_t"), a.get("despawn_t")
        if appear is None and despawn is None:
            spec = f"{name} = new {cls} at {pos}, facing {hdg}"
            L.append(spec + (f", with behavior {beh}" if beh else ""))
            continue
        # lifecycle wrapper: hide far away until appear_t, despawn at despawn_t
        L.append(f"{name}_home = {pos}")
        L.append(f"{name}_hdg = {hdg}")
        at = f"{name}_home"
        if appear is not None:
            at = f"({_f(bx0 - 300.0 - 15.0 * i)} @ {_f(by0 - 300.0)})"
        inner = beh or "Idle()"
        L.append(f"{name} = new {cls} at {at}, facing {name}_hdg, "
                 f"with behavior Lifecycle({inner}, "
                 f"{'None' if appear is None else _f(appear)}, {name}_home, {name}_hdg, "
                 f"{'None' if despawn is None else _f(despawn)})")
    # traffic lights
    ego_sigs = sorted(set(mapapi.signals_on_route(route)))
    off = float(S.get("offset_s", 0.0))

    def prog(p):
        states = json.dumps([str(x[0]) for x in p])
        durs = "[" + ", ".join(_f(x[1]) for x in p) + "]"
        return states, durs

    for grp, ids in (("ego", ego_sigs), ("cross", sorted(cross_signals - set(ego_sigs)))):
        states, durs = prog(S.get(grp) or DEFAULT_SIGNALS[grp])
        for k, sid in enumerate(ids):
            L.append(f"sig_{grp}{k} = new TrafficSignal with signal_id {sid}, "
                     f"with behavior SignalProgram({states}, {durs}, {_f(off)})")
    if E.get("end") == "reach":
        ex, ey, _ = R.pose_at(min(R.length - 1.0, max(ego_s + 15.0, R.length * float(E.get("end_frac", 1.0)))))
        L.append(f"terminate when (distance from ego to ({_f(ex)} @ {_f(ey)})) < 4.0")
    L.append("terminate after globalParameters.domain_timeout_s seconds")
    return "\n".join(L) + "\n"
