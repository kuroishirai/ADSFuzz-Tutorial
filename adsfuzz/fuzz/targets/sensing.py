"""Sensor-side targets: ``perception`` (detection faults) and ``sensors`` (sensor configuration)."""
from __future__ import annotations

import random
from typing import Any, Dict, List

from ..space import ParamSpec
from .base import FuzzTarget, RunPlan


class PerceptionTarget(FuzzTarget):
    """Faults of the simulated object detection (SS2 simple_sensor_simulator).

    In the SS2 setup Autoware gets objects from a *detection sensor* instead of
    running its perception stack, so perception errors are injected there:
    missed objects, position noise, latency and a shorter detection range.
    (With AWSIM Autoware's real perception runs; use ``environment`` / ``sensors``.)
    The lite backend's toy ADS honours the same knobs."""

    name = "perception"
    title = "認識の不具合（見落とし・位置のずれ・遅れ・見える距離）"
    slides = "12（センサ）"
    backends = ("lite", "ss2-simple")

    def make_specs(self):
        return {s.name: s for s in [
            ParamSpec("probability_of_lost", "float", 0.0, 0.6),
            ParamSpec("position_noise_stddev", "float", 0.0, 0.8),
            ParamSpec("detection_delay", "float", 0.0, 0.5),
            ParamSpec("detection_range", "float", 30.0, 200.0),
            ParamSpec("lidar_delay", "float", 0.0, 0.2),
        ]}

    def apply(self, value: Dict[str, Any], plan: RunPlan) -> None:
        sensor = plan.runtime.setdefault("ego_sensor", {})
        sensor.update({k: float(v) for k, v in value.items()})
        sensor["random_seed"] = plan.seed % (2 ** 31)
        plan.lite_ads.update({"perception_range": float(value.get("detection_range", 80.0)),
                              "miss_prob": float(value.get("probability_of_lost", 0.0)),
                              "pos_noise": float(value.get("position_noise_stddev", 0.0)),
                              "perception_delay": float(value.get("detection_delay", 0.0))})


# frames whose mounting can be perturbed (sensor_kit_calibration.yaml / sensors_calibration.yaml)
CALIB_FRAMES: List[str] = [
    "base_link.sensor_kit_base_link",              # the whole sensor kit
    "sensor_kit_base_link.velodyne_top_base_link",  # main LiDAR (NDT + objects)
    "sensor_kit_base_link.traffic_light_left_camera/camera_link",  # traffic-light camera
    "sensor_kit_base_link.camera0/camera_link",
    "sensor_kit_base_link.gnss_link",
    "sensor_kit_base_link.tamagawa/imu_link",
]


class SensorsTarget(FuzzTarget):
    """Ego sensor configuration (slide 12 "自車のセンサの構成").

    * mounting / calibration error: the pose of one sensor frame in the sensor-kit
      calibration that *Autoware* uses is shifted (the simulated sensor stays where
      it is) -> LiDAR / camera data are interpreted with a wrong extrinsic.
      Applied by patching ``<sensor_model>_description/config/*.yaml`` in a
      per-run package overlay (AMENT_PREFIX_PATH).
    * simulated LiDAR / IMU of SS2: number of channels, horizontal resolution, IMU noise.
    """

    name = "sensors"
    title = "センサの構成（取り付け位置・向きのずれ、LiDAR の本数・解像度、IMU の雑音）"
    slides = "12"
    backends = ("ss2-simple", "ss2-awsim")

    def make_specs(self):
        return {s.name: s for s in [
            ParamSpec("frame", "choice", values=list(CALIB_FRAMES)),
            ParamSpec("dx", "float", -0.1, 0.1), ParamSpec("dy", "float", -0.1, 0.1),
            ParamSpec("dz", "float", -0.1, 0.1),
            ParamSpec("droll", "float", -0.02, 0.02), ParamSpec("dpitch", "float", -0.02, 0.02),
            ParamSpec("dyaw", "float", -0.03, 0.03),
            ParamSpec("lidar_channels", "int", 16, 64),
            ParamSpec("lidar_hres_deg", "float", 0.1, 0.4),
            ParamSpec("imu_noise", "float", 0.0, 0.03),
        ]}

    def apply(self, value: Dict[str, Any], plan: RunPlan) -> None:
        parent, frame = value["frame"].split(".", 1)
        fname = "sensors_calibration.yaml" if parent == "base_link" else "sensor_kit_calibration.yaml"
        pkg = (plan.stack.get("sensor_model") or
               ("awsim_sensor_kit" if plan.sensor_sim == "awsim" else "sample_sensor_kit"))
        patch = {f"{parent}.{frame}.{k}": ("+", float(value[d]))
                 for k, d in (("x", "dx"), ("y", "dy"), ("z", "dz"), ("roll", "droll"),
                              ("pitch", "dpitch"), ("yaw", "dyaw"))}
        plan.overlay.setdefault(f"{pkg}_description", {}).setdefault(f"config/{fname}", {}).update(patch)
        sensor = plan.runtime.setdefault("ego_sensor", {})
        sensor.update({"lidar_channels": int(value["lidar_channels"]),
                       "lidar_hres_deg": float(value["lidar_hres_deg"]),
                       "imu_noise": float(value["imu_noise"])})
