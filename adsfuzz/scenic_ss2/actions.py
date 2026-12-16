"""Scenic Actions -> bridge commands (mirrors the Action list of the Scenic-AWSIM slides).

One object may issue at most one action per step (SS2 restriction); this is
enforced in ``SS2Simulation.actionsAreCompatible``.
"""
from __future__ import annotations

import math

from scenic.core.simulators import Action


def _xy(p):
    if hasattr(p, "x"):
        return float(p.x), float(p.y)
    return float(p[0]), float(p[1])


class SS2Action(Action):
    def command(self, agent, sim) -> dict:  # pragma: no cover - abstract
        raise NotImplementedError

    def applyTo(self, agent, sim):
        cmd = self.command(agent, sim)
        if cmd is not None:
            cmd.setdefault("entity", sim.nameOf(agent))
            sim.queueCommand(cmd)

    def __repr__(self):
        return f"{type(self).__name__}({', '.join(f'{k}={v!r}' for k, v in vars(self).items())})"


class SetVelocityAction(SS2Action):
    """Change target speed [m/s]. continuous=True keeps the target thereafter."""

    def __init__(self, speed, continuous=True, acceleration=None):
        self.speed, self.continuous, self.acceleration = float(speed), bool(continuous), acceleration

    def command(self, agent, sim):
        return {"type": "speed", "target": self.speed, "continuous": self.continuous,
                "acceleration": self.acceleration}


class SetAccelerationAction(SS2Action):
    def __init__(self, value):
        self.value = float(value)

    def command(self, agent, sim):
        return {"type": "accel", "value": self.value}


class FollowLaneAction(SS2Action):
    def command(self, agent, sim):
        return {"type": "follow_lane"}


class LaneChangeAction(SS2Action):
    def __init__(self, direction="left"):
        assert direction in ("left", "right")
        self.direction = direction

    def command(self, agent, sim):
        return {"type": "lane_change", "direction": self.direction}


class FollowTrajectoryAction(SS2Action):
    def __init__(self, points, speed=None):
        self.points = [list(_xy(p)) for p in points]
        self.speed = speed

    def command(self, agent, sim):
        return {"type": "follow_trajectory", "points": self.points, "speed": self.speed}


class DriveToPositionAction(SS2Action):
    def __init__(self, position, heading=None, speed=None):
        self.x, self.y = _xy(position)
        self.heading = heading
        self.speed = speed

    def command(self, agent, sim):
        yaw = None if self.heading is None else float(self.heading) + math.pi / 2
        return {"type": "drive_to", "x": self.x, "y": self.y, "yaw": yaw, "speed": self.speed}


class WalkToPositionAction(DriveToPositionAction):
    pass


class DriveStraightAction(SS2Action):
    def command(self, agent, sim):
        return {"type": "drive_straight"}


class SetPositionAction(SS2Action):
    def __init__(self, position, heading=None, speed=None):
        self.x, self.y = _xy(position)
        self.heading, self.speed = heading, speed

    def command(self, agent, sim):
        h = agent.heading if self.heading is None else self.heading
        return {"type": "set_pose", "x": self.x, "y": self.y, "yaw": float(h) + math.pi / 2,
                "speed": self.speed}


class StopWalkingAction(SS2Action):
    def command(self, agent, sim):
        return {"type": "stop"}


class DespawnEntityAction(SS2Action):
    def command(self, agent, sim):
        sim.markDespawned(agent)
        return {"type": "despawn"}


class SetTrafficLightAction(SS2Action):
    """state: green | yellow | red  (applied to the regulatory element ``signal_id``)."""

    def __init__(self, state, signal_id=None):
        self.state, self.signal_id = state, signal_id

    def command(self, agent, sim):
        sid = self.signal_id if self.signal_id is not None else agent.signal_id
        sim.signalStates[int(sid)] = self.state
        return {"type": "signal", "signal_id": int(sid), "state": self.state}


def make_action(spec: dict, agent=None) -> Action:
    """Build an Action from a concrete spec (used by the generated ``Scripted`` behavior).

    ``a`` selects the Action of slide 7; coordinates are already resolved::

        speed {v} | accel {acc} | follow_lane | lane_change {dir} |
        follow_trajectory {pts, v} | drive_to / walk_to {x, y, h} | drive_straight |
        set_pose {x, y, h, v} | stop | despawn
    """
    a = spec["a"]
    if a == "speed":
        return SetVelocityAction(spec.get("v", 0.0))
    if a == "accel":
        return SetAccelerationAction(spec.get("acc", 0.0))
    if a == "follow_lane":
        return FollowLaneAction()
    if a == "lane_change":
        return LaneChangeAction(spec.get("dir", "left"))
    if a == "follow_trajectory":
        return FollowTrajectoryAction(spec["pts"], spec.get("v"))
    if a == "drive_to":
        return DriveToPositionAction((spec["x"], spec["y"]), spec.get("h"), spec.get("v"))
    if a == "walk_to":
        return WalkToPositionAction((spec["x"], spec["y"]), spec.get("h"), spec.get("v"))
    if a == "drive_straight":
        return DriveStraightAction()
    if a == "set_pose":
        return SetPositionAction((spec["x"], spec["y"]), spec.get("h"), spec.get("v"))
    if a == "stop":
        return StopWalkingAction()
    if a == "despawn":
        return DespawnEntityAction()
    raise ValueError(f"unknown action {a!r}")


__all__ = [n for n in list(globals()) if n.endswith("Action")] + ["make_action"]
