# Launches Autoware for SS2, but with the HD map of the `map` fuzz target.
#
# scenario_simulator_v2 starts Autoware with
#     ros2 launch <autoware_launch_package> <autoware_launch_file> <autoware.* args> map_path:=<SS2 map> ...
# and appends map_path *after* the user arguments, so it cannot be overridden from outside.
# adsfuzz therefore points SS2 at this file (autoware_launch_package:=adsfuzz_bridge) when a
# run gives Autoware a different map than the simulator; it forwards every argument to the
# real Autoware launch file and replaces the map:
#
#   ADSFUZZ_AUTOWARE_LAUNCH_PACKAGE  (default autoware_launch)
#   ADSFUZZ_AUTOWARE_LAUNCH_FILE     (e.g. planning_simulator.launch.xml)
#   ADSFUZZ_ADS_MAP_PATH             map directory handed to Autoware
import os
from pathlib import Path

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import IncludeLaunchDescription, OpaqueFunction
from launch.launch_description_sources import AnyLaunchDescriptionSource


def _setup(context, *args, **kwargs):
    pkg = os.environ.get("ADSFUZZ_AUTOWARE_LAUNCH_PACKAGE", "autoware_launch")
    fname = os.environ["ADSFUZZ_AUTOWARE_LAUNCH_FILE"]
    path = Path(get_package_share_directory(pkg)) / "launch" / fname
    forwarded = dict(context.launch_configurations)
    ads_map = os.environ.get("ADSFUZZ_ADS_MAP_PATH")
    if ads_map:
        print(f"[adsfuzz.autoware_wrapper] map_path {forwarded.get('map_path')} -> {ads_map}")
        forwarded["map_path"] = ads_map
    return [IncludeLaunchDescription(AnyLaunchDescriptionSource(str(path)),
                                     launch_arguments=list(forwarded.items()))]


def generate_launch_description():
    return LaunchDescription([OpaqueFunction(function=_setup)])
