"""Execute one test case: (scenario, params, seed) -> trace -> verdict.

A test case is a plain dict so it can be stored in the corpus and replayed:

    {"id": "...", "scenario": "scenarios/x.scenic", "params": {...}, "seed": 0,
     "source": "<optional generated Scenic code>"}

If ``source`` is set (structural fuzzing), it is written next to the result and
run instead of ``scenario``.
"""
from __future__ import annotations

import gzip
import json
import os
import random
import re
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from .fuzz.oracles import Verdict, evaluate
from .map.lanelet2 import load_map


@dataclass
class BackendConfig:
    kind: str = "lite"                 # lite | ss2
    lanelet2_map: str = ""             # path to lanelet2_map.osm
    timestep: float = 0.05
    engage_timeout: float = 300.0
    # ego speed cap [m/s].  Autoware 2.1.1 ships with max_vel 4.17 m/s (15 km/h); the image
    # raises that ceiling to 16.67 m/s and this value is applied as Autoware's velocity limit.
    ego_max_speed: Optional[float] = 11.11
    ads: Dict[str, Any] = field(default_factory=dict)        # lite ADS knobs
    stack: Dict[str, Any] = field(default_factory=dict)      # StackConfig overrides (ss2)
    stop_on_collision: bool = True
    stop_on_goal: bool = True
    default_signal_state: Optional[str] = "green"
    default_signal_scope: str = "route"          # route | all  (see SS2Simulator)


@dataclass
class RunResult:
    case: dict
    status: str                         # ok | rejected | error
    verdict: Optional[Verdict] = None
    error: Optional[str] = None
    wall_s: float = 0.0
    trace: Optional[dict] = None
    scenic_iterations: int = 0
    notes: list = field(default_factory=list)   # what the fuzz targets changed / skipped
    changes: list = field(default_factory=list)  # scenario params: "name: default -> value (why)"

    def summary(self) -> dict:
        d = {"id": self.case.get("id"), "status": self.status, "wall_s": round(self.wall_s, 2),
             "scenic_iterations": self.scenic_iterations}
        if self.verdict:
            d.update(self.verdict.to_dict())
        if self.error:
            d["error"] = self.error
        if self.changes:
            d["changes"] = self.changes
        if self.notes:
            d["notes"] = self.notes
        return d


_PARAM_RE = re.compile(r"^param\s+(\w+)\s*=\s*(.+?)\s*(?:#.*)?$")
_HIDDEN = {"lanelet2_map", "timestep"}


def scenario_defaults(text: str) -> Dict[str, str]:
    """Top-level `param name = expr` lines of a Scenic program -> {name: expr text}."""
    out = {}
    for line in text.splitlines():
        m = _PARAM_RE.match(line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:.3g}" if abs(v) >= 1e4 else f"{round(v, 3)}"
    if isinstance(v, str):
        return f"'{v}'"
    return str(v)


def param_changes(defaults: Dict[str, str], used: Dict[str, Any], given: Dict[str, Any],
                  by: str = "指定") -> list:
    """What this run changed against the scenario's own defaults, e.g.
    "hazard_pattern: 'vehicle' -> 'both'（指定）" / "ego_start_s: Range(5.0, 25.0) -> 12.3（乱数）".
    指定 = given with -p, Fuzzing = chosen by the fuzzer, 乱数 = sampled by Scenic from the scenario's range."""
    import ast

    out = []
    for k, v in used.items():
        if k in _HIDDEN or k not in defaults:
            continue
        d = defaults[k]
        try:
            same = ast.literal_eval(d) == v
        except (ValueError, SyntaxError):
            same = False
        if same:
            continue
        if _is_literal(d):
            d = _fmt(ast.literal_eval(d))
        why = by if k in given else ("乱数" if not _is_literal(defaults[k]) else "変更")
        out.append(f"{k}: {d} -> {_fmt(v)}（{why}）")
    return out


