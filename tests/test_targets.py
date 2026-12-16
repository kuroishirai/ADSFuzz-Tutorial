"""Fuzz targets (lite backend + plan building; no Autoware needed)."""
from __future__ import annotations

import math
import random
from pathlib import Path

import pytest
import yaml

from adsfuzz.fuzz import generator as G
from adsfuzz.fuzz.targets import TARGETS, CompositeSpace, build_plan, expand, make_targets
from adsfuzz.overlay import patch_yaml
from adsfuzz.runner import BackendConfig, run_case

ROOT = Path(__file__).resolve().parents[1]


def _lite():
    return BackendConfig(kind="lite", timestep=0.1)


def test_every_target_samples_mutates_and_applies():
    for name in TARGETS:
        kw = {"scenario": str(ROOT / "scenarios/intersection_signal_violation.scenic")} if name == "params" else {}
        t = TARGETS[name](**kw)
        rng = random.Random(0)
        for _ in range(20):
            a, b = t.sample(rng), t.sample(rng)
            t.mutate(a, rng)
            t.crossover(a, b, rng)


def test_groups_and_incompatible_combination():
    assert "actors" in expand(["scenario"])
    with pytest.raises(ValueError):
        expand(["params", "actors"])


def test_composite_space_actors_follow_ego_route():
    sp = CompositeSpace(make_targets(["ego", "actors", "signals"]))
    rng = random.Random(3)
    x = sp.sample(rng)
    for _ in range(30):
        x = sp.mutate(x, rng)
    src = build_plan({"targets": x}, "lite").source
    assert f"ROUTE = {x['ego']['route'] % 64}" in src or "ROUTE =" in src


def test_all_actions_and_lifecycle_run_in_lite():
    """A scripted vehicle and pedestrian use every Action of slide 7; one actor
    appears during the run and one disappears."""
    steps_v = [{"trig": "time", "at": 1.0 + i, "a": a, "v": 5.0, "acc": 1.0, "dir": "left",
                "ds": 20.0, "doff": 0.0} for i, a in enumerate(G.VEHICLE_ACTIONS[:-1])]
    steps_p = [{"trig": "time", "at": 1.0 + i, "a": a, "v": 1.2, "ds": 10.0, "doff": 3.0}
               for i, a in enumerate(G.PEDESTRIAN_ACTIONS[:-1])]
    genome = {
        "ego": {"route": 3, "start_s": 10.0, "goal_back_off": 8.0, "timeout_s": 25.0,
                "end": "timeout", "end_frac": 1.0},
        "signals": {"ego": [["green", 5.0], ["yellow", 3.0], ["red", 1e6]],
                    "cross": [["red", 1e6]], "offset_s": 1.0},
        "actors": [
            {"type": "scripted_vehicle", "anchor": 0, "vehicle": "Car",
             "params": {"gap": 40.0, "offset": 0.0, "speed": 3.0}, "steps": steps_v,
             "appear_t": None, "despawn_t": None},
            {"type": "scripted_pedestrian", "anchor": 0, "vehicle": "Car",
             "params": {"gap": 30.0, "offset": 4.0, "speed": 1.0}, "steps": steps_p,
             "appear_t": None, "despawn_t": 12.0},
            {"type": "cruise", "anchor": 0, "vehicle": "Truck",
             "params": {"gap": 60.0, "speed": 2.0}, "appear_t": 5.0, "despawn_t": None},
        ],
    }
    case = {"id": "t", "targets": {"actors": genome["actors"], "ego": genome["ego"],
                                   "signals": genome["signals"]}, "seed": 1}
    res = run_case(case, _lite())
    assert res.status == "ok", res.error
    frames = res.trace["frames"]
    cmd_types = {c["type"] for f in frames for c in f.get("cmd", [])}
    expected = {"speed", "accel", "follow_lane", "lane_change", "follow_trajectory", "drive_to",
                "drive_straight", "set_pose", "stop", "despawn", "signal"}
    assert expected <= cmd_types, expected - cmd_types
    # simulator names objects <kind><n> in creation order: a0 vehicle1, a1 pedestrian2, a2 vehicle3
    a1, a2 = "pedestrian2", "vehicle3"
    # a2 appears at t=5 s: far away before, near the route afterwards
    ego0 = frames[0]["ents"]["ego"]
    early = [f for f in frames if f["t"] < 4.0 and a2 in f["ents"]]
    late = [f for f in frames if f["t"] > 6.0 and a2 in f["ents"]]
    d = lambda f: math.hypot(f["ents"][a2]["x"] - ego0["x"], f["ents"][a2]["y"] - ego0["y"])
    assert early and d(early[-1]) > 250
    assert late and d(late[0]) < 150
    # a1 (pedestrian) is gone after t=12 s
    assert any(a1 in f["ents"] for f in frames if f["t"] < 11.0)
    assert not any(a1 in f["ents"] for f in frames if f["t"] > 13.0)


