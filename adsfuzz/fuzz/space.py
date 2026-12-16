"""Search spaces over Scenic ``param`` s.

The space of a scenario is assembled from
  1. the scenario itself: every ``param x = Range(a, b)`` / ``DiscreteRange`` /
     ``Options([...])`` / ``Uniform(...)`` becomes a fuzzable dimension, and
  2. an optional ``<scenario>.space.yaml`` that adds/overrides dimensions
     (typically the *structural* params that must be concrete in Scenic, e.g.
     route index or hazard pattern), or freezes some (``fixed``).

YAML format::

    params:
      ego_route:      {type: int, low: 0, high: 40}
      hazard_pattern: {type: choice, values: [vehicle, pedestrian, both]}
      violator_speed_mps: {type: float, low: 4, high: 16}
    fixed:
      domain_timeout_s: 60
"""
from __future__ import annotations

import ast
import math
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml


@dataclass
class ParamSpec:
    name: str
    type: str                      # float | int | choice | bool
    low: float = 0.0
    high: float = 1.0
    values: List[Any] = field(default_factory=list)
    sigma: Optional[float] = None  # relative mutation step for float/int (fraction of range)

    def sample(self, rng: random.Random):
        if self.type == "float":
            return rng.uniform(self.low, self.high)
        if self.type == "int":
            return rng.randint(int(self.low), int(self.high))
        if self.type == "bool":
            return rng.random() < 0.5
        return rng.choice(self.values)

    def mutate(self, v, rng: random.Random, strength: float = 1.0):
        if self.type == "float":
            sig = (self.sigma or 0.15) * (self.high - self.low) * strength
            if rng.random() < 0.1:
                return self.sample(rng)
            return min(self.high, max(self.low, float(v) + rng.gauss(0, sig)))
        if self.type == "int":
            if rng.random() < 0.3:
                return self.sample(rng)
            step = max(1, int(round((self.sigma or 0.1) * (self.high - self.low) * strength)))
            return int(min(self.high, max(self.low, int(v) + rng.randint(-step, step))))
        if self.type == "bool":
            return not v
        others = [x for x in self.values if x != v] or self.values
        return rng.choice(others)

    def normalize(self, v) -> float:
        """Map to [0,1] (for diversity/distance computations)."""
        if self.type in ("float", "int"):
            return (float(v) - self.low) / ((self.high - self.low) or 1.0)
        if self.type == "bool":
            return float(bool(v))
        return self.values.index(v) / max(1, len(self.values) - 1) if v in self.values else 0.0


_PARAM_RE = re.compile(r"^\s*param\s+([A-Za-z_]\w*)\s*=\s*(.+?)\s*(#.*)?$")


def _literal_args(s: str):
    try:
        node = ast.parse(s, mode="eval").body
    except SyntaxError:
        return None
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
        return None
    try:
        args = [ast.literal_eval(a) for a in node.args]
    except ValueError:
        return None
    return node.func.id, args


def extract_from_scenic(path: str) -> Dict[str, ParamSpec]:
    """Find ``param name = Range/DiscreteRange/Options/Uniform(...)`` declarations."""
    specs: Dict[str, ParamSpec] = {}
    for line in Path(path).read_text().splitlines():
        m = _PARAM_RE.match(line)
        if not m:
            continue
        name, expr = m.group(1), m.group(2)
        parsed = _literal_args(expr)
        if parsed is None:
            continue
        fn, args = parsed
        if fn == "Range" and len(args) == 2:
            specs[name] = ParamSpec(name, "float", float(args[0]), float(args[1]))
        elif fn == "DiscreteRange" and len(args) == 2:
            specs[name] = ParamSpec(name, "int", int(args[0]), int(args[1]))
        elif fn == "Options" and len(args) == 1:
            vals = list(args[0].keys()) if isinstance(args[0], dict) else list(args[0])
            specs[name] = ParamSpec(name, "choice", values=vals)
        elif fn == "Uniform" and args:
            specs[name] = ParamSpec(name, "choice", values=list(args))
    return specs


@dataclass
class SearchSpace:
    params: Dict[str, ParamSpec]
    fixed: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def for_scenario(cls, scenario: str, space_file: Optional[str] = None) -> "SearchSpace":
        specs = extract_from_scenic(scenario)
        fixed: Dict[str, Any] = {}
        sf = Path(space_file) if space_file else Path(scenario).with_suffix(".space.yaml")
        if sf.exists():
            y = yaml.safe_load(sf.read_text()) or {}
            for name, d in (y.get("params") or {}).items():
                d = dict(d)
                typ = d.pop("type")
                specs[name] = ParamSpec(name, typ, **d)
            fixed = dict(y.get("fixed") or {})
            for name in fixed:
                specs.pop(name, None)
        return cls(specs, fixed)

    def sample(self, rng: random.Random) -> Dict[str, Any]:
        return {**self.fixed, **{n: s.sample(rng) for n, s in self.params.items()}}

    def mutate(self, p: Dict[str, Any], rng: random.Random, rate: Optional[float] = None,
               strength: float = 1.0) -> Dict[str, Any]:
        out = dict(p)
        names = list(self.params)
        rate = rate if rate is not None else max(1.0 / max(len(names), 1), 0.2)
        changed = False
        for n in names:
            if rng.random() < rate:
                out[n] = self.params[n].mutate(out.get(n, self.params[n].sample(rng)), rng, strength)
                changed = True
        if not changed and names:
            n = rng.choice(names)
            out[n] = self.params[n].mutate(out.get(n, self.params[n].sample(rng)), rng, strength)
        return out

    def crossover(self, a: Dict[str, Any], b: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
        return {k: (a if rng.random() < 0.5 else b).get(k, a.get(k)) for k in set(a) | set(b)}

    def distance(self, a: Dict[str, Any], b: Dict[str, Any]) -> float:
        if not self.params:
            return 0.0
        s = 0.0
        for n, spec in self.params.items():
            if n in a and n in b:
                s += (spec.normalize(a[n]) - spec.normalize(b[n])) ** 2
        return math.sqrt(s / len(self.params))

    def describe(self) -> List[dict]:
        return [vars(s) for s in self.params.values()]