def summarize_x(x: dict, limit: int = 4) -> str:
    """One line for what the fuzz targets chose (the `x` of a results.jsonl line), e.g.
    "actors: Bus[set_pose→despawn], Motorcycle cut_in | ego: route 12"."""
    if not isinstance(x, dict):
        return ""
    parts = []
    for name, v in x.items():
        if name == "actors" and isinstance(v, list):
            items = []
            for a in v:
                who = "Pedestrian" if "ped" in a.get("type", "") else (a.get("vehicle") or "Car")
                if a.get("steps"):
                    items.append(f"{who}[{'→'.join(st.get('a', '?') for st in a['steps'])}]")
                else:
                    items.append(f"{who} {a.get('type', '?')}")
            parts.append("actors: " + ", ".join(items))
        elif name == "ego" and isinstance(v, dict):
            parts.append(f"ego: route {v.get('route')}, start {_fmt(float(v.get('start_s', 0)))} m")
        elif name == "signals" and isinstance(v, dict):
            seq = "→".join(c for c, _ in v.get("ego", []))
            parts.append(f"signals: ego {seq}")
        elif name in ("params", "scenario"):
            continue      # shown by `changes`
        elif name == "seed":
            parts.append(f"seed {v}")
        elif name == "map" and isinstance(v, list):
            parts.append("map: " + ", ".join(op.get("op", "?") for op in v))
        elif isinstance(v, dict):
            kv = [f"{k}={_fmt(val) if isinstance(val, float) else val}" for k, val in list(v.items())[:limit]]
            parts.append(f"{name}: " + ", ".join(kv) + (" …" if len(v) > limit else ""))
    return " | ".join(parts)


def _round_txt(t: str) -> str:
    try:
        return _fmt(float(t)) if "." in t else t
    except ValueError:
        return t


def short_changes(changes: list, limit: int = 4) -> str:
    """One line for the console: the discrete choices first (route, pattern, signal colour...),
    e.g. "ego_route 0→61, hazard_pattern 'vehicle'→'both', ... 他 7 件"."""
    items = []
    for c in changes:
        m = re.match(r"^(\w+): (.+?) -> (.+?)（.*）$", c)
        if m:
            name, d, v = m.groups()
            items.append((d.startswith("Range("), f"{name} {d}→{v}" if not d.startswith("Range(") else f"{name}={v}"))
        else:   # notes of the fuzz targets, e.g. "<file>: max_vel: 16.67 -> 2.78"
            m = re.match(r"^(?:.*: )?([\w.]+): (\S+) -> (\S+)$", c)
            if m:
                name, a, b = m.groups()
                if a == b:          # parameter picked but left at its current value
                    continue
                items.append((False, f"{name} {_round_txt(a)}→{_round_txt(b)}"))
            else:
                items.append((False, c))
    items.sort(key=lambda t: t[0])
    shown = [t[1] for t in items[:limit]]
    rest = len(items) - len(shown)
    return ", ".join(shown) + (f" ほか {rest} 件" if rest > 0 else "")


def _is_literal(expr: str) -> bool:
    import ast

    try:
        ast.literal_eval(expr)
        return True
    except (ValueError, SyntaxError):
        return False


def _resolve_map(cfg: BackendConfig) -> str:
    if cfg.lanelet2_map:
        return cfg.lanelet2_map
    from .scenic_ss2.mapapi import default_map_path

    return default_map_path()


def _route_info(plan, map_path: str, ego_xy=None):
    """(lanelet ids, polyline, traffic-light ids) of the ego route, on the original map.

    Generated scenarios name the route in the genome.  For a hand-written .scenic
    the route is the one whose first 60 m pass closest to the ego's start."""
    import math

    from .scenic_ss2 import mapapi

    mapapi.set_map(map_path)
    routes = mapapi.ego_routes()
    idx = None
    if plan.genome:
        idx = int(plan.genome.get("ego", {}).get("route", 0))
    elif ego_xy is not None:
        def d(R):
            best, acc = float("inf"), 0.0
            for a, b in zip(R.poly, R.poly[1:]):
                L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1e-9
                t = max(0.0, min(1.0, ((ego_xy[0] - a[0]) * (b[0] - a[0]) + (ego_xy[1] - a[1]) * (b[1] - a[1])) / L ** 2))
                best = min(best, math.hypot(a[0] + t * (b[0] - a[0]) - ego_xy[0], a[1] + t * (b[1] - a[1]) - ego_xy[1]))
                acc += L
                if acc > 60.0:
                    break
            return best
        idx = min(range(len(routes)), key=lambda i: d(routes[i]))
    if idx is None:
        idx = 0
    R = routes[idx % len(routes)]
    return list(R.lanelets), list(R.poly), [sid for _, sid in R.signals]


