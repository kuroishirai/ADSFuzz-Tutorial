"""Fuzz targets: one fuzzable aspect of a run each.

A *fuzz target* owns one part of the test input (its *value*), knows how to
sample / mutate / cross it over, and how to *apply* it to a run.  Several
targets are combined by ``CompositeSpace`` into one search space, so a fuzzing
campaign can vary e.g. the actors, the traffic lights and Autoware's
parameters at the same time, or just one of them.

The mapping to the "Scenic-AWSIM 連携" slides (2026/12/04):

=============  ==========================================================
target         slide items
=============  ==========================================================
params         p.4/6/11  ``param`` values of a fixed .scenic (Range/Options)
seed           p.4/10    seed of Scenic's random sampling
actors         p.5/7/11/13 objects: kind, number, position, heading, speed,
               every Action of p.7, appearing / disappearing during the run
ego            p.5/11    ego start position, goal, end condition (timeout)
signals        p.5/11    colour of any traffic light and its switching
perception     p.12      (sensor model) detection faults of the simulated sensor
sensors        p.12      ego sensor configuration (mounting / calibration, LiDAR)
autoware       p.12      Autoware's internal parameters (perception, planning ...)
map            p.12      road shape / traffic lights / speed limits in the HD map
environment    p.12      weather (fog) and time of day (AWSIM)
=============  ==========================================================

Values are plain JSON so test cases stay replayable (``case.json``).
"""
from __future__ import annotations

import copy
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..space import ParamSpec


@dataclass
class RunPlan:
    """Everything a run needs, after all targets were applied.

    ``runner.run_case`` builds one from the test case and hands it to each
    target's ``apply``; targets only *add* to it.
    """

    scenario: Optional[str] = None            # .scenic path (params target)
    source: Optional[str] = None              # generated Scenic program (actors/ego/signals)
    scenic_params: Dict[str, Any] = field(default_factory=dict)
    seed: int = 0
    # sections of a generated scenario (actors / ego / signals targets) -> generator.to_scenic
    genome: Dict[str, Any] = field(default_factory=dict)
    # options of the Scenic runtime (install_runtime), e.g. ego sensor configuration
    runtime: Dict[str, Any] = field(default_factory=dict)
    # StackConfig overrides (ss2 backend): autoware_params, awsim_env, ...
    stack: Dict[str, Any] = field(default_factory=dict)
    # lite ADS knobs (lite backend)
    lite_ads: Dict[str, Any] = field(default_factory=dict)
    # Autoware parameter files to patch: {package: {relative file: {key: value}}}
    overlay: Dict[str, Dict[str, Dict[str, Any]]] = field(default_factory=dict)
    # map handed to the ADS (SS2/AWSIM/oracles keep the original = ground truth)
    ads_map_dir: Optional[str] = None
    work_dir: Optional[Path] = None           # per-run scratch dir (overlays, maps)
    backend_kind: str = "lite"
    sensor_sim: str = "simple"
    notes: List[str] = field(default_factory=list)


class FuzzTarget:
    """Base class.  Subclasses define ``specs`` (flat targets) or override the
    sample / mutate / crossover methods (structured targets)."""

    name = "base"
    title = ""                 # short Japanese description (CLI listing / README)
    slides = ""                # slide pages of "Scenic-AWSIM 連携"
    backends = ("lite", "ss2-simple", "ss2-awsim")   # where it has an effect
    generates_scenario = False # True: contributes to the generated Scenic program

    def __init__(self, **options):
        self.options = options
        self.specs: Dict[str, ParamSpec] = self.make_specs()

    # ------------------------------------------------------------ flat helpers
    def make_specs(self) -> Dict[str, ParamSpec]:
        return {}

    def sample(self, rng: random.Random) -> Any:
        return {n: s.sample(rng) for n, s in self.specs.items()}

    def mutate(self, v: Any, rng: random.Random) -> Any:
        v = dict(v)
        names = list(self.specs)
        if not names:
            return v
        k = max(1, int(round(len(names) * 0.2)))
        for n in rng.sample(names, min(k, len(names))):
            v[n] = self.specs[n].mutate(v.get(n, self.specs[n].sample(rng)), rng)
        return v

    def crossover(self, a: Any, b: Any, rng: random.Random) -> Any:
        if isinstance(a, dict) and isinstance(b, dict) and self.specs:
            return {k: copy.deepcopy((a if rng.random() < 0.5 else b).get(k, a.get(k)))
                    for k in set(a) | set(b)}
        return copy.deepcopy(a if rng.random() < 0.5 else b)

    def describe(self) -> dict:
        return {"name": self.name, "title": self.title, "slides": self.slides,
                "backends": list(self.backends),
                "dims": [vars(s) for s in self.specs.values()]}

    # ------------------------------------------------------------ application
    def apply(self, value: Any, plan: RunPlan) -> None:
        raise NotImplementedError

    def supports(self, plan: RunPlan) -> bool:
        key = "lite" if plan.backend_kind == "lite" else f"ss2-{plan.sensor_sim}"
        return key in self.backends
