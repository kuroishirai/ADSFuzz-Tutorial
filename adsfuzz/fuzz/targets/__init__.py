"""Fuzz targets (see ``base.py`` for the slide mapping) and their combination.

    adsfuzz targets                                    # list them
    adsfuzz fuzz --targets actors,ego,signals,perception --config configs/ss2.yaml
    adsfuzz fuzz --scenario S --targets params,seed,autoware --config configs/ss2.yaml

A test case of a target campaign stores ``{"targets": {name: value}}``; the
runner turns it into a ``RunPlan`` with ``build_plan``.
"""
from __future__ import annotations

import copy
import random
from typing import Any, Dict, List, Optional

from .autoware import AutowareTarget
from .base import FuzzTarget, RunPlan
from .generated import ActorsTarget, EgoTarget, SignalsTarget
from .scenario import ParamsTarget, SeedTarget
from .sensing import PerceptionTarget, SensorsTarget
from .world import EnvironmentTarget, MapTarget

TARGETS = {t.name: t for t in (ParamsTarget, SeedTarget, ActorsTarget, EgoTarget, SignalsTarget,
                               PerceptionTarget, SensorsTarget, AutowareTarget, MapTarget,
                               EnvironmentTarget)}

# convenient groups
GROUPS = {
    "scenario": ["actors", "ego", "signals", "seed"],          # == --structural
    "slides-5-11": ["actors", "ego", "signals", "seed"],
    "slide-12": ["perception", "sensors", "autoware", "map", "environment"],
    "all-ss2": ["actors", "ego", "signals", "seed", "perception", "sensors", "autoware", "map"],
    "all-awsim": ["actors", "ego", "signals", "seed", "sensors", "autoware", "map", "environment"],
}


def expand(names: List[str]) -> List[str]:
    out: List[str] = []
    for n in names:
        for m in GROUPS.get(n, [n]):
            if m not in TARGETS:
                raise ValueError(f"unknown fuzz target {m!r}; choose from {sorted(TARGETS)} "
                                 f"or groups {sorted(GROUPS)}")
            if m not in out:
                out.append(m)
    if "params" in out and any(TARGETS[m].generates_scenario for m in out):
        raise ValueError("`params` (fixed .scenic) cannot be combined with actors/ego/signals "
                         "(generated scenario)")
    return out


def make_targets(names: List[str], options: Optional[Dict[str, dict]] = None,
                 scenario: Optional[str] = None, space_file: Optional[str] = None
                 ) -> Dict[str, FuzzTarget]:
    options = options or {}
    out = {}
    for n in expand(names):
        kw = dict(options.get(n, {}))
        if n == "params":
            kw.setdefault("scenario", scenario)
            kw.setdefault("space_file", space_file)
        out[n] = TARGETS[n](**kw)
    return out


class CompositeSpace:
    """Search space over several targets.  ``x = {target name: value}``.

    Mutation changes one target (sometimes two); crossover mixes per target.
    When both ``ego`` and ``actors`` are fuzzed, actors are sampled for the
    route that ``ego`` chose."""

    def __init__(self, targets: Dict[str, FuzzTarget], fixed: Optional[Dict[str, Any]] = None):
        self.targets = targets
        self.fixed = dict(fixed or {})          # target values that are not fuzzed

    def _sync(self, x: Dict[str, Any]) -> None:
        if "actors" in self.targets and isinstance(x.get("ego"), dict):
            self.targets["actors"].route = int(x["ego"]["route"])

    def sample(self, rng: random.Random) -> Dict[str, Any]:
        x: Dict[str, Any] = {}
        for n in sorted(self.targets, key=lambda n: n != "ego"):   # ego first
            self._sync(x)
            x[n] = self.targets[n].sample(rng)
        return x

    def mutate(self, x: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
        x = copy.deepcopy(x)
        names = list(self.targets)
        for n in rng.sample(names, 2 if (len(names) > 1 and rng.random() < 0.2) else 1):
            self._sync(x)
            if n not in x:
                x[n] = self.targets[n].sample(rng)
                continue
            old_route = x.get("ego", {}).get("route") if n == "ego" else None
            x[n] = self.targets[n].mutate(x[n], rng)
            if n == "ego" and "actors" in self.targets and x["ego"]["route"] != old_route:
                self._sync(x)
                x["actors"] = self.targets["actors"].sample(rng)
        return x

    def crossover(self, a: Dict[str, Any], b: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
        out = {}
        for n, t in self.targets.items():
            if n in a and n in b:
                out[n] = t.crossover(a[n], b[n], rng)
            else:
                out[n] = copy.deepcopy(a.get(n, b.get(n)))
        # actors only make sense with the ego route they were made for
        if "ego" in out and "actors" in out and a.get("ego", {}).get("route") != b.get("ego", {}).get("route"):
            src = a if out["ego"] == a.get("ego") else b
            out["actors"] = copy.deepcopy(src.get("actors", out["actors"]))
        return out

    def describe(self) -> List[dict]:
        return [t.describe() for t in self.targets.values()]


def build_plan(case: dict, backend_kind: str, sensor_sim: str = "simple",
               options: Optional[Dict[str, dict]] = None) -> RunPlan:
    """Apply every target value of ``case['targets']`` to a fresh RunPlan."""
    from .. import generator as G

    plan = RunPlan(scenario=case.get("scenario"), scenic_params=dict(case.get("params", {})),
                   seed=int(case.get("seed", 0)), backend_kind=backend_kind, sensor_sim=sensor_sim)
    values = case.get("targets") or {}
    opts = options or case.get("target_options") or {}
    # seed / ego first (others may depend on them)
    for n in sorted(values, key=lambda n: (n not in ("seed", "ego", "params"), n)):
        kw = dict(opts.get(n, {}))
        if n == "params":
            kw.setdefault("scenario", case.get("scenario"))
            kw.setdefault("space_file", case.get("space_file"))
        t = TARGETS[n](**kw)
        if not t.supports(plan):
            plan.notes.append(f"{n}: no effect with backend "
                              f"{'lite' if backend_kind == 'lite' else 'ss2-' + sensor_sim} (skipped)")
            continue
        t.apply(values[n], plan)
    if plan.genome:
        plan.source = G.to_scenic(plan.genome)
    return plan
