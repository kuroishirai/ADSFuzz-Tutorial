"""Scenic world model for scenario_simulator_v2 (+ Autoware, + AWSIM).

    model adsfuzz.scenic_ss2.model

Coordinates: Autoware ``map`` frame of the Lanelet2 map (``param lanelet2_map``).
Ego is driven by Autoware; everything else (vehicles, pedestrians, obstacles,
traffic-light colours) is driven by Scenic behaviors through SS2.
"""

import math
from adsfuzz.scenic_ss2 import mapapi
from adsfuzz.scenic_ss2.simulator import SS2Simulator
from adsfuzz.scenic_ss2.actions import *

param lanelet2_map = mapapi.default_map_path()
param timestep = 0.05

_map = mapapi.set_map(globalParameters.lanelet2_map)
road = mapapi.road_region()
crosswalk = mapapi.crosswalk_region()
roadDirection = mapapi.road_direction()

simulator SS2Simulator.from_runtime(timestep=globalParameters.timestep,
                                    lanelet2_map=globalParameters.lanelet2_map)

# ------------------------------------------------------------------ objects
class SS2Object:
    """Anything that is spawned in SS2."""
    ss2_kind: "misc"
    ss2_subtype: "UNKNOWN"
    ss2_model3d: ""
    ss2_name: None
    ss2_initial_speed: 0
    ss2_disabled: False      # slot trick: disabled objects are never spawned
    allowCollisions: True    # SS2 handles overlaps; Scenic requirements decide placement
    requireVisible: False

class Vehicle(SS2Object):
    ss2_kind: "vehicle"
    ss2_subtype: "CAR"

class Car(Vehicle):
    width: 2.1
    length: 4.5
    height: 1.8
    ss2_model3d: "taxi"

class Truck(Vehicle):
    ss2_subtype: "TRUCK"
    width: 2.5
    length: 8.0
    height: 3.0
    ss2_model3d: "truck"

class Bus(Vehicle):
    ss2_subtype: "BUS"
    width: 2.5
    length: 11.0
    height: 3.2
    ss2_model3d: "bus"

class Motorcycle(Vehicle):
    ss2_subtype: "MOTORCYCLE"
    width: 0.8
    length: 2.2
    height: 1.5
    ss2_model3d: "motorcycle"

class EgoCar(Car):
    ss2_kind: "ego"
    ss2_name: "ego"
    ss2_model3d: "lexus_rx450h"
    width: 1.92
    length: 4.89
    height: 2.5
    goal: None               # OrientedPoint or (x, y, yaw_map)

class Pedestrian(SS2Object):
    ss2_kind: "pedestrian"
    ss2_subtype: "PEDESTRIAN"
    ss2_model3d: "human"
    width: 0.6
    length: 0.6
    height: 1.8

class Obstacle(SS2Object):
    ss2_kind: "misc"
    width: 1.0
    length: 1.0
    height: 1.0

class TrafficSignal(SS2Object):
    """Not a physical object: a handle whose behavior sets a signal's colour."""
    ss2_kind: "signal"
    signal_id: None
    width: 0.1
    length: 0.1
    height: 0.1

# ---------------------------------------------------------------- behaviors
behavior Idle():
    while True:
        wait

behavior Cruise(speed):
    """Follow the lane at a target speed."""
    take SetVelocityAction(speed)
    while True:
        wait

behavior WaitUntilEgoWithin(dist):
    while (distance from self to ego) > dist:
        wait

behavior StartWhenEgoClose(dist, speed):
    """Stay still until ego is within `dist` m, then accelerate to `speed`."""
    take SetVelocityAction(0)
    do WaitUntilEgoWithin(dist)
    take SetVelocityAction(speed)
    while True:
        wait

behavior SuddenBrake(speed, trigger_dist, decel_speed=0):
    """Lead vehicle that brakes hard when ego gets close (reckless lead)."""
    take SetVelocityAction(speed)
    do WaitUntilEgoWithin(trigger_dist)
    take SetVelocityAction(decel_speed, False)
    while True:
        wait

behavior CutIn(speed, trigger_dist, direction):
    """Drive alongside, then change lanes in front of ego."""
    take SetVelocityAction(speed)
    do WaitUntilEgoWithin(trigger_dist)
    take LaneChangeAction(direction)
    while True:
        wait

behavior SignalViolator(speed, conflict_point, ego_arrival_s, ttc_margin, path=None):
    """Red-light runner: waits, then starts so that it reaches the conflict point
    roughly when ego is expected to.  If `path` (list of points) is given it is
    followed as a trajectory, which in SS2 ignores traffic lights (SS2's default
    lane-following NPC logic would stop at the red light)."""
    take SetVelocityAction(0)
    while True:
        d_self = distance from self to conflict_point
        d_ego = distance from ego to conflict_point
        t_self = d_self / max(speed, 0.1)
        t_ego = d_ego / max(ego.speed, 1.0)
        if t_self + ttc_margin >= t_ego or simulation().currentRealTime > ego_arrival_s:
            break
        wait
    if path is not None:
        take FollowTrajectoryAction(path, speed)
        wait
    take SetVelocityAction(speed)
    while True:
        wait

behavior CrossRoad(speed, target, trigger_dist):
    """Pedestrian that starts crossing toward `target` when ego is close.
    Implemented as trajectory following: in SS2, acquire-position requests for
    pedestrians on crosswalks are not reliable, trajectory following is."""
    take StopWalkingAction()
    do WaitUntilEgoWithin(trigger_dist)
    take FollowTrajectoryAction(mapapi.line_points(self.position, target), speed)
    while True:
        wait

behavior SignalProgram(states, durations, offset_s=0.0):
    """Cycle a traffic light through `states` with `durations` [s].  The first
    `offset_s` seconds are taken off the first phase (phase shift between runs)."""
    i = 0
    first = True
    while True:
        take SetTrafficLightAction(states[i % len(states)])
        dur = durations[i % len(durations)]
        if first and len(durations) > 1:
            dur = max(0.5, dur - offset_s)
        first = False
        steps = max(1, int(dur / simulation().timestep))
        for _ in range(steps - 1):
            wait
        i += 1

behavior DespawnImmediately():
    take DespawnEntityAction()
    while True:
        wait

behavior Lifecycle(inner, appear_t, home, home_heading, despawn_t):
    """Appear / disappear during the run (slide 11 "実行中の出現と消滅").
    The object is spawned far away and moved to `home` at `appear_t` (slide 13
    work-around); at `despawn_t` it is removed with DespawnEntityAction."""
    if appear_t is not None:
        while simulation().currentRealTime < appear_t:
            wait
        take SetPositionAction(home, home_heading, 0.0)
    if despawn_t is None:
        do inner
    else:
        try:
            do inner
        interrupt when simulation().currentRealTime >= despawn_t:
            take DespawnEntityAction()
            while True:
                wait

behavior Scripted(speed, steps):
    """A short program of Actions (each step: wait for a time or for ego to come
    close, then take one Action).  Generated by the `actors` fuzz target."""
    take SetVelocityAction(speed)
    for st in steps:
        if st["trig"] == "time":
            while simulation().currentRealTime < st["at"]:
                wait
        else:
            while (distance from self to ego) > st["dist"]:
                wait
        take make_action(st, self)
    while True:
        wait
