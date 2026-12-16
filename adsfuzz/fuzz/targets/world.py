"""World-side targets: ``map`` (HD map handed to the ADS) and ``environment`` (weather / time of day)."""
from __future__ import annotations

import copy
import random
from typing import Any, Dict, List

from ..space import ParamSpec
from .base import FuzzTarget, RunPlan

MAP_OPS = ["speed_limit", "drop_signal", "move_stop_line", "warp", "pcd_shift", "pcd_drop"]


class MapTarget(FuzzTarget):
    """Differences between the HD map Autoware uses and the real world (slide 12
    "3D 環境（建物・道路の形・信号の追加）").

    Rebuilding AWSIM's 3D scene per run is not feasible, so the target changes the
    *map given to Autoware* instead: speed limits, traffic lights (removed),
    stop-line positions, road geometry (bent), and the point-cloud map
    (offset / buildings removed).  The simulator and the oracles keep the
    original map.  A value is a list of 1-2 operations (see ``map/mutate.py``)."""

    name = "map"
    title = "地図と現実のずれ（制限速度・信号・停止線・道路の形・点群地図）"
    slides = "12"
    backends = ("ss2-simple", "ss2-awsim")

    def __init__(self, ops: List[str] = None, max_ops: int = 2, **kw):
        self.ops = list(ops or MAP_OPS)
        self.max_ops = max_ops
        super().__init__(**kw)

    def _op(self, rng: random.Random, kind: str = None) -> dict:
        kind = kind or rng.choice(self.ops)
        if kind == "speed_limit":
            return {"op": kind, "scale": round(rng.uniform(0.5, 1.5), 3),
                    "scope": rng.choice(["route", "all"])}
        if kind == "drop_signal":
            return {"op": kind, "k": rng.randrange(4)}
        if kind == "move_stop_line":
            return {"op": kind, "k": rng.randrange(4), "d": round(rng.uniform(-3.0, 3.0), 2)}
        if kind == "warp":
            return {"op": kind, "s": round(rng.uniform(10.0, 200.0), 1),
                    "amp": round(rng.uniform(0.1, 1.0), 2), "radius": round(rng.uniform(10.0, 30.0), 1),
                    "angle": round(rng.uniform(0.0, 360.0), 1)}
        if kind == "pcd_shift":
            return {"op": kind, "dx": round(rng.gauss(0, 0.2), 3), "dy": round(rng.gauss(0, 0.2), 3),
                    "dz": round(rng.gauss(0, 0.1), 3)}
        return {"op": "pcd_drop", "s": round(rng.uniform(10.0, 200.0), 1),
                "radius": round(rng.uniform(5.0, 20.0), 1)}

    def sample(self, rng):
        return [self._op(rng) for _ in range(rng.randint(1, self.max_ops))]

    def mutate(self, v, rng):
        v = copy.deepcopy(v)
        op = rng.choice(["tweak", "tweak", "replace", "add", "remove"])
        if op == "add" and len(v) < self.max_ops:
            v.append(self._op(rng))
        elif op == "remove" and len(v) > 1:
            v.pop(rng.randrange(len(v)))
        elif op == "replace" or not v:
            v = v or [None]
            v[rng.randrange(len(v))] = self._op(rng)
        else:  # tweak one numeric field of one op
            o = rng.choice(v)
            fresh = self._op(rng, o["op"])
            keys = [k for k in o if k != "op"]
            if keys:
                k = rng.choice(keys)
                o[k] = fresh[k]
        return v

    def crossover(self, a, b, rng):
        pool = copy.deepcopy(a + b)
        rng.shuffle(pool)
        return pool[: max(1, min(self.max_ops, (len(a) + len(b)) // 2))]

    def apply(self, value: List[dict], plan: RunPlan) -> None:
        plan.stack.setdefault("map_ops", []).extend(value or [])


class EnvironmentTarget(FuzzTarget):
    """Weather and time of day in AWSIM (slide 12 "天気・時間帯").

    AWSIM has no weather API, so ``scripts/build_awsim.sh`` adds a small
    component (AdsfuzzEnvironment.cs) that reads ADSFUZZ_* environment variables
    at start-up and sets the sun (elevation / azimuth / brightness) and the HDRP
    fog.  Each run starts a fresh AWSIM, so every run can have its own weather.

    Rain (``rain`` on, ``rain_mmh`` = rate in mm/h) is approximated on both sensors:
    cameras see falling streaks, wet (shiny) roads, a darker sky and shorter
    visibility; the LiDAR loses a rate-dependent share of its beams and gets more
    range noise.  (RGL's physical rain model needs a commercial RGL extension.)"""

    name = "environment"
    title = "天気・時間帯（太陽の高さ・向き・明るさ、霧、雨）"
    slides = "12"
    backends = ("ss2-awsim",)

    def make_specs(self):
        return {s.name: s for s in [
            ParamSpec("sun_elevation_deg", "float", -10.0, 85.0),
            ParamSpec("sun_azimuth_deg", "float", 0.0, 360.0),
            ParamSpec("sun_intensity_scale", "float", 0.3, 1.2),
            ParamSpec("fog_visibility_m", "float", 50.0, 3000.0),
            ParamSpec("exposure_bias", "float", -1.5, 1.5),
            ParamSpec("rain", "bool"),
            ParamSpec("rain_mmh", "float", 0.5, 50.0),   # light drizzle .. torrential
        ]}

    def apply(self, value: Dict[str, Any], plan: RunPlan) -> None:
        env = plan.stack.setdefault("awsim_env", {})
        env.update({
            "ADSFUZZ_SUN_ELEVATION": f"{float(value['sun_elevation_deg']):.3f}",
            "ADSFUZZ_SUN_AZIMUTH": f"{float(value['sun_azimuth_deg']):.3f}",
            "ADSFUZZ_SUN_INTENSITY_SCALE": f"{float(value['sun_intensity_scale']):.4f}",
            "ADSFUZZ_FOG_VISIBILITY": f"{float(value['fog_visibility_m']):.2f}",
            "ADSFUZZ_EXPOSURE_BIAS": f"{float(value['exposure_bias']):.3f}",
        })
        if value.get("rain"):
            env["ADSFUZZ_RAIN_RATE"] = f"{float(value.get('rain_mmh', 5.0)):.2f}"
        else:
            env.pop("ADSFUZZ_RAIN_RATE", None)
