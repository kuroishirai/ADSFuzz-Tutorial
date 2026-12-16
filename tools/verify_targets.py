#!/usr/bin/env python3
"""Check that every fuzz target really works, end to end (run inside the container).

    scripts/run.sh python tools/verify_targets.py static          # no Autoware (~1 min)
    scripts/run.sh python tools/verify_targets.py ss2             # SS2 + Autoware (~40 min)
    AWSIM_DIR=$ADSFUZZ_DATA/awsim_build/out \\
      scripts/run.sh python tools/verify_targets.py awsim         # AWSIM + Autoware (~25 min)
    ... verify_targets.py each-lite | each-ss2 | each-awsim       # fuzz each target on its own

Each check prints PASS / FAIL with the evidence; the exit code is the number of FAILs.
Results go to /data/runs/verify/<stage>/.
"""
from __future__ import annotations

import gzip
import json
import math
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adsfuzz.fuzz import generator as G  # noqa: E402
from adsfuzz.fuzz.targets import GROUPS, TARGETS, CompositeSpace, build_plan, expand, make_targets  # noqa: E402
from adsfuzz.fuzz.targets.sensing import CALIB_FRAMES  # noqa: E402

OUT = Path("/data/runs/verify")
SCEN = "scenarios/intersection_signal_violation.scenic"
RESULTS = []


def check(name, ok, evidence=""):
    RESULTS.append((name, bool(ok), evidence))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {evidence}", flush=True)


def ego(route=3, start=10.0, timeout=60.0):
    return {"route": route, "start_s": start, "goal_back_off": 8.0, "timeout_s": timeout,
            "end": "timeout", "end_frac": 1.0}


GREEN = {"ego": [["green", 1e6]], "cross": [["red", 1e6]], "offset_s": 0.0}
RED = {"ego": [["red", 1e6]], "cross": [["green", 1e6]], "offset_s": 0.0}


# ---------------------------------------------------------------- running cases
class Run:
    def __init__(self, out: Path):
        self.out = out
        self.res = json.loads((out / "result.json").read_text()) if (out / "result.json").exists() else {}
        tf = out / "trace.json.gz"
        self.frames = json.load(gzip.open(tf))["frames"] if tf.exists() else []
        sl = out / "stack_logs" / "stack.log"
        self.log = sl.read_text(errors="replace") if sl.exists() else ""

    @property
    def ok(self):
        return self.res.get("status") == "ok"

    @property
    def kinds(self):
        return [v["kind"] for v in self.res.get("violations", [])]

    @property
    def notes(self):
        return self.res.get("notes") or []

    def ego_xy(self):
        return [(f["ents"]["ego"]["x"], f["ents"]["ego"]["y"]) for f in self.frames if "ego" in f["ents"]]

    def max_speed(self):
        return max([f["ents"]["ego"].get("speed", 0.0) for f in self.frames if "ego" in f["ents"]] or [0])

    def driven(self):
        p = self.ego_xy()
        return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(p, p[1:]))

    def cmd_types(self, entity=None):
        return {c["type"] for f in self.frames for c in f.get("cmd", [])
                if entity is None or c.get("entity") == entity}

    def failed_cmds(self):
        return [ln.split("failed:", 1)[1].strip()[:160] for ln in self.log.splitlines()
                if "adsfuzz_bridge" in ln and "failed:" in ln]

    def short(self):
        return (f"status={self.res.get('status')} viol={self.kinds} vmax={self.max_speed():.1f} "
                f"driven={self.driven():.0f}m err={(self.res.get('error') or '')[-120:]!r}")


