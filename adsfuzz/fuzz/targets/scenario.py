"""Targets that work on a fixed, hand-written .scenic file: ``params`` and ``seed``."""
from __future__ import annotations

import random
from typing import Any, Optional

from ..space import SearchSpace
from .base import FuzzTarget, RunPlan


class ParamsTarget(FuzzTarget):
    """``param`` values of a .scenic file (Range / DiscreteRange / Options / Uniform,
    plus ``<scenario>.space.yaml``).  Same as the original parameter fuzzing."""

    name = "params"
    title = "シナリオの param の値（Range・Options）"
    slides = "4, 6, 11"

    def __init__(self, scenario: Optional[str] = None, space_file: Optional[str] = None, **kw):
        if not scenario:
            raise ValueError("the params target needs --scenario")
        self.scenario = scenario
        self.space = SearchSpace.for_scenario(scenario, space_file)
        super().__init__(**kw)
        self.specs = dict(self.space.params)

    def sample(self, rng):
        return self.space.sample(rng)

    def mutate(self, v, rng):
        return self.space.mutate(v, rng)

    def crossover(self, a, b, rng):
        return self.space.crossover(a, b, rng)

    def apply(self, value: Any, plan: RunPlan) -> None:
        plan.scenario = self.scenario
        plan.scenic_params.update(value or {})


class SeedTarget(FuzzTarget):
    """Seed of Scenic's sampling (slide 10: same seed -> same values)."""

    name = "seed"
    title = "Scenic の乱数の初期値（seed）"
    slides = "4, 10"

    def sample(self, rng: random.Random):
        return rng.randrange(2 ** 31)

    def mutate(self, v, rng):
        return rng.randrange(2 ** 31)

    def crossover(self, a, b, rng):
        return a if rng.random() < 0.5 else b

    def apply(self, value: Any, plan: RunPlan) -> None:
        plan.seed = int(value)
