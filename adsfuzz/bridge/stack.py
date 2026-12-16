"""Lifecycle of the heavy simulation stack for one run (SS2 + Autoware [+ AWSIM]).

One ``Stack`` == one isolated set of processes:
  ROS_DOMAIN_ID = base_domain + worker_id   (isolates DDS traffic)
  ZMQ ports     = distinct per worker        (Scenic<->bridge, bridge<->sensor sim)
so several workers can run side by side in the same container (GPU permitting).

Everything is started in its own process group and torn down with SIGINT ->
SIGTERM -> SIGKILL, because Autoware spawns hundreds of child processes.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .zmq_client import ZmqBridge


@dataclass
class StackConfig:
    map_path: str                       # directory containing lanelet2_map.osm + pointcloud_map.pcd
    lanelet2_map_file: str = "lanelet2_map.osm"
    sensor_sim: str = "simple"          # simple (SS2 simple_sensor_simulator) | awsim
    awsim_binary: Optional[str] = None  # AWSIM player built WITH the ScenarioSimulatorConnection scene
    awsim_args: List[str] = field(default_factory=list)
    awsim_startup_s: float = 20.0
    architecture_type: str = "awf/universe/20250130"
    vehicle_model: str = "sample_vehicle"
    sensor_model: str = "sample_sensor_kit"
    autoware_launch_file: str = ""      # default: planning_simulator (simple) / e2e_simulator (awsim)
    initialize_duration: int = 120
    frame_rate: float = 20.0
    real_time_factor: float = 1.0
    launch_rviz: bool = False
    record: bool = False
    base_domain_id: int = 40
    base_zmq_port: int = 7700
    base_ss2_port: int = 5600
    ready_timeout_s: float = 300.0
    extra_launch_args: Dict[str, str] = field(default_factory=dict)
    autoware_params: Dict[str, str] = field(default_factory=dict)  # forwarded as autoware.<k>:=<v>
    # fuzz targets: package overlays put in front of AMENT_PREFIX_PATH (patched Autoware
    # parameter / calibration files) and environment variables for AWSIM (weather, time)
    overlay_prefixes: List[str] = field(default_factory=list)
    awsim_env: Dict[str, str] = field(default_factory=dict)
    # `map` fuzz target: map directory given to Autoware only (SS2/AWSIM keep map_path)
    ads_map_path: Optional[str] = None
    record_camera: bool = False         # record the ego camera to <log_dir>/camera.mp4 (AWSIM)
    camera_topic: str = "/sensing/camera/traffic_light/image_raw"


class Stack:
    def __init__(self, cfg: StackConfig, worker_id: int = 0, log_dir: Optional[Path] = None):
        self.cfg = cfg
        self.worker_id = worker_id
        self.domain_id = cfg.base_domain_id + worker_id
        self.zmq_port = cfg.base_zmq_port + worker_id
        self.ss2_port = cfg.base_ss2_port + worker_id
        self.log_dir = Path(log_dir or f"/tmp/adsfuzz_w{worker_id}")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.procs: List[subprocess.Popen] = []
        self._logs = []

    # ------------------------------------------------------------------
    def env(self) -> dict:
        env = dict(os.environ)
        env["ROS_DOMAIN_ID"] = str(self.domain_id)
        env.setdefault("RMW_IMPLEMENTATION", "rmw_cyclonedds_cpp")
        env["ROS_LOCALHOST_ONLY"] = env.get("ROS_LOCALHOST_ONLY", "0")
        if self.cfg.overlay_prefixes:
            env["AMENT_PREFIX_PATH"] = ":".join(
                list(self.cfg.overlay_prefixes) + [p for p in env.get("AMENT_PREFIX_PATH", "").split(":") if p])
        env.update(getattr(self, "_extra_env", {}))
        return env

    def _spawn(self, name: str, cmd: List[str]) -> subprocess.Popen:
        log = open(self.log_dir / f"{name}.log", "w")
        self._logs.append(log)
        p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=self.env(),
                             start_new_session=True)
        self.procs.append(p)
        return p

    def launch_cmd(self) -> List[str]:
        c = self.cfg
        awsim = c.sensor_sim == "awsim"
        launch_file = c.autoware_launch_file or ("e2e_simulator.launch.xml" if awsim
                                                 else "planning_simulator.launch.xml")
        args = {
            "map_path": c.map_path,
            "lanelet2_map_file": c.lanelet2_map_file,
            "port": str(self.zmq_port),
            "ss2_port": str(self.ss2_port),
            "architecture_type": c.architecture_type,
            "vehicle_model": c.vehicle_model,
            "sensor_model": "awsim_sensor_kit" if awsim and c.sensor_model == "sample_sensor_kit"
            else c.sensor_model,
            "autoware_launch_file": launch_file,
            "launch_simple_sensor_simulator": "false" if awsim else "true",
            "initialize_duration": str(c.initialize_duration),
            "global_frame_rate": str(c.frame_rate),
            "global_real_time_factor": str(c.real_time_factor),
            "launch_rviz": str(c.launch_rviz).lower(),
            "record": str(c.record).lower(),
            "output_directory": str(self.log_dir),
            **c.extra_launch_args,
        }
        if c.ads_map_path:
            # SS2 appends map_path after our arguments -> go through a wrapper launch file
            # that swaps the map (ros2_ws/src/adsfuzz_bridge/launch/autoware_wrapper.launch.py)
            self._extra_env = {**getattr(self, "_extra_env", {}),
                               "ADSFUZZ_AUTOWARE_LAUNCH_PACKAGE": args.get("autoware_launch_package", "autoware_launch"),
                               "ADSFUZZ_AUTOWARE_LAUNCH_FILE": launch_file,
                               "ADSFUZZ_ADS_MAP_PATH": c.ads_map_path}
            args["autoware_launch_package"] = "adsfuzz_bridge"
            args["autoware_launch_file"] = "autoware_wrapper.launch.py"
        aw = {"rviz": str(c.launch_rviz).lower(), **c.autoware_params}
        for k, v in aw.items():
            args[f"autoware.{k}"] = str(v)
        return ["ros2", "launch", "adsfuzz_bridge", "adsfuzz.launch.py"] + [f"{k}:={v}" for k, v in args.items()]

    def start(self) -> ZmqBridge:
        c = self.cfg
        if c.sensor_sim == "awsim":
            if not c.awsim_binary or not Path(c.awsim_binary).exists():
                raise FileNotFoundError(
                    "sensor_sim=awsim needs an AWSIM player built with the "
                    "ScenarioSimulatorConnection scene (see docs/AWSIM.md); got "
                    f"{c.awsim_binary!r}")
            # AWSIM (patched by scripts/build_awsim.sh) binds its SS2 ZeroMQ socket to
            # $AWSIM_SS2_ADDRESS, so each worker gets its own port.  Without a display we
            # render into a virtual X server (xvfb-run); the NVIDIA Vulkan driver still
            # does the rendering on the GPU.
            self._extra_env = {"AWSIM_SS2_ADDRESS": f"tcp://*:{self.ss2_port}",
                               **{k: str(v) for k, v in c.awsim_env.items()}}
            cmd = [c.awsim_binary, *c.awsim_args]
            if not os.environ.get("DISPLAY") and shutil.which("xvfb-run"):
                cmd = ["xvfb-run", "-a", "-s", "-screen 0 1920x1080x24"] + cmd
            _check_gpu()
            awsim = self._spawn("awsim", cmd)
            deadline = time.time() + c.awsim_startup_s
            while time.time() < deadline:
                if awsim.poll() is not None:
                    raise RuntimeError(
                        f"AWSIM exited during startup (code {awsim.returncode}); see "
                        f"{self.log_dir / 'awsim.log'} and ~/.config/unity3d/TIERIV/AWSIM/Player.log"
                        + _player_log_hint())
                time.sleep(0.5)
        self._spawn("stack", self.launch_cmd())
        bridge = ZmqBridge(f"tcp://127.0.0.1:{self.zmq_port}",
                           timeout_s=max(600.0, c.initialize_duration * 2))
        bridge.wait_ready(c.ready_timeout_s)
        if c.record_camera:
            rec = Path(__file__).with_name("camera_recorder.py")
            self._spawn("camera", ["/usr/bin/python3", str(rec), "--topic", c.camera_topic,
                                   "--out", str(self.log_dir / "camera_raw.mp4")])
        return bridge

    def stop(self, grace_s: float = 10.0) -> None:
        # SS2's concealer starts Autoware in its own session, so killing our process groups
        # can leave it orphaned (it then keeps running for the rest of the container's life).
        # Remember every descendant now and make sure none survives.
        descendants = set()
        for p in self.procs:
            if p.poll() is None:
                descendants |= _descendants(p.pid)
        for sig, wait in ((signal.SIGINT, grace_s), (signal.SIGTERM, 5.0), (signal.SIGKILL, 2.0)):
            alive = [p for p in self.procs if p.poll() is None]
            if not alive:
                break
            for p in alive:
                try:
                    os.killpg(p.pid, sig)
                except ProcessLookupError:
                    pass
            deadline = time.time() + wait
            while time.time() < deadline and any(p.poll() is None for p in alive):
                time.sleep(0.2)
        for pid in descendants:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        for f in self._logs:
            f.close()
        self.procs.clear()
        self._logs.clear()
        raw = self.log_dir / "camera_raw.mp4"
        if raw.exists() and raw.stat().st_size > 0 and shutil.which("ffmpeg"):
            # re-encode to H.264 so that it plays in browsers / QuickTime
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw), "-c:v", "libx264",
                            "-pix_fmt", "yuv420p", str(self.log_dir.parent / "camera.mp4")],
                           check=False)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


def _descendants(root: int) -> set:
    """All live descendant PIDs of ``root`` (read from /proc; no psutil needed)."""
    children = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            ppid = int((d / "stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            continue
        children.setdefault(ppid, []).append(int(d.name))
    out, todo = set(), [root]
    while todo:
        for c in children.get(todo.pop(), []):
            if c not in out:
                out.add(c)
                todo.append(c)
    return out


def _check_gpu() -> None:
    """Fail fast when the container has lost its GPU (e.g. after `systemctl daemon-reload` on
    the host, which resets the container's device cgroup: nvidia-smi then says
    "Failed to initialize NVML: Unknown Error" and AWSIM finds no Vulkan device)."""
    if not shutil.which("nvidia-smi"):
        return
    r = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(
            "GPU is not accessible in this container (" + (r.stdout + r.stderr).strip()
            + "). Recreate the container: `docker rm -f <name>` and run scripts/run.sh again "
            "(scripts/run.sh also does this automatically when it detects the problem).")


def _player_log_hint() -> str:
    log = Path.home() / ".config/unity3d/TIERIV/AWSIM/Player.log"
    try:
        tail = log.read_text(errors="replace").strip().splitlines()[-2:]
    except OSError:
        return ""
    return "\n  Player.log: " + " | ".join(tail)
