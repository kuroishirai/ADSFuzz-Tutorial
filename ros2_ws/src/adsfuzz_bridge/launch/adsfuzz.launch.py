# Launch: adsfuzz_bridge (+ simple_sensor_simulator) ; Autoware is launched by SS2's
# concealer when the bridge spawns the ego.  Modeled on scenario_test_runner.launch.py
# (scenario_simulator_v2 22.0.0) with openscenario_interpreter replaced by our bridge.
#
#   ros2 launch adsfuzz_bridge adsfuzz.launch.py map_path:=/opt/adsfuzz/maps/shinjuku_map/map port:=7777
from pathlib import Path

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction, Shutdown
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

ARGS = {
    # name: default
    "map_path": "/opt/adsfuzz/maps/shinjuku_map/map",
    "lanelet2_map_file": "lanelet2_map.osm",
    "port": "7777",                       # Scenic <-> bridge (ZeroMQ REP)
    "ss2_port": "5555",                   # bridge <-> sensor simulator (simple_sensor_simulator | AWSIM)
    "architecture_type": "awf/universe/20250130",
    "autoware_launch_package": "autoware_launch",
    "autoware_launch_file": "planning_simulator.launch.xml",
    "launch_autoware": "true",
    "launch_simple_sensor_simulator": "true",
    "launch_visualization": "true",
    "launch_rviz": "false",
    "sensor_model": "sample_sensor_kit",
    "vehicle_model": "sample_vehicle",
    "vehicle_id": "default",
    "initialize_duration": "120",
    "initialize_localization": "10",
    "global_frame_rate": "20.0",
    "global_real_time_factor": "1.0",
    "simulate_localization": "true",
    "consider_pose_by_road_slope": "true",
    "consider_acceleration_by_road_slope": "false",
    "use_sim_time": "false",
    "record": "false",
    "record_option": "",
    "record_storage_id": "",
    "output_directory": "/tmp",
    "sigterm_timeout": "8",
    "speed_condition": "legacy",
    "pedestrian_ignore_see_around": "blind",
    "use_custom_centerline": "true",
    "publish_empty_context": "false",
    "trajectory_based_detection_offset": "0.0",
    "use_trajectory_based_front_entity_detection": "false",
    "attach_sensors": "true",
    "attach_traffic_light_detector": "true",
    "parameter_file_path": "",
    "rviz_config": "",                    # default: autoware_launch/rviz/autoware.rviz
}

BOOLS = {"launch_autoware", "simulate_localization", "consider_pose_by_road_slope",
         "consider_acceleration_by_road_slope", "use_sim_time", "record", "use_custom_centerline",
         "publish_empty_context", "use_trajectory_based_front_entity_detection", "attach_sensors",
         "attach_traffic_light_detector"}
INTS = {"initialize_duration", "initialize_localization", "sigterm_timeout"}
FLOATS = {"global_frame_rate", "global_real_time_factor", "trajectory_based_detection_offset"}


def _typed(name, value):
    if name in BOOLS:
        return value.lower() == "true"
    if name in INTS:
        return int(float(value))
    if name in FLOATS:
        return float(value)
    return value


def launch_setup(context, *args, **kwargs):
    v = {k: LaunchConfiguration(k).perform(context) for k in ARGS}
    print("[adsfuzz.launch] " + " ".join(f"{k}={v[k]}" for k in sorted(v)))

    common = {k: _typed(k, v[k]) for k in (
        "architecture_type", "autoware_launch_package", "autoware_launch_file", "launch_autoware",
        "sensor_model", "vehicle_model", "vehicle_id", "initialize_duration",
        "initialize_localization", "simulate_localization", "consider_pose_by_road_slope",
        "consider_acceleration_by_road_slope", "use_sim_time", "record", "record_option",
        "record_storage_id", "sigterm_timeout", "speed_condition", "pedestrian_ignore_see_around",
        "use_custom_centerline", "publish_empty_context", "trajectory_based_detection_offset",
        "use_trajectory_based_front_entity_detection")}
    common["rviz_config"] = v["rviz_config"] or str(
        Path(get_package_share_directory("autoware_launch")) / "rviz/autoware.rviz")
    common["port"] = int(v["ss2_port"])
    common["map_path"] = v["map_path"]
    common["lanelet2_map_file"] = v["lanelet2_map_file"]

    params = [common]
    if v["vehicle_model"]:
        desc = get_package_share_directory(v["vehicle_model"] + "_description")
        params += [desc + "/config/vehicle_info.param.yaml",
                   desc + "/config/simulator_model.param.yaml"]
    # autoware.<name>:=<value> launch args are forwarded to Autoware (fuzzable Autoware config)
    prefixed = [k[9:] + ":=" + val for k, val in context.launch_configurations.items()
                if k.startswith("autoware.")]
    if prefixed:
        params.append({"autoware.": prefixed})
    pfile = v["parameter_file_path"] or str(
        Path(get_package_share_directory("scenario_test_runner")) / "config/parameters.yaml")
    params.append(pfile)

    bridge_params = params + [{
        "bridge_port": int(v["port"]),
        "global_frame_rate": float(v["global_frame_rate"]),
        "global_real_time_factor": float(v["global_real_time_factor"]),
        "attach_sensors": _typed("attach_sensors", v["attach_sensors"]),
        "attach_traffic_light_detector": _typed("attach_traffic_light_detector",
                                                v["attach_traffic_light_detector"]),
    }]

    return [
        # NOTE: no `name=` here -- it would rename *every* node in the process (including the
        # concealer node SS2 creates for Autoware), which trips Autoware's
        # duplicated_node_checker and blocks autonomous mode.
        Node(package="adsfuzz_bridge", executable="bridge_node", namespace="simulation",
             output="screen", parameters=bridge_params,
             on_exit=Shutdown()),
        Node(package="simple_sensor_simulator", executable="simple_sensor_simulator_node",
             namespace="simulation", output="screen", parameters=params,
             condition=IfCondition(v["launch_simple_sensor_simulator"]), on_exit=Shutdown()),
        Node(package="traffic_simulator", executable="visualization_node",
             namespace="simulation", output="log", parameters=params,
             condition=IfCondition(v["launch_visualization"])),
        Node(package="rviz2", executable="rviz2", name="rviz2", output="log",
             condition=IfCondition(v["launch_rviz"]),
             arguments=["-d", str(Path(get_package_share_directory("traffic_simulator"))
                                  / "config/scenario_simulator_v2.rviz")]),
    ]


def generate_launch_description():
    return LaunchDescription(
        [DeclareLaunchArgument(k, default_value=d) for k, d in ARGS.items()]
        + [OpaqueFunction(function=launch_setup)])
