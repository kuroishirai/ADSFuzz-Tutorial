"""End-to-end tests on the lite backend (no Autoware needed).

    ADSFUZZ_LANELET2_MAP=/path/to/lanelet2_map.osm pytest -q tests
"""
import random
from pathlib import Path

import pytest

from adsfuzz.fuzz.generator import GenomeSpace, to_scenic
from adsfuzz.fuzz.space import SearchSpace
from adsfuzz.runner import BackendConfig, run_case
from adsfuzz.scenic_ss2 import mapapi

ROOT = Path(__file__).resolve().parents[1]
SCN = str(ROOT / "scenarios" / "intersection_signal_violation.scenic")

try:
    mapapi.default_map_path()
    HAVE_MAP = True
except FileNotFoundError:
    HAVE_MAP = False
pytestmark = pytest.mark.skipif(not HAVE_MAP, reason="needs ADSFUZZ_LANELET2_MAP")


def test_map_catalogues():
    m = mapapi.get_map()
    assert len(m.road_lanelets()) > 100
    assert len(mapapi.ego_routes()) > 10
    assert mapapi.routes_with("crossing")


def test_space_extraction():
    sp = SearchSpace.for_scenario(SCN)
    assert sp.params["violator_speed_mps"].type == "float"
    assert sp.params["hazard_pattern"].type == "choice"
    rng = random.Random(0)
    x = sp.sample(rng)
    y = sp.mutate(x, rng)
    assert x != y


@pytest.mark.parametrize("pattern", ["vehicle", "pedestrian", "both"])
def test_lite_run(pattern):
    res = run_case({"id": "t", "scenario": SCN, "params": {"hazard_pattern": pattern}, "seed": 3},
                   BackendConfig(kind="lite"))
    assert res.status == "ok", res.error
    assert res.trace["frames"], "no frames recorded"
    assert "min_dist" in res.verdict.metrics


def test_reproducible():
    case = {"id": "t", "scenario": SCN, "params": {"ego_route": 3}, "seed": 11}
    a = run_case(case, BackendConfig(kind="lite"))
    b = run_case(case, BackendConfig(kind="lite"))
    assert a.verdict.metrics["min_dist"] == pytest.approx(b.verdict.metrics["min_dist"])


def test_structural_generation_runs():
    gs = GenomeSpace()
    rng = random.Random(1)
    g = gs.sample(rng)
    for _ in range(5):
        g = gs.mutate(g, rng)
    src = to_scenic(g)
    res = run_case({"id": "g", "scenario": SCN, "source": src, "params": {}, "seed": 0},
                   BackendConfig(kind="lite"))
    assert res.status == "ok", res.error
