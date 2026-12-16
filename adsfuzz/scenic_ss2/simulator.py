"""Scenic 3 simulator interface for scenario_simulator_v2 (via the adsfuzz bridge).

Flow per run (matches the slides: (3) place -> (4) step -> (5) finish):
  setup():   spawn ego first (-> SS2 launches Autoware), then NPCs; set ego
             route, wait for Autoware to engage, set default signal states,
             start NPC logic.
  step():    send queued per-entity commands, advance one frame, read back
             states; record the frame into ``trace``.
  destroy(): close the bridge session.

The finished trace is exposed as ``SS2Simulator.last_trace`` for the oracles.
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Optional

from scenic.core.simulators import Simulation, SimulationCreationError, Simulator
from scenic.core.vectors import Vector

from ..bridge.base import Bridge

# The runner installs the bridge of the current run here (stack lifecycle is
# owned by the runner, not by Scenic).  Without it we fall back to LiteBridge.
_RUNTIME: Dict[str, Any] = {"bridge": None, "options": {}}


def install_runtime(bridge: Optional[Bridge], **options) -> None:
    _RUNTIME["bridge"] = bridge
    _RUNTIME["options"] = options



class EngageError(SimulationCreationError):
    """Autoware never became ready at the start pose (e.g. localization could not be
    initialised there).  The run cannot start: the input is invalid, not a tool fault."""

class SS2Simulator(Simulator):
    last_trace: Optional[dict] = None

    def __init__(self, bridge: Optional[Bridge] = None, timestep: float = 0.05,
                 lanelet2_map: Optional[str] = None, engage_timeout: float = 300.0,
                 default_signal_state: Optional[str] = "green",
                 stop_on_collision: bool = True, stop_on_goal: bool = True,
                 settle_steps: int = 0, default_signal_scope: str = "route",
                 ego_max_speed: Optional[float] = None, ego_sensor: Optional[dict] = None):
        super().__init__()
        self.ego_sensor = dict(ego_sensor or {})
        self.bridge = bridge
        self.timestep = timestep
        self.lanelet2_map = lanelet2_map
        self.engage_timeout = engage_timeout
        self.ego_max_speed = ego_max_speed
        self.default_signal_state = default_signal_state
        self.stop_on_collision = stop_on_collision
        self.stop_on_goal = stop_on_goal
        self.settle_steps = settle_steps
        # "route": only the signals on the ego's route get the default state (scenario
        # TrafficSignal objects set the others they care about).  "all": every signal in
        # the map.  SS2 re-sends every known signal state to the sensor simulator each
        # frame, and AWSIM applies them on its main thread, so "all" (~300 lights on
        # Shinjuku) slows AWSIM down enough to jitter sensor timing (-> Autoware MRM).
        self.default_signal_scope = default_signal_scope

    @classmethod
    def from_runtime(cls, timestep=0.05, lanelet2_map=None):
        opts = dict(_RUNTIME["options"])
        bridge = _RUNTIME["bridge"]
        if bridge is None:
            from ..bridge.lite import LiteBridge

            bridge = LiteBridge(lanelet2_map, dt=timestep)
        opts.setdefault("timestep", timestep)
        return cls(bridge=bridge, lanelet2_map=lanelet2_map, **opts)

    def createSimulation(self, scene, **kwargs):
        if kwargs.get("timestep") is None:
            kwargs["timestep"] = self.timestep
        return SS2Simulation(scene, self, **kwargs)


class SS2Simulation(Simulation):
    def __init__(self, scene, simulator: SS2Simulator, **kwargs):
        self.sim = simulator
        self.bridge = simulator.bridge
        self.pending: List[dict] = []
        self.names: Dict[int, str] = {}
        self.spawned: Dict[str, Any] = {}
        self.despawned = set()
        self.signalStates: Dict[int, str] = {}
        self.state: Dict[str, Any] = {"entities": {}, "time": 0.0}
        self.frames: List[dict] = []
        self.events: List[dict] = []
        self.doneReason: Optional[str] = None
        self.meta: Dict[str, Any] = {}
        self._counter = 0
        self._wall0 = time.time()
        super().__init__(scene, **kwargs)

    # ------------------------------------------------------------ helpers
    def nameOf(self, obj) -> str:
        key = id(obj)
        if key not in self.names:
            name = getattr(obj, "ss2_name", None)
            if not name:
                kind = getattr(obj, "ss2_kind", "obj")
                self._counter += 1
                name = f"{kind}{self._counter}"
            self.names[key] = name
        return self.names[key]

    def queueCommand(self, cmd: dict) -> None:
        self.pending.append(cmd)

    def markDespawned(self, obj) -> None:
        self.despawned.add(self.nameOf(obj))

    @staticmethod
    def _pose(obj) -> dict:
        from . import mapapi

        x, y = float(obj.position.x), float(obj.position.y)
        return {"x": x, "y": y, "z": mapapi.get_map().elevation_at((x, y)),
                "yaw": float(obj.heading) + math.pi / 2}

    # ------------------------------------------------------------ setup
    def setup(self):
        self.agents = []
        objs = sorted(self.scene.objects, key=lambda o: getattr(o, "ss2_kind", "") != "ego")
        for obj in objs:
            self._createObject(obj)

        ego = next((o for o in objs if getattr(o, "ss2_kind", "") == "ego"), None)
        if ego is not None and getattr(ego, "goal", None) is not None:
            g = ego.goal
            if hasattr(g, "position"):
                gx, gy, gyaw = float(g.position.x), float(g.position.y), float(g.heading) + math.pi / 2
            else:
                gx, gy, gyaw = float(g[0]), float(g[1]), float(g[2]) if len(g) > 2 else 0.0
            from . import mapapi

            self.meta["goal"] = {"x": gx, "y": gy, "z": mapapi.get_map().elevation_at((gx, gy)),
                                 "yaw": gyaw}
            self.bridge.ego_route([self.meta["goal"]])
            t0 = time.time()
            rep = self.bridge.engage(timeout=self.sim.engage_timeout,
                                     max_speed=self.sim.ego_max_speed)
            self.meta["engage_wall_s"] = time.time() - t0
            if not rep.get("ok"):
                raise EngageError(f"ego failed to engage: {rep.get('error')}")

        cmds = []
        if self.sim.default_signal_state:
            from . import mapapi

            if self.sim.default_signal_scope == "all" or "goal" not in self.meta:
                sids = mapapi.all_signal_ids()
            else:
                sids = self._route_signal_ids(ego)
            self.meta["default_signals"] = list(sids)
            for sid in sids:
                cmds.append({"type": "signal", "signal_id": sid,
                             "state": self.sim.default_signal_state})
                self.signalStates[sid] = self.sim.default_signal_state
        # objects marked disabled (slot trick) are never spawned; nothing to do here
        self.bridge.start_npc_logic()
        self.state = self.bridge.step(cmds)
        for _ in range(self.sim.settle_steps):
            self.state = self.bridge.step([])

        # early-termination hook (collision / goal) without touching scenario code
        dyn = self.scene.dynamicScenario
        orig = dyn._checkSimulationTerminationConditions

        def _check():
            return self.doneReason or orig()

        dyn._checkSimulationTerminationConditions = _check

    def _route_signal_ids(self, ego):
        from . import mapapi

        m = mapapi.get_map()
        g = self.meta["goal"]
        a = m.nearest_lanelet((float(ego.position.x), float(ego.position.y)),
                              float(ego.heading) + math.pi / 2)
        b = m.nearest_lanelet((g["x"], g["y"]), g["yaw"])
        route = m.shortest_route(a[0], b[0]) if a and b else None
        ids = []
        for lid in route or []:
            tl = m.traffic_light_for_lanelet(lid)
            if tl is not None and tl.id not in ids:
                ids.append(tl.id)
        return ids

    def createObjectInSimulator(self, obj):
        kind = getattr(obj, "ss2_kind", None)
        name = self.nameOf(obj)
        if kind is None or kind == "signal":
            return
        if getattr(obj, "ss2_disabled", False):
            self.despawned.add(name)
            return
        dims = {"length": float(obj.length), "width": float(obj.width),
                "height": float(obj.height)}
        try:
            self.bridge.spawn(name=name, kind=kind, pose=self._pose(obj), dims=dims,
                              subtype=str(getattr(obj, "ss2_subtype", "")),
                              model3d=str(getattr(obj, "ss2_model3d", "")),
                              speed=float(getattr(obj, "ss2_initial_speed", 0.0)),
                              sensor=(self.sim.ego_sensor or None) if kind == "ego" else None)
        except Exception as e:  # noqa: BLE001
            raise SimulationCreationError(f"spawn {name} failed: {e}") from e
        self.spawned[name] = {"kind": kind, "dims": dims, "subtype": getattr(obj, "ss2_subtype", "")}

    # ------------------------------------------------------------ stepping
    def actionsAreCompatible(self, agent, actions):
        return len(actions) <= 1

    def step(self):
        cmds, self.pending = self.pending, []
        self.state = self.bridge.step(cmds)
        frame = {
            "t": self.state.get("time", 0.0),
            "ents": self.state.get("entities", {}),
            "col": self.state.get("collisions", []),
            "ego": self.state.get("ego", {}),
            "sig": dict(self.signalStates),
        }
        if "wall" in self.state:
            frame["wall"] = self.state["wall"]
        if cmds:
            frame["cmd"] = cmds
        self.frames.append(frame)
        if self.state.get("collisions") and self.sim.stop_on_collision and not self.doneReason:
            self.doneReason = f"collision {self.state['collisions'][0]}"
        if self.state.get("ego", {}).get("goal_reached") and self.sim.stop_on_goal and not self.doneReason:
            self.doneReason = "ego reached goal"

    def getProperties(self, obj, properties):
        name = self.nameOf(obj)
        st = self.state.get("entities", {}).get(name)
        if st is None:  # signal objects, disabled slots, despawned entities
            vals = dict(position=obj.position, yaw=obj.yaw, pitch=obj.pitch, roll=obj.roll,
                        velocity=Vector(0, 0, 0), angularVelocity=Vector(0, 0, 0),
                        speed=0.0, angularSpeed=0.0)
        else:
            yaw = st["yaw"] - math.pi / 2
            v = st.get("speed", 0.0)
            vals = dict(position=Vector(st["x"], st["y"], 0.0),  # 2D for Scenic; z kept in trace
                        yaw=yaw, pitch=0.0, roll=0.0,
                        velocity=Vector(v * math.cos(st["yaw"]), v * math.sin(st["yaw"]), 0.0),
                        angularVelocity=Vector(0, 0, 0), speed=float(v), angularSpeed=0.0)
        for p in properties:
            vals.setdefault(p, None)
        return {p: vals[p] for p in properties}

    def destroy(self):
        SS2Simulator.last_trace = {
            "backend": getattr(self.bridge, "backend_name", "?"),
            "dt": self.timestep,
            "entities": self.spawned,
            "meta": self.meta,
            "done_reason": self.doneReason,
            "wall_s": time.time() - self._wall0,
            "frames": self.frames,
        }