def replay(stage: str, case: dict, config: str, video: bool = False) -> Run:
    d = OUT / stage
    (d / "cases").mkdir(parents=True, exist_ok=True)
    cf = d / "cases" / f"{case['id']}.json"
    cf.write_text(json.dumps(case, indent=1))
    out = d / case["id"]
    if out.exists():
        shutil.rmtree(out)
    t0 = time.time()
    p = subprocess.run(["adsfuzz", "replay", str(cf), "--config", config, "--out", str(out)]
                       + (["--video"] if video else []),
                       cwd=ROOT, capture_output=True, text=True)
    r = Run(out)
    if not r.res:
        r.res = {"status": "error", "error": (p.stderr or p.stdout)[-400:]}
    print(f"    ran {case['id']} in {time.time() - t0:.0f}s: {r.short()}", flush=True)
    return r


def campaign(stage: str, config: str, targets: str, runs: int, workers: int, scenario: str = None):
    out = OUT / stage / f"fuzz_{targets.replace(',', '_')}"
    if out.exists():
        shutil.rmtree(out)
    cmd = ["adsfuzz", "fuzz", "--targets", targets, "--runs", str(runs), "--workers", str(workers),
           "--out", str(out)]
    cmd += ["--backend", "lite"] if config == "lite" else ["--config", config]
    if scenario:
        cmd += ["--scenario", scenario]
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    rj = out / "results.jsonl"
    res = [json.loads(ln) for ln in rj.read_text().splitlines() if ln.strip()] if rj.exists() else []
    try:
        summ = json.loads(p.stdout[p.stdout.index("{"):])
    except ValueError:
        summ = {}
    return p.returncode, summ, res


def tool_errors(res):
    """Errors that are tool faults.  ``rejected / engage_failed`` (Autoware could not start
    from that ego pose, e.g. localization init failed) is an invalid input, counted apart."""
    nef = sum(1 for r in res if (r.get("error") or "").startswith("engage_failed"))
    errs = [(r.get("error") or "")[-150:] for r in res
            if r.get("status") != "ok" and not (r.get("error") or "").startswith("engage_failed")]
    return errs, nef