def _prepare_stack(plan, cfg: BackendConfig, map_path: str, work: Path, ego_xy=None) -> dict:
    """StackConfig overrides from the fuzz targets (overlays, ADS map, AWSIM env)."""
    from .overlay import build_overlay

    stack = dict(cfg.stack)
    aw = dict(stack.get("autoware_params") or {})
    if plan.overlay:
        prefixes, log = build_overlay(work, plan.overlay)
        plan.notes += log
        stack["overlay_prefixes"] = list(stack.get("overlay_prefixes") or []) + prefixes
    ops = plan.stack.get("map_ops")
    if ops:
        from .map.mutate import build_ads_map

        lanelets, poly, sigs = _route_info(plan, map_path, ego_xy)
        ads_map = work / "ads_map"
        plan.notes += build_ads_map(os.path.dirname(map_path), str(ads_map), ops, lanelets, poly,
                                    sigs, os.path.basename(map_path))
        stack["ads_map_path"] = str(ads_map)
        plan.ads_map_dir = str(ads_map)
    if plan.stack.get("awsim_env"):
        stack["awsim_env"] = {**(stack.get("awsim_env") or {}), **plan.stack["awsim_env"]}
    if aw:
        stack["autoware_params"] = aw
    return stack


def run_case(case: dict, cfg: BackendConfig, worker_id: int = 0, out_dir: Optional[Path] = None,
             oracle_cfg: Optional[dict] = None, keep_trace: bool = True) -> RunResult:
    import numpy
    import scenic

    from .scenic_ss2.simulator import EngageError, SS2Simulator, install_runtime

    t0 = time.time()
    map_path = _resolve_map(cfg)
    plan = None
    if case.get("targets"):
        from .fuzz.targets import build_plan

        plan = build_plan(case, cfg.kind, sensor_sim=str(cfg.stack.get("sensor_sim", "simple")))
        seed = plan.seed
        params = dict(plan.scenic_params)
        source = plan.source
        scenario_path = plan.scenario or case.get("scenario")
    else:
        seed = int(case.get("seed", 0))
        params = dict(case.get("params", {}))
        source = case.get("source")
        scenario_path = case.get("scenario")
    random.seed(seed)
    numpy.random.seed(seed % (2**32))
    params.setdefault("lanelet2_map", map_path)
    params.setdefault("timestep", cfg.timestep)

    tmp = None
    if source:
        d = os.path.dirname(os.path.abspath(scenario_path)) if scenario_path else None
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile("w", suffix=".scenic", delete=False, dir=d)
        tmp.write(source)
        tmp.close()
        scenario_path = tmp.name

    stack = None
    bridge = None
    work_tmp = None
    try:
        try:
            scenario = scenic.scenarioFromFile(scenario_path, params=params, mode2D=True)
            scene, iters = scenario.generate(maxIterations=2000, verbosity=0)
        except Exception as e:  # noqa: BLE001
            return RunResult(case, "rejected", error=f"{type(e).__name__}: {e}",
                             wall_s=time.time() - t0, notes=list(plan.notes) if plan else [])

        if cfg.kind == "lite":
            from .bridge.lite import LiteBridge

            ads = {**cfg.ads, **(plan.lite_ads if plan else {})}
            bridge = LiteBridge(map_path, dt=cfg.timestep, ads=ads, seed=seed)
        elif cfg.kind == "ss2":
            from .bridge.stack import Stack, StackConfig

            stack_over = dict(cfg.stack)
            if plan is not None:
                if out_dir is not None:
                    work = Path(out_dir) / "work"
                else:
                    work_tmp = tempfile.mkdtemp(prefix=f"adsfuzz_w{worker_id}_")
                    work = Path(work_tmp)
                work.mkdir(parents=True, exist_ok=True)
                ego = getattr(scene, "egoObject", None)
                ego_xy = (float(ego.position[0]), float(ego.position[1])) if ego is not None else None
                stack_over = _prepare_stack(plan, cfg, map_path, work, ego_xy)
            sc = StackConfig(map_path=os.path.dirname(map_path),
                             lanelet2_map_file=os.path.basename(map_path), **stack_over)
            stack = Stack(sc, worker_id=worker_id,
                          log_dir=(out_dir / "stack_logs") if out_dir else None)
            bridge = stack.start()
        else:
            raise ValueError(f"unknown backend {cfg.kind}")

        install_runtime(bridge, engage_timeout=cfg.engage_timeout, ego_max_speed=cfg.ego_max_speed,
                        stop_on_collision=cfg.stop_on_collision, stop_on_goal=cfg.stop_on_goal,
                        default_signal_state=cfg.default_signal_state,
                        default_signal_scope=cfg.default_signal_scope,
                        ego_sensor=(plan.runtime.get("ego_sensor") if plan else None))
        simulator = scenario.getSimulator()
        timeout_s = float(scene.params.get("domain_timeout_s", 60.0))
        SS2Simulator.last_trace = None
        simulator.simulate(scene, maxSteps=int(timeout_s / cfg.timestep) + 1, maxIterations=1)
        trace = SS2Simulator.last_trace or {"frames": []}
        trace["params"] = {k: (v if isinstance(v, (int, float, str, bool, type(None))) else str(v))
                           for k, v in scene.params.items()}
        verdict = evaluate(trace, load_map(map_path), oracle_cfg)
        try:
            changes = param_changes(scenario_defaults(Path(scenario_path).read_text()),
                                    trace["params"], params,
                                    by="指定" if case.get("id") == "manual" else "Fuzzing")
        except Exception:  # noqa: BLE001
            changes = []
        res = RunResult(case, "ok", verdict=verdict, wall_s=time.time() - t0,
                        trace=trace if keep_trace else None, scenic_iterations=iters,
                        notes=list(plan.notes) if plan else [], changes=changes)
    except EngageError as e:
        # Autoware could not start from this ego pose: an invalid input (like a Scenic
        # rejection), so the fuzzer steers away from it instead of reporting a tool error
        res = RunResult(case, "rejected", error=f"engage_failed: {e}", wall_s=time.time() - t0,
                        trace=SS2Simulator.last_trace, notes=list(plan.notes) if plan else [])
    except Exception as e:  # noqa: BLE001
        res = RunResult(case, "error", error=f"{type(e).__name__}: {e}\n{traceback.format_exc()}",
                        wall_s=time.time() - t0, trace=SS2Simulator.last_trace,
                        notes=list(plan.notes) if plan else [])
    finally:
        if bridge is not None:
            bridge.close()
        if stack is not None:
            stack.stop()
        if tmp is not None:
            os.unlink(tmp.name)
        if work_tmp is not None:
            import shutil

            shutil.rmtree(work_tmp, ignore_errors=True)
    if out_dir is not None:
        save_result(res, out_dir)
    return res


def save_result(res: RunResult, out_dir: Path) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "case.json").write_text(json.dumps(res.case, indent=2, default=str))
    (out_dir / "result.json").write_text(json.dumps(res.summary(), indent=2, default=str, ensure_ascii=False))
    if res.trace is not None:
        with gzip.open(out_dir / "trace.json.gz", "wt") as f:
            json.dump(res.trace, f, default=str)
    if res.case.get("source"):
        (out_dir / "scenario.scenic").write_text(res.case["source"])
    elif res.case.get("targets") and any(k in res.case["targets"] for k in ("actors", "ego", "signals")):
        try:
            from .fuzz.targets import build_plan

            src = build_plan(res.case, "lite").source
            if src:
                (out_dir / "scenario.scenic").write_text(src)
        except Exception:  # noqa: BLE001 - best effort
            pass
