"""Targets that build the Scenic program: ``actors``, ``ego`` and ``signals``.

Each owns one section of the genome (see ``generator.py``); the runner renders
the sections into one Scenic program with ``generator.to_scenic``.  Sections of
targets that are not enabled get defaults (ego route 0, green for ego, red for
crossing traffic, no actors).
"""
from __future__ import annotations

import random
from typing import Any, List, Optional

from .. import generator as G
from .base import FuzzTarget, RunPlan


def _n_routes() -> int:
    from ...scenic_ss2 import mapapi

    return min(64, len(mapapi.ego_routes()))


class EgoTarget(FuzzTarget):
    name = "ego"
    title = "自車の出発位置・経路・ゴール・終了条件"
    slides = "5, 11"
    generates_scenario = True

    def __init__(self, timeout_s: float = 75.0, routes=None, **kw):
        """``routes``: allowed ego routes -- a list of indices, or ``"pcd"`` for the
        routes the point cloud map covers (needed with AWSIM, whose NDT localization
        fails where the point cloud has no points).  Default: every route."""
        self.timeout_s = timeout_s
        self.routes_opt = routes
        self._routes = None
        super().__init__(**kw)

    def allowed_routes(self) -> List[int]:
        if self._routes is None:
            n = _n_routes()
            if self.routes_opt in (None, "all"):
                self._routes = list(range(n))
            elif self.routes_opt == "pcd":
                from ...map.coverage import covered_routes

                self._routes = [i for i in covered_routes() if i < n] or list(range(n))
            else:
                self._routes = [int(i) for i in self.routes_opt if int(i) < n]
        return self._routes

    def _fix(self, v, rng):
        allowed = self.allowed_routes()
        if v["route"] not in allowed:
            v["route"] = rng.choice(allowed)
        return v

    def sample(self, rng):
        return self._fix(G.sample_ego(rng, _n_routes(), self.timeout_s), rng)

    def mutate(self, v, rng):
        return self._fix(G.mutate_ego(v, rng, _n_routes()), rng)

    def describe(self) -> dict:
        d = super().describe()
        if self.routes_opt not in (None, "all"):
            d["routes"] = self.allowed_routes()
        return d

    def crossover(self, a, b, rng):
        return dict(a if rng.random() < 0.5 else b)

    def apply(self, value, plan: RunPlan) -> None:
        plan.genome["ego"] = value


class SignalsTarget(FuzzTarget):
    name = "signals"
    title = "信号の色と切り替え（自車側・交差側）"
    slides = "5, 11"
    generates_scenario = True

    def sample(self, rng):
        return G.sample_signals(rng)

    def mutate(self, v, rng):
        return G.mutate_signals(v, rng)

    def apply(self, value, plan: RunPlan) -> None:
        plan.genome["signals"] = value


class ActorsTarget(FuzzTarget):
    """Objects around ego: kind / number / placement / speed / Actions / lifecycle.

    The value is the actor list.  Anchors refer to the hazard catalogue of the
    route chosen by the ``ego`` target (indices are taken modulo, so the list
    stays valid when the route changes)."""

    name = "actors"
    title = "周りの車・歩行者・障害物（種類・数・位置・速さ・Action・出現と消滅）"
    slides = "5, 7, 11, 13"
    generates_scenario = True

    def __init__(self, max_actors: int = 5, types: Optional[List[str]] = None,
                 route: int = 0, **kw):
        self.gen = G.ActorGen(max_actors, types)
        self.route = route          # used to pick valid anchors when sampling
        super().__init__(**kw)

    def sample(self, rng):
        return self.gen.sample(self.route, rng)

    def mutate(self, v, rng):
        return self.gen.mutate(v, self.route, rng)

    def crossover(self, a, b, rng):
        return self.gen.crossover(a, b, rng)

    def apply(self, value, plan: RunPlan) -> None:
        plan.genome["actors"] = value

    def describe(self) -> dict:
        d = super().describe()
        d["actor_types"] = {t: [vars(p) for p in s["params"]] for t, s in G.ACTOR_SPECS.items()}
        d["vehicle_actions"] = G.VEHICLE_ACTIONS
        d["pedestrian_actions"] = G.PEDESTRIAN_ACTIONS
        return d