# ---------------------------------------------------------------- stage: static
def stage_static():
    from adsfuzz.map.mutate import build_ads_map
    from adsfuzz.overlay import build_overlay
    from adsfuzz.scenic_ss2 import mapapi

    rng = random.Random(0)
    # 1) every target x every backend: sample / mutate / crossover / build_plan
    for name in TARGETS:
        kw = {"scenario": str(ROOT / SCEN)} if name == "params" else {}
        t = TARGETS[name](**kw)
        errs = 0
        for _ in range(100):
            try:
                a, b = t.sample(rng), t.sample(rng)
                a = t.mutate(a, rng) or a
                t.crossover(a, b, rng)
            except Exception as e:  # noqa: BLE001
                errs += 1
                last = repr(e)
        check(f"static/{name}: sample/mutate/crossover x100", errs == 0, "" if not errs else last)
    for group in ("scenario", "slide-12", "all-ss2", "all-awsim"):
        names = expand([group])
        sp = CompositeSpace(make_targets(names))
        errs, last = 0, ""
        for i in range(40):
            try:
                x = sp.sample(rng)
                for _ in range(3):
                    x = sp.mutate(x, rng)
                for bk, ss in (("lite", None), ("ss2", "simple"), ("ss2", "awsim")):
                    kw = {"sensor_sim": ss} if ss else {}
                    build_plan({"id": f"s{i}", "targets": x, "seed": i}, bk, **kw)
            except Exception as e:  # noqa: BLE001
                errs += 1
                last = repr(e)[:200]
        check(f"static/group {group}: 40 samples -> plan on lite/ss2/awsim", errs == 0, last)

    # 2) every Autoware parameter of the catalogue resolves in the real config files
    cat = yaml.safe_load((ROOT / "configs/autoware_params.yaml").read_text())["params"]
    tmp = Path(tempfile.mkdtemp(dir="/tmp"))
    for name, d in cat.items():
        v = True if d.get("type") == "bool" else d.get("low", 1.0)
        _, log = build_overlay(tmp / name, {d["package"]: {d["file"]: {d["key"]: v}}})
        good = any("->" in ln for ln in log) and not any("skip" in ln or "not found" in ln for ln in log)
        check(f"static/autoware param {name}", good, "; ".join(log)[:200])
    # 3) every calibration frame exists in both sensor kits
    for kit in ("sample_sensor_kit", "awsim_sensor_kit"):
        for fr in CALIB_FRAMES:
            plan = build_plan({"targets": {"sensors": {"frame": fr, "dx": 0.1, "dy": 0, "dz": 0, "droll": 0,
                                                       "dpitch": 0, "dyaw": 0, "lidar_channels": 16,
                                                       "lidar_hres_deg": 0.2, "imu_noise": 0.0}}},
                              "ss2", sensor_sim="awsim" if kit.startswith("awsim") else "simple")
            _, log = build_overlay(tmp / f"{kit}_{fr.replace('/', '_')}", plan.overlay)
            good = len([ln for ln in log if "->" in ln]) == 6 and not any("skip" in ln for ln in log)
            check(f"static/calibration {kit}: {fr}", good, "" if good else "; ".join(log)[:200])
    shutil.rmtree(tmp, ignore_errors=True)

    # 4) every map operation produces a map
    src = Path(mapapi.default_map_path()).parent
    R = mapapi.ego_routes()[1]
    sigs = [sid for _, sid in R.signals]
    probe = TARGETS["map"]()
    for op in ("speed_limit", "drop_signal", "move_stop_line", "warp", "pcd_shift", "pcd_drop"):
        d = Path(tempfile.mkdtemp(dir="/data/runs"))
        try:
            o = probe._op(random.Random(1), op)
            log = build_ads_map(str(src), str(d / "map"), [o], R.lanelets, R.poly, sigs)
            files = sorted(p.name for p in (d / "map").iterdir())
            real = [p.name for p in (d / "map").iterdir() if not p.is_symlink()]
            check(f"static/map op {op}", bool(log) and bool(real), f"{o} -> {log[:1]} rewritten={real} files={files}")
        except Exception as e:  # noqa: BLE001
            check(f"static/map op {op}", False, repr(e)[:200])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    # 5) lite campaigns (lite skips what it cannot simulate, noting why)
    for tg in ("scenario,perception", "all-ss2"):
        rc, summ, res = campaign("static", "lite", tg, 40, 8)
        errs = [r.get("error") for r in res if r.get("status") != "ok"]
        check(f"static/lite campaign --targets {tg}", rc == 0 and summ.get("runs") == 40 and not errs,
              f"runs={summ.get('runs')} ok={summ.get('ok')} kinds={summ.get('kinds')} errs={errs[:1]}")


# ---------------------------------------------------------------- stage: ss2
def _scripted_actors():
    steps_v = [{"trig": "time", "at": 2.0 + 2 * i, "a": a, "v": 5.0, "acc": 1.0, "dir": "left",
                "ds": 20.0, "doff": 0.0} for i, a in enumerate(G.VEHICLE_ACTIONS) if a != "despawn"]
    steps_p = [{"trig": "time", "at": 2.0 + 2 * i, "a": a, "v": 1.2, "ds": 10.0, "doff": 3.0}
               for i, a in enumerate(G.PEDESTRIAN_ACTIONS) if a != "despawn"]
    return [
        {"type": "scripted_vehicle", "anchor": 0, "vehicle": "Car",
         "params": {"gap": 30.0, "offset": 0.0, "speed": 3.0}, "steps": steps_v,
         "appear_t": None, "despawn_t": 30.0},
        {"type": "scripted_pedestrian", "anchor": 0, "vehicle": "Car",
         "params": {"gap": 50.0, "offset": 5.0, "speed": 0.0}, "steps": steps_p,
         "appear_t": 3.0, "despawn_t": None},
    ]