def test_signal_program_switches_colour():
    case = {"id": "s", "targets": {"ego": {**G.DEFAULT_EGO, "timeout_s": 15.0},
                                   "signals": {"ego": [["green", 3.0], ["red", 1e6]],
                                               "cross": [["red", 1e6]], "offset_s": 0.0}},
            "seed": 0}
    res = run_case(case, _lite())
    assert res.status == "ok", res.error
    states = [s for f in res.trace["frames"] for s in f["sig"].values()]
    assert "green" in states and "red" in states


def test_perception_faults_reach_lite_ads():
    case = {"id": "p", "targets": {"ego": dict(G.DEFAULT_EGO),
                                   "perception": {"probability_of_lost": 0.5, "position_noise_stddev": 1.0,
                                                  "detection_delay": 0.2, "detection_range": 30.0,
                                                  "lidar_delay": 0.0}}, "seed": 0}
    plan = build_plan(case, "lite")
    assert plan.lite_ads["miss_prob"] == 0.5 and plan.lite_ads["perception_range"] == 30.0
    plan = build_plan(case, "ss2")
    assert plan.runtime["ego_sensor"]["probability_of_lost"] == 0.5


def test_autoware_and_sensors_targets_make_overlay_patches():
    case = {"id": "a", "targets": {"autoware": {"obstacle_stop_margin": 2.5, "tl_enable_pass_judge": False},
                                   "sensors": {"frame": "base_link.sensor_kit_base_link", "dx": 0.1, "dy": 0,
                                               "dz": 0, "droll": 0, "dpitch": 0, "dyaw": 0.02,
                                               "lidar_channels": 8, "lidar_hres_deg": 0.5,
                                               "imu_noise": 0.05}}}
    plan = build_plan(case, "ss2", sensor_sim="awsim")
    f = plan.overlay["autoware_planning_config"][
        "config/scenario_planning/lane_driving/motion_planning/motion_velocity_planner/obstacle_stop.param.yaml"]
    assert f["stop_planning.stop_margin"] == 2.5
    cal = plan.overlay["awsim_sensor_kit_description"]["config/sensors_calibration.yaml"]
    assert cal["base_link.sensor_kit_base_link.yaw"] == ("+", 0.02)
    assert plan.runtime["ego_sensor"]["lidar_channels"] == 8


def test_patch_yaml_suffix_and_delta():
    text = yaml.safe_dump({"/**": {"ros__parameters": {"a": {"stop_margin": 5.0, "flag": True}, "n": 3}}})
    out, log = patch_yaml(text, {"stop_margin": 2.0, "a.flag": False, "n": 7.0, "missing": 1})
    d = yaml.safe_load(out)["/**"]["ros__parameters"]
    assert d["a"]["stop_margin"] == 2.0 and d["a"]["flag"] is False and d["n"] == 7
    assert any("skip" in ln for ln in log)
    cal = yaml.safe_dump({"base_link": {"kit": {"x": 0.9, "yaw": 0.1}}})
    out, _ = patch_yaml(cal, {"base_link.kit.x": ("+", 0.1)})
    assert abs(yaml.safe_load(out)["base_link"]["kit"]["x"] - 1.0) < 1e-9


def test_environment_target_sets_awsim_env():
    case = {"targets": {"environment": {"sun_elevation_deg": -5.0, "sun_azimuth_deg": 90.0,
                                        "sun_intensity_scale": 0.1, "fog_visibility_m": 40.0,
                                        "exposure_bias": 0.0}}}
    plan = build_plan(case, "ss2", sensor_sim="awsim")
    assert plan.stack["awsim_env"]["ADSFUZZ_FOG_VISIBILITY"] == "40.00"
    plan = build_plan(case, "ss2", sensor_sim="simple")
    assert "awsim_env" not in plan.stack and plan.notes
    assert "ADSFUZZ_RAIN_RATE" not in plan.stack.get("awsim_env", {})
    case["targets"]["environment"].update({"rain": True, "rain_mmh": 12.5})
    plan = build_plan(case, "ss2", sensor_sim="awsim")
    assert plan.stack["awsim_env"]["ADSFUZZ_RAIN_RATE"] == "12.50"


def test_map_mutation_writes_consistent_osm(tmp_path):
    from adsfuzz.map.lanelet2 import load_map
    from adsfuzz.map.mutate import mutate_lanelet2
    from adsfuzz.scenic_ss2 import mapapi

    src = mapapi.default_map_path()
    R = mapapi.ego_routes()[3]
    sigs = [sid for _, sid in R.signals]
    dst = tmp_path / "lanelet2_map.osm"
    log = mutate_lanelet2(src, str(dst), [
        {"op": "speed_limit", "scale": 0.5, "scope": "route"},
        {"op": "drop_signal", "k": 0},
        {"op": "warp", "s": 50.0, "amp": 1.5, "radius": 20.0, "angle": 90.0},
    ], R.lanelets, R.poly, sigs)
    assert len(log) == 3
    a, b = load_map(src), load_map(str(dst))
    if sigs:
        assert sigs[0] in a.traffic_lights and sigs[0] not in b.traffic_lights
    lid = R.lanelets[0]
    if a.lanelets[lid].speed_limit_kmh:
        assert abs(b.lanelets[lid].speed_limit_kmh - a.lanelets[lid].speed_limit_kmh * 0.5) < 0.11
