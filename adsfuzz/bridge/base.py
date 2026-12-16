"""Bridge protocol shared by every backend.

The Scenic simulator interface (``adsfuzz.scenic_ss2``) only talks to a
``Bridge``.  Two implementations exist:

* ``ZmqBridge`` (``zmq_client.py``): JSON over ZeroMQ REQ/REP to the C++ ROS 2
  node ``adsfuzz_bridge`` which drives scenario_simulator_v2's
  ``traffic_simulator::API`` (-> simple_sensor_simulator or AWSIM, + Autoware).
* ``LiteBridge`` (``lite.py``): a pure-python kinematic simulator with a toy
  "autopilot" ego.  Same protocol, used for fast iteration / CI / debugging of
  scenarios and fuzzing strategies without the heavy stack.

All poses are in the Autoware ``map`` frame; ``yaw`` is measured from +x (ROS
convention).  Conversion to Scenic's heading convention happens in the Scenic
interface only.

Message format (request -> reply), all JSON objects::

  {"op": "hello"}                                  -> {"ok": true, "backend": str, "version": str}
  {"op": "spawn", "name", "kind": ego|vehicle|pedestrian|misc,
   "pose": {x,y,z,yaw}, "dims": {length,width,height}, "subtype": str,
   "model3d": str, "speed": float, "sensor": {...}} -> {"ok": true}
  {"op": "ego_route", "goals": [{x,y,z,yaw}, ...]}  -> {"ok": true}
  {"op": "engage", "timeout": float}               -> {"ok": bool, "elapsed": float}
  {"op": "start_npc_logic"}                        -> {"ok": true}
  {"op": "step", "commands": [Command...]}         -> StepReply
  {"op": "close"}                                  -> {"ok": true}

Command (one per entity per step, executed before the frame update)::

  {"entity": name, "type": <see COMMAND_TYPES>, ...args}

StepReply::

  {"ok": true, "time": float,
   "entities": {name: {x,y,z,yaw,speed,accel,lanelet_id,s,offset}},
   "collisions": [[a, b], ...],            # pairs currently overlapping
   "ego": {"action": str, "mrm_state": str, "emergency": str,
           "engaged": bool, "goal_reached": bool, ...},
   "signals": {signal_id: state_str}}
"""
from __future__ import annotations

import abc
from typing import Any, Dict, List, Optional

PROTOCOL_VERSION = "1"

COMMAND_TYPES = {
    # type                : args
    "speed": ("target", "continuous", "acceleration"),   # SetVelocityAction
    "accel": ("value",),                                  # SetAccelerationAction (one shot)
    "follow_lane": (),                                    # FollowLaneAction
    "lane_change": ("direction",),                        # LaneChangeAction  (left|right)
    "follow_trajectory": ("points", "speed"),             # FollowTrajectoryAction [[x,y],...]
    "drive_to": ("x", "y", "yaw"),                        # DriveToPositionAction / WalkToPositionAction
    "drive_straight": (),                                 # DriveStraightAction
    "set_pose": ("x", "y", "yaw", "speed"),               # SetPositionAction
    "stop": (),                                           # StopWalkingAction
    "despawn": (),                                        # DespawnEntityAction
    "signal": ("signal_id", "state"),                     # traffic light (entity is ignored)
}


class BridgeError(RuntimeError):
    pass


class Bridge(abc.ABC):
    """Backend-agnostic simulator bridge."""

    backend_name = "abstract"

    @abc.abstractmethod
    def request(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        ...

    # convenience wrappers --------------------------------------------------
    def call(self, op: str, **kw) -> Dict[str, Any]:
        msg = {"op": op, **kw}
        rep = self.request(msg)
        if not rep.get("ok", False) and op not in ("engage",):
            raise BridgeError(f"bridge op {op!r} failed: {rep.get('error', rep)}")
        return rep

    def hello(self):
        return self.call("hello")

    def spawn(self, name: str, kind: str, pose: dict, dims: dict, subtype: str = "",
              model3d: str = "", speed: float = 0.0, sensor: Optional[dict] = None):
        """``sensor`` (ego only): simulated sensor configuration / perception faults
        (probability_of_lost, position_noise_stddev, detection_delay, detection_range,
        lidar_delay, lidar_channels, lidar_hres_deg, imu_noise, random_seed)."""
        kw = {"sensor": sensor} if sensor else {}
        return self.call("spawn", name=name, kind=kind, pose=pose, dims=dims,
                         subtype=subtype, model3d=model3d, speed=speed, **kw)

    def ego_route(self, goals: List[dict]):
        return self.call("ego_route", goals=goals)

    def engage(self, timeout: float = 120.0, max_speed: Optional[float] = None):
        """Wait until the ADS is engaged.  ``max_speed`` [m/s] caps the ego's planned speed
        (SS2: Autoware velocity limit; lite: the LiteADS cruise speed)."""
        if max_speed is None:
            return self.call("engage", timeout=timeout)
        return self.call("engage", timeout=timeout, max_speed=float(max_speed))

    def start_npc_logic(self):
        return self.call("start_npc_logic")

    def step(self, commands: Optional[List[dict]] = None) -> Dict[str, Any]:
        return self.call("step", commands=commands or [])

    def close(self):
        try:
            return self.call("close")
        except Exception:  # noqa: BLE001 - closing must never raise
            return {"ok": False}