def stage_ss2():
    C = "configs/ss2.yaml"
    S = "ss2"

    # signals: red forever -> stops before the light; green -> passes
    red = replay(S, {"id": "signals_red", "seed": 0, "targets": {"ego": ego(1), "signals": RED}}, C)
    check("ss2/signals: red light -> ego stops, no red_light", red.ok and "red_light" not in red.kinds
          and red.driven() < 60, red.short())
    grn = replay(S, {"id": "signals_green", "seed": 0, "targets": {"ego": ego(1), "signals": GREEN}}, C)
    check("ss2/signals: green light -> ego passes the light", grn.ok and grn.driven() > 100, grn.short())

    # map: signal removed from Autoware's map -> runs the red light
    mp = replay(S, {"id": "map_drop_signal", "seed": 0,
                    "targets": {"ego": ego(1), "signals": RED, "map": [{"op": "drop_signal", "k": 0}]}}, C)
    swapped = "adsfuzz.autoware_wrapper] map_path" in mp.log and "work/ads_map/lanelet2_map.osm" in mp.log
    check("ss2/map drop_signal: Autoware gets the mutated map", swapped, "wrapper log found" if swapped else "")
    check("ss2/map drop_signal: ego runs the red light", mp.ok and "red_light" in mp.kinds, mp.short())
    # map: speed limit x0.3 on the route -> slower
    sl = replay(S, {"id": "map_speed_limit", "seed": 0,
                    "targets": {"ego": ego(1), "signals": GREEN,
                                "map": [{"op": "speed_limit", "scale": 0.3, "scope": "route"}]}}, C)
    check("ss2/map speed_limit x0.3: ego slower than with the real map",
          sl.ok and sl.max_speed() < 0.7 * grn.max_speed(), f"{sl.max_speed():.1f} vs {grn.max_speed():.1f} m/s")
    for o in ({"op": "move_stop_line", "k": 0, "d": 4.0},
              {"op": "warp", "s": 40.0, "amp": 1.5, "radius": 20.0, "angle": 90.0},
              {"op": "pcd_shift", "dx": 0.8, "dy": -0.5, "dz": 0.1},
              {"op": "pcd_drop", "s": 40.0, "radius": 30.0}):
        r = replay(S, {"id": f"map_{o['op']}", "seed": 0,
                       "targets": {"ego": ego(1), "signals": GREEN, "map": [o]}}, C)
        loaded = "work/ads_map" in r.log
        check(f"ss2/map {o['op']}: run completes with the mutated map", r.ok and loaded and r.driven() > 20,
              f"{r.notes[:1]} loaded={loaded} {r.short()}")

    # autoware: max_vel -> top speed
    aw = replay(S, {"id": "autoware_max_vel", "seed": 0,
                    "targets": {"ego": ego(1), "signals": GREEN, "autoware": {"max_vel": 2.78}}}, C)
    check("ss2/autoware max_vel=2.78: ego top speed follows",
          aw.ok and aw.max_speed() < 3.5 < grn.max_speed() and any("max_vel" in n for n in aw.notes),
          f"{aw.max_speed():.1f} m/s, notes={aw.notes}")
    # autoware: a bool + an int-like + control/perception/localization package each
    cat = yaml.safe_load((ROOT / "configs/autoware_params.yaml").read_text())["params"]
    by_pkg = {}
    for n, d in cat.items():
        by_pkg.setdefault(d["package"], n)
    val = {n: (False if cat[n].get("type") == "bool" else cat[n]["high"]) for n in by_pkg.values()}
    ap = replay(S, {"id": "autoware_each_package", "seed": 0,
                    "targets": {"ego": ego(1), "signals": GREEN, "autoware": val}}, C)
    patched = [n for n in ap.notes if "->" in n]
    check("ss2/autoware: one parameter per config package, Autoware starts and drives",
          ap.ok and len(patched) == len(val) and ap.driven() > 20, f"{patched} {ap.short()}")

    # perception: obstacle ahead; detection off -> different outcome than detection on
    obs = [{"type": "static_obstacle", "anchor": 0, "vehicle": "Car", "params": {"gap": 45.0, "offset": 0.0},
            "appear_t": None, "despawn_t": None}]
    base = {"ego": ego(3, timeout=45.0), "signals": GREEN, "actors": obs}
    pb = replay(S, {"id": "perception_base", "seed": 0, "targets": dict(base)}, C)
    pl = replay(S, {"id": "perception_lost", "seed": 0, "targets": {
        **base, "perception": {"probability_of_lost": 1.0, "position_noise_stddev": 0.0, "detection_delay": 0.0,
                               "detection_range": 300.0, "lidar_delay": 0.0}}}, C)
    md_b, md_l = pb.res.get("metrics", {}).get("min_dist", 0), pl.res.get("metrics", {}).get("min_dist", 0)
    check("ss2/perception: obstacle seen -> no collision", pb.ok and "collision" not in pb.kinds, pb.short())
    check("ss2/perception lost=1.0: obstacle missed -> closer / collision",
          pl.ok and ("collision" in pl.kinds or md_l < md_b - 1.0), f"min_dist {md_l:.1f} vs {md_b:.1f}; {pl.short()}")

    # sensors (SS2 simple sensors: LiDAR model + calibration overlay)
    se = replay(S, {"id": "sensors", "seed": 0, "targets": {
        "ego": ego(1), "signals": GREEN,
        "sensors": {"frame": "sensor_kit_base_link.velodyne_top_base_link", "dx": 0.1, "dy": 0.0, "dz": 0.0,
                    "droll": 0.0, "dpitch": 0.0, "dyaw": 0.05, "lidar_channels": 8, "lidar_hres_deg": 0.5,
                    "imu_noise": 0.02}}}, C)
    check("ss2/sensors: calibration patched, run completes",
          se.ok and any("velodyne_top_base_link.yaw" in n for n in se.notes) and se.driven() > 20, se.short())

    # actors: every Action of slide 7 + appear/disappear on SS2
    ac = replay(S, {"id": "actors_all_actions", "seed": 1,
                    "targets": {"ego": ego(3, timeout=45.0), "signals": GREEN, "actors": _scripted_actors()}}, C)
    issued = ac.cmd_types()
    mapped = {"speed", "accel", "lane_change", "follow_lane", "follow_trajectory", "drive_to",
              "drive_straight", "set_pose", "despawn", "stop"}
    check("ss2/actors: every Action issued", mapped <= issued, f"missing={sorted(mapped - issued)}")
    check("ss2/actors: SS2 accepted every command", ac.ok and not ac.failed_cmds(), f"{ac.failed_cmds()[:3]}")
    ped = [n for f in ac.frames for n in f["ents"] if n.startswith("pedestrian")]
    veh_gone = not any(n.startswith("vehicle") and n != "ego" for f in ac.frames if f["t"] > 31 for n in f["ents"])
    check("ss2/actors: pedestrian appears, vehicle despawns at 30 s", bool(ped) and veh_gone, "")
    # generated actor types (violator, ped_cross, lead_brake, cut_in, static_obstacle, cruise)
    types = ["violator", "ped_cross", "lead_brake", "cut_in", "static_obstacle", "cruise"]
    rng = random.Random(5)
    gen = G.ActorGen()
    route = next(r for r in range(64)
                 if all(gen._anchors(r, G.ACTOR_SPECS[t]["anchor"]) > 0 for t in types))
    acts = []
    for t in types:
        a = G.ActorGen(types=[t], lifecycle_prob=0.0).random_actor(route, rng)
        acts.append(a)
    ga = replay(S, {"id": "actors_types", "seed": 2,
                    "targets": {"ego": ego(route, timeout=60.0), "signals": GREEN, "actors": acts}}, C)
    check("ss2/actors: built-in actor types run", ga.ok and not ga.failed_cmds(),
          f"route={route} {[a['type'] for a in acts]} {ga.short()}")

    # params + seed on an existing scenario
    pa = replay(S, {"id": "params", "scenario": SCEN, "seed": 0,
                    "targets": {"params": {"hazard_pattern": "pedestrian", "ego_route": 3,
                                           "pedestrian_trigger_m": 40.0, "domain_timeout_s": 90.0}}}, C)
    check("ss2/params: existing scenario with fuzzed params", pa.ok, pa.short())

    # a real campaign over everything SS2 supports
    rc, summ, res = campaign(S, C, "all-ss2", 6, 2)
    errs = [r.get("error", "")[-150:] for r in res if r.get("status") != "ok"]
    check("ss2/campaign --targets all-ss2 (6 runs)", rc == 0 and summ.get("runs") == 6 and not errs,
          f"ok={summ.get('ok')} kinds={summ.get('kinds')} errs={errs[:1]}")


