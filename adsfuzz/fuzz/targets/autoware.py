"""``autoware`` target: Autoware's internal parameters (slide 12).

The catalogue (``configs/autoware_params.yaml``) lists parameters with their
file and range.  A value is a *sparse* dict ``{name: value}``: each run changes
only a few parameters (default 1-3) and leaves the rest at Autoware's defaults,
so that a failure can be attributed to a setting.  The parameter files are
patched in a per-run package overlay (see ``adsfuzz/overlay.py``); the installed
Autoware is never modified, so parallel workers do not interfere.
"""
from __future__ import annotations

import copy
import random
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from ..space import ParamSpec
from .base import FuzzTarget, RunPlan

DEFAULT_CATALOG = Path(__file__).resolve().parents[3] / "configs" / "autoware_params.yaml"


class AutowareTarget(FuzzTarget):
    name = "autoware"
    title = "Autoware の中の設定（計画・制御・認識・自己位置推定のパラメータ）"
    slides = "12"
    backends = ("ss2-simple", "ss2-awsim")

    def __init__(self, catalog: Optional[str] = None, max_changed: int = 3, **kw):
        path = Path(catalog) if catalog else DEFAULT_CATALOG
        doc = yaml.safe_load(path.read_text()) or {}
        self.catalog: Dict[str, dict] = doc.get("params", {})
        self.max_changed = max_changed
        super().__init__(**kw)

    def make_specs(self):
        out = {}
        for name, d in self.catalog.items():
            t = d.get("type", "float")
            if t == "bool":
                out[name] = ParamSpec(name, "bool")
            elif t == "choice":
                out[name] = ParamSpec(name, "choice", values=list(d["values"]))
            else:
                out[name] = ParamSpec(name, t, float(d["low"]), float(d["high"]))
        return out

    def sample(self, rng: random.Random):
        k = rng.randint(1, max(1, self.max_changed))
        return {n: self.specs[n].sample(rng) for n in rng.sample(list(self.specs), k)}

    def mutate(self, v, rng):
        v = dict(v)
        op = rng.choice(["value", "value", "add", "remove", "swap"])
        if op == "add" and len(v) < self.max_changed:
            n = rng.choice([n for n in self.specs if n not in v] or list(self.specs))
            v[n] = self.specs[n].sample(rng)
        elif op == "remove" and len(v) > 1:
            v.pop(rng.choice(list(v)))
        elif op == "swap" and v:
            v.pop(rng.choice(list(v)))
            n = rng.choice([n for n in self.specs if n not in v] or list(self.specs))
            v[n] = self.specs[n].sample(rng)
        elif v:
            n = rng.choice(list(v))
            v[n] = self.specs[n].mutate(v[n], rng)
        else:
            return self.sample(rng)
        return v

    def crossover(self, a, b, rng):
        pool = {**a, **b}
        keys = list(pool)
        rng.shuffle(keys)
        return {k: copy.deepcopy(pool[k]) for k in keys[: max(1, min(self.max_changed, len(keys)))]}

    def apply(self, value: Dict[str, Any], plan: RunPlan) -> None:
        for name, v in (value or {}).items():
            d = self.catalog.get(name)
            if d is None:
                plan.notes.append(f"autoware: unknown parameter {name!r} (not in catalogue)")
                continue
            if d.get("type") == "int":
                v = int(v)
            plan.overlay.setdefault(d["package"], {}).setdefault(d["file"], {})[d["key"]] = v
