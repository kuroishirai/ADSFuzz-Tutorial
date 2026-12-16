"""Car-following hazards on an ego route: a lead vehicle that brakes suddenly,
a vehicle cutting in from an adjacent lane, and an optional static obstacle that
partially blocks the lane.  Slot trick: every actor is declared; unused ones are
disabled (never spawned) via the `use_*` params.
"""
model adsfuzz.scenic_ss2.model
from adsfuzz.scenic_ss2 import mapapi

# ---------------- structural (concrete)
param ego_route = 0
param adjacent_index = 0
param use_lead = True
param use_cut_in = True
param use_obstacle = False
param lead_type = "Car"            # Car | Truck | Bus

# ---------------- continuous
param ego_start_s = Range(3.0, 15.0)
param lead_gap_m = Range(15.0, 50.0)
param lead_speed_mps = Range(4.0, 12.0)
param lead_brake_trigger_m = Range(8.0, 30.0)
param cut_in_frac = Range(0.2, 0.9)
param cut_in_speed_mps = Range(5.0, 14.0)
param cut_in_trigger_m = Range(5.0, 25.0)
param obstacle_gap_m = Range(40.0, 120.0)
param obstacle_offset_m = Range(-1.5, 1.5)
param domain_timeout_s = 70.0

ROUTE = int(globalParameters.ego_route) % len(mapapi.ego_routes())
H = mapapi.hazards(ROUTE)
A = H["adjacent"][int(globalParameters.adjacent_index) % len(H["adjacent"])]
R = mapapi.ego_routes()[ROUTE]

gx, gy, gyaw = mapapi.route_goal(ROUTE)
ego = new EgoCar at mapapi.routePoint(ROUTE, globalParameters.ego_start_s),
        facing mapapi.routeHeading(ROUTE, globalParameters.ego_start_s),
        with goal (gx, gy, gyaw)

lead_s = globalParameters.ego_start_s + globalParameters.lead_gap_m
LeadClass = {"Car": Car, "Truck": Truck, "Bus": Bus}[globalParameters.lead_type]
lead = new LeadClass at mapapi.routePoint(ROUTE, lead_s),
        facing mapapi.routeHeading(ROUTE, lead_s),
        with ss2_disabled (not globalParameters.use_lead),
        with behavior SuddenBrake(globalParameters.lead_speed_mps,
                                  globalParameters.lead_brake_trigger_m)

direction = "right" if A["side"] == "left" else "left"
cutter = new Car at mapapi.lanePoint(A["lanelet"], globalParameters.cut_in_frac),
        facing mapapi.laneHeading(A["lanelet"], globalParameters.cut_in_frac),
        with ss2_disabled (not globalParameters.use_cut_in),
        with behavior CutIn(globalParameters.cut_in_speed_mps,
                            globalParameters.cut_in_trigger_m, direction)

obs_s = globalParameters.ego_start_s + globalParameters.obstacle_gap_m
obstacle = new Obstacle at mapapi.routePoint(ROUTE, obs_s, globalParameters.obstacle_offset_m),
        facing mapapi.routeHeading(ROUTE, obs_s),
        with ss2_disabled (not globalParameters.use_obstacle)

terminate after globalParameters.domain_timeout_s seconds