# ---------------------------------------------------------------- stage: awsim
def _tf_yaw(stop: threading.Event, out: list):
    while not stop.is_set():
        p = subprocess.run("ROS_DOMAIN_ID=40 timeout 6 ros2 run tf2_ros tf2_echo sensor_kit_base_link "
                           "velodyne_top_base_link 2>/dev/null | grep -m1 'RPY (radian)'",
                           shell=True, capture_output=True, text=True)
        if "RPY" in p.stdout:
            out.append(float(p.stdout.split("[")[1].split("]")[0].split(",")[2]))
            return
        time.sleep(3)


def cam_stats(run_dir: Path, at=(5, 15, 25)):
    """(mean, std) of grey levels of camera.mp4 frames: (255, 0) = blown out, (0, 0) = black."""
    import numpy as np

    vid = Path(run_dir) / "camera.mp4"
    out = []
    for t in at:
        p = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", str(t), "-i", str(vid), "-frames:v", "1",
                            "-vf", "scale=320:180", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                           capture_output=True)
        if len(p.stdout) == 320 * 180:
            a = np.frombuffer(p.stdout, np.uint8).astype(float)
            out.append((round(a.mean(), 1), round(a.std(), 1)))
    return out


def _lidar_points(stop: threading.Event, out: list):
    """Point counts of the AWSIM LiDAR cloud (compacted: width = number of hits)."""
    while not stop.is_set() and len(out) < 8:
        p = subprocess.run("ROS_DOMAIN_ID=40 timeout 8 ros2 topic echo --once "
                           "/sensing/lidar/top/pointcloud_raw_ex --field width 2>/dev/null",
                           shell=True, capture_output=True, text=True)
        try:
            out.append(int(p.stdout.split()[0]))
        except (ValueError, IndexError):
            pass
        time.sleep(2)


