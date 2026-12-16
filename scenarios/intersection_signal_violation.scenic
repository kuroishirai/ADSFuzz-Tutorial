"""Signalised intersection: a red-light violator (vehicle) and/or a pedestrian
crossing against the signal, while Autoware drives the ego through on green.

Structural params (concrete; chosen by the fuzzer): ego_route, crossing_index,
crosswalk_index, hazard_pattern.  Continuous params use Range() so plain Scenic
sampling (seed) works too; the fuzzer overrides them with concrete values.
"""
model adsfuzz.scenic_ss2.model
from adsfuzz.scenic_ss2 import mapapi

# ---------------- structural (fuzzer-selected, must be concrete)
param ego_route = 0                       # ego route: index into the 50 routes that cross another lane (mod 50)
param crossing_index = 0                  # which crossing lane the red-light violator comes from (mod #crossings)
param crosswalk_index = 0                 # which crosswalk the pedestrian uses (mod #crosswalks; none -> no pedestrian)
param hazard_pattern = "vehicle"          # vehicle | pedestrian | both
param cross_signal_state = "red"          # light of the violator's lane
param ego_signal_state = "green"          # light of the ego's lane

# ---------------- continuous (Scenic samples unless overridden)
param ego_start_s = Range(5.0, 25.0)              # ego start: metres from the start of its route
param violator_speed_mps = Range(8.0, 12.0)
param violator_runup_m = Range(20.0, 55.0)        # violator starts this far before the conflict point
param violator_ttc_margin_s = Range(-1.0, 1.5)    # violator reaches the conflict point this many s before ego (<0: after)
param pedestrian_speed_mps = Range(0.8, 2.5)
param pedestrian_trigger_m = Range(10.0, 45.0)    # pedestrian starts crossing when ego is this close
param domain_timeout_s = 75.0

ROUTES = mapapi.routes_with("crossing")
ROUTE = ROUTES[int(globalParameters.ego_route) % len(ROUTES)]
H = mapapi.hazards(ROUTE)
C = H["crossing"][int(globalParameters.crossing_index) % len(H["crossing"])]
pattern = globalParameters.hazard_pattern

# ---------------- ego (driven by Autoware)
gx, gy, gyaw = mapapi.route_goal(ROUTE)
ego = new EgoCar at mapapi.routePoint(ROUTE, globalParameters.ego_start_s),
        facing mapapi.routeHeading(ROUTE, globalParameters.ego_start_s),
        with goal (gx, gy, gyaw)

# ---------------- red-light violator on the crossing lane
conflict = mapapi.route_conflict_point(ROUTE, C["s_route"])
vs = max(0.0, C["run_up"] - globalParameters.violator_runup_m)
violator = new Car at mapapi.alongPoint(C["upstream"], vs),
        facing mapapi.alongHeading(C["upstream"], vs),
        with ss2_disabled (pattern == "pedestrian"),
        with behavior SignalViolator(globalParameters.violator_speed_mps, conflict,
                                     60.0, globalParameters.violator_ttc_margin_s,
                                     mapapi.chainPoints(C["upstream"], vs))

# ---------------- pedestrian on a crosswalk crossing the route
if H["crosswalk"]:
    CW = H["crosswalk"][int(globalParameters.crosswalk_index) % len(H["crosswalk"])]
    cw_id = CW["lanelet"]
else:
    cw_id = None
if cw_id is not None:
    ped = new Pedestrian at mapapi.lanePoint(cw_id, 0.02),
            facing mapapi.laneHeading(cw_id, 0.02),
            with ss2_disabled (pattern == "vehicle"),
            with behavior CrossRoad(globalParameters.pedestrian_speed_mps,
                                    mapapi.laneEndBeyond(cw_id, 3.0),
                                    globalParameters.pedestrian_trigger_m)

# ---------------- signals: ego's light green, crossing light red (=> violation)
ego_sig = new TrafficSignal with signal_id (mapapi.signals_on_route(ROUTE)[0]),
            with behavior SignalProgram([globalParameters.ego_signal_state], [1e6])
if C["signal_id"] is not None:
    cross_sig = new TrafficSignal with signal_id C["signal_id"],
                  with behavior SignalProgram([globalParameters.cross_signal_state], [1e6])

terminate after globalParameters.domain_timeout_s seconds