def _with_points(fn):
    stop, pts = threading.Event(), []
    th = threading.Thread(target=_lidar_points, args=(stop, pts), daemon=True)
    th.start()
    r = fn()
    stop.set()
    th.join(15)
    return r, pts


def stage_awsim():
    C = "configs/awsim.yaml"
    S = "awsim"
    params = {"hazard_pattern": "pedestrian", "ego_route": 3, "pedestrian_trigger_m": 40.0,
              "domain_timeout_s": 110.0}
    base, base_pts = _with_points(
        lambda: replay(S, {"id": "baseline", "scenario": SCEN, "seed": 0, "targets": {"params": params}}, C,
                       video=True))
    # MRM may flicker when the server is busy (EKF / NDT starved): Autoware's default
    # behaviour, not a tool fault, so only the goal is required here
    check("awsim/baseline: Autoware drives to the goal", base.ok
          and base.res["metrics"].get("goal_reached") == 1.0 and "collision" not in base.kinds,
          base.short())

    player = Path.home() / ".config/unity3d/TIERIV/AWSIM/Player.log"
    env = {"sun_elevation_deg": -5.0, "sun_azimuth_deg": 90.0, "sun_intensity_scale": 0.1,
           "fog_visibility_m": 30.0, "exposure_bias": -1.0}
    ev = replay(S, {"id": "environment", "scenario": SCEN, "seed": 0,
                    "targets": {"params": params, "environment": env}}, C, video=True)
    plog = player.read_text(errors="replace") if player.exists() else ""
    applied = [ln for ln in plog.splitlines() if "[adsfuzz.env]" in ln]
    check("awsim/environment: AWSIM applied sun/fog/exposure", ev.ok and len(applied) == 3, "; ".join(applied))
    # Autoware may or may not react to the darker / foggier images: only require the run to finish
    # and report whether the behaviour changed
    differs = ev.kinds != base.kinds or abs(ev.driven() - base.driven()) > 20
    check("awsim/environment: night+fog run completes",
          ev.ok, f"behaviour {'differs from' if differs else 'same as'} daytime; {ev.short()}")

    # rain: cameras (streaks, wet roads, darker sky, shorter visibility) + LiDAR (beam loss, noise)
    rain = {"sun_elevation_deg": 45.0, "sun_azimuth_deg": 90.0, "sun_intensity_scale": 1.0,
            "fog_visibility_m": 3000.0, "exposure_bias": 0.0, "rain": True, "rain_mmh": 30.0}
    rv, rain_pts = _with_points(lambda: replay(S, {"id": "rain", "scenario": SCEN, "seed": 0,
                                                   "targets": {"params": params, "environment": rain}}, C,
                                                   video=True))
    plog = player.read_text(errors="replace") if player.exists() else ""
    rl = [ln for ln in plog.splitlines() if "[adsfuzz.env]" in ln and ("rain" in ln or "wet" in ln)]
    has = lambda k: any(k in ln for ln in rl)
    check("awsim/environment rain: AWSIM applied rain to cameras and LiDAR",
          rv.ok and has("rain 30") and has("rain on lidar") and has("wet road")
          and any("rain streaks" in ln and "FollowCamera" not in ln for ln in rl),  # a sensor camera
          "; ".join(rl[:6]))
    check("awsim/environment rain: run completes", rv.ok, rv.short())
    # camera images: day and rain must show a scene (not blown out / flat); night must be darker
    cs_day, cs_night, cs_rain = cam_stats(OUT / S / "baseline"), cam_stats(OUT / S / "environment"), \
        cam_stats(OUT / S / "rain")
    scene = lambda cs: bool(cs) and all(15 < m < 235 and sd > 12 for m, sd in cs)
    mean = lambda cs: sum(m for m, _ in cs) / max(1, len(cs))
    check("awsim/camera: daytime image shows a scene", scene(cs_day), f"(mean, std)={cs_day}")
    check("awsim/camera: rain image shows a scene", scene(cs_rain), f"(mean, std)={cs_rain}")
    check("awsim/camera: night+fog image darker than day", bool(cs_night) and mean(cs_night) < mean(cs_day) - 20,
          f"night={cs_night} day={cs_day}")
    med = lambda xs: sorted(xs)[len(xs) // 2] if xs else 0
    check("awsim/environment rain: LiDAR returns fewer points than when dry",
          med(rain_pts) > 0 and med(base_pts) > 0 and med(rain_pts) < 0.95 * med(base_pts),
          f"median points dry={med(base_pts)} rain={med(rain_pts)} (dry {base_pts}, rain {rain_pts})")

    sens = {"frame": "sensor_kit_base_link.velodyne_top_base_link", "dx": 0.0, "dy": 0.0, "dz": 0.0,
            "droll": 0.0, "dpitch": 0.0, "dyaw": 0.06, "lidar_channels": 32, "lidar_hres_deg": 0.2,
            "imu_noise": 0.0}
    stop, yaw = threading.Event(), []
    th = threading.Thread(target=_tf_yaw, args=(stop, yaw), daemon=True)
    th.start()
    se = replay(S, {"id": "sensors", "scenario": SCEN, "seed": 0, "targets": {"params": params, "sensors": sens}}, C)
    stop.set()
    th.join(10)
    check("awsim/sensors: Autoware uses the shifted LiDAR mount (TF yaw 1.575 -> 1.635)",
          se.ok and yaw and abs(yaw[0] - 1.635) < 1e-3, f"tf yaw={yaw} {se.short()}")

    rc, summ, res = campaign(S, C, "all-awsim", 3, 1)
    errs, nef = tool_errors(res)
    check("awsim/campaign --targets all-awsim (3 runs)",
          rc == 0 and summ.get("runs") == 3 and not errs and summ.get("ok", 0) >= 1,
          f"ok={summ.get('ok')} engage_failed={nef} kinds={summ.get('kinds')} errs={errs[:1]}")


# ---------------------------------------------------------------- per-target campaigns
EACH = {
    "lite": ("lite", ["ego", "actors", "signals", "seed", "params", "perception"], 20, 8),
    "ss2": ("configs/ss2.yaml", ["ego", "actors", "signals", "seed", "params", "perception",
                                 "sensors", "autoware", "map"], 3, 2),
    "awsim": ("configs/awsim.yaml", ["ego", "actors", "signals", "seed", "environment", "sensors",
                                     "autoware", "map", "perception"], 2, 1),
}


def stage_each(backend: str, only=None):
    """Fuzz every target ON ITS OWN: each campaign mutates only that target.
    ``each-awsim=environment,map`` restricts the stage to those targets."""
    config, names, runs, workers = EACH[backend]
    names = [n for n in names if not only or n in only]
    for name in names:
        rc, summ, res = campaign(f"each_{backend}", config, name, runs, workers,
                                 scenario=None if TARGETS[name].generates_scenario else SCEN)
        errs, nef = tool_errors(res)
        vals = [(r.get("x") or {}).get(name, r.get("x")) for r in res]
        distinct = len({json.dumps(v, sort_keys=True) for v in vals})
        notes = sorted({n for r in res for n in (r.get("notes") or []) if "no effect with backend" in n})
        good = (rc == 0 and summ.get("runs") == runs and not errs and summ.get("ok", 0) >= 1
                and distinct >= min(2, runs))
        if name in ("perception",) and backend == "awsim":
            good = good and bool(notes)  # not available with AWSIM: must be skipped with a note
        check(f"each/{backend}: --targets {name} ({runs} runs)", good,
              f"ok={summ.get('ok')} engage_failed={nef} distinct_values={distinct} kinds={summ.get('kinds')} "
              f"notes={notes[:1]} errs={errs[:1]}")


def main():
    stages = sys.argv[1:] or ["static"]
    for s in stages:
        print(f"===== {s} =====", flush=True)
        try:
            if s.startswith("each-"):
                bk, _, only = s.split("-", 1)[1].partition("=")
                stage_each(bk, only.split(",") if only else None)
            else:
                {"static": stage_static, "ss2": stage_ss2, "awsim": stage_awsim}[s]()
        except Exception as e:  # noqa: BLE001 -- record and go on with the next stage
            import traceback
            traceback.print_exc()
            check(f"{s}: stage crashed", False, repr(e)[:300])
    fails = [r for r in RESULTS if not r[1]]
    print(f"\n===== {len(RESULTS) - len(fails)} PASS / {len(fails)} FAIL =====")
    for n, _, e in fails:
        print(f"  FAIL {n}: {e}")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"summary_{'_'.join(stages).replace('=', '-').replace(',', '-')}.json").write_text(json.dumps(RESULTS, indent=1, ensure_ascii=False))
    sys.exit(len(fails))


if __name__ == "__main__":
    main()
