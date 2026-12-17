# syntax=docker/dockerfile:1.6
# ADSFuzz: Scenic -> (adsfuzz_bridge) -> scenario_simulator_v2 -> {simple_sensor_simulator | AWSIM} <-> Autoware
#
# Stages
#   ss2      : Autoware 2.1.1 (prebuilt, CUDA) + scenario_simulator_v2 built from source
#   runtime  : + adsfuzz_bridge (C++ ROS 2 node) + Scenic + adsfuzz python package + Shinjuku map
#
# Build:  scripts/build.sh            (daemon chosen in scripts/env.sh, label project=adsfuzz)
ARG BASE=ghcr.io/autowarefoundation/autoware:universe-devel-cuda-humble-2.1.1-amd64

############################################################ ss2
FROM ${BASE} AS ss2
LABEL project=adsfuzz
USER root
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ENV DEBIAN_FRONTEND=noninteractive

# scenario_simulator_v2 version pinned by autoware 2.1.1 (repositories/simulator.repos)
ARG SS2_VERSION=22.0.0
ARG BUILD_JOBS=24
WORKDIR /opt/ss2_ws
RUN git clone --depth 1 -b ${SS2_VERSION} https://github.com/tier4/scenario_simulator_v2.git src/scenario_simulator_v2 \
 && rm -rf src/scenario_simulator_v2/.git

RUN source /opt/ros/humble/setup.bash && source /opt/autoware/setup.bash \
 && apt-get update \
 && (rosdep update --rosdistro humble || true) \
 && rosdep install -y -r --from-paths src --ignore-src --rosdistro humble \
 && rm -rf /var/lib/apt/lists/*

RUN source /opt/ros/humble/setup.bash && source /opt/autoware/setup.bash \
 && MAKEFLAGS="-j${BUILD_JOBS}" colcon build \
      --install-base /opt/ss2 \
      --parallel-workers ${BUILD_JOBS} \
      --packages-up-to scenario_test_runner simple_sensor_simulator traffic_simulator \
        behavior_tree_plugin do_nothing_plugin \
      --cmake-args -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF -DCMAKE_CXX_FLAGS="-w" \
 && rm -rf build log

############################################################ runtime
FROM ss2 AS runtime
ARG BUILD_JOBS=24

# --- Shinjuku map (Lanelet2 + point cloud) used by AWSIM's demo & SS2 connection scene
RUN apt-get update && apt-get install -y --no-install-recommends unzip curl python3-venv libvulkan1 \
      x11-utils libgl1 libglu1-mesa xvfb xauth \
 && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /opt/adsfuzz/maps && cd /opt/adsfuzz/maps \
 && curl -fsSL -o shinjuku_map.zip https://github.com/autowarefoundation/AWSIM/releases/download/v1.3.0/shinjuku_map.zip \
 && unzip -q shinjuku_map.zip && rm shinjuku_map.zip \
 && printf 'projector_type: MGRS\nvertical_datum: WGS84\nmgrs_grid: 54SUE\n' \
      > /opt/adsfuzz/maps/shinjuku_map/map/map_projector_info.yaml

# --- Python side (Scenic 3 + fuzzer) in its own isolated venv (no system site-packages:
#     Ubuntu's numpy-1 matplotlib would clash with Scenic's numpy-2)
COPY pyproject.toml /opt/adsfuzz/src/pyproject.toml
COPY adsfuzz /opt/adsfuzz/src/adsfuzz
# targets/autoware.py reads configs/autoware_params.yaml relative to the package
COPY configs /opt/adsfuzz/src/configs
RUN python3 -m venv /opt/adsfuzz-venv \
 && ln -sf /opt/adsfuzz-venv/bin/adsfuzz /usr/local/bin/adsfuzz \
 && /opt/adsfuzz-venv/bin/pip install --no-cache-dir -U pip \
 && /opt/adsfuzz-venv/bin/pip install --no-cache-dir -e "/opt/adsfuzz/src[dev]"

# --- C++ bridge node
COPY ros2_ws/src /opt/adsfuzz_ws/src
RUN source /opt/ros/humble/setup.bash && source /opt/autoware/setup.bash && source /opt/ss2/setup.bash \
 && cd /opt/adsfuzz_ws \
 && MAKEFLAGS="-j${BUILD_JOBS}" colcon build --install-base /opt/adsfuzz_ros \
      --cmake-args -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF \
 && rm -rf build log

# EKF: keep each NDT pose for 10 EKF steps (200 ms) instead of 5 (100 ms).  NDT runs at the
# LiDAR rate (10 Hz); with 5 steps a single late scan leaves an EKF cycle without a pose, the
# EKF diagnostic goes WARN ("pose topic is delay", delay=nan), autonomous mode becomes
# unavailable and Autoware flickers into MRM.  Happens with AWSIM when the host is busy.
# Same for twist (IMU + wheel speed, ~60 Hz): when the GPU is shared, AWSIM's frame rate drops
# and it publishes sensors in bursts with ~100 ms gaps, longer than 2 steps (40 ms) -> 6 steps
# (120 ms), with a queue big enough to hold one burst.
RUN F=/opt/autoware/autoware_localization_config/share/autoware_localization_config/config/ekf_localizer.param.yaml \
 && sed -i 's/pose_smoothing_steps: 5$/pose_smoothing_steps: 10  # adsfuzz: 5 -> 10/; s/max_pose_queue_size: 5 /max_pose_queue_size: 10 /' "$F" \
 && sed -i 's/twist_smoothing_steps: 2$/twist_smoothing_steps: 6  # adsfuzz: 2 -> 6/; s/max_twist_queue_size: 2 /max_twist_queue_size: 10 /' "$F" \
 && grep -q "pose_smoothing_steps: 10" "$F" && grep -q "max_pose_queue_size: 10" "$F" \
 && grep -q "twist_smoothing_steps: 6" "$F" && grep -q "max_twist_queue_size: 10" "$F"
# Planning speed ceiling: Autoware 2.1.1 ships max_vel 4.17 m/s (15 km/h).  Raise the ceiling to
# 16.67 m/s (60 km/h); the actual limit is set per run (backend.ego_max_speed, default 40 km/h)
# through SS2's velocity-limit API, which can only lower it below this ceiling.
RUN for F in /opt/autoware/autoware_planning_config/share/autoware_planning_config/config/scenario_planning/common/common.param.yaml \
             /opt/autoware/autoware_core_planning/share/autoware_core_planning/config/common.param.yaml; do \
      [ -f "$F" ] && sed -i 's/^\(\s*\)max_vel: 4.17 /\1max_vel: 16.67  # adsfuzz: 4.17 -> 16.67 /' "$F"; \
    done \
 && grep -q "max_vel: 16.67" /opt/autoware/autoware_planning_config/share/autoware_planning_config/config/scenario_planning/common/common.param.yaml
COPY docker/cyclonedds.xml /opt/adsfuzz/cyclonedds.xml
COPY docker/entrypoint.sh /usr/local/bin/adsfuzz-entrypoint.sh
RUN chmod +x /usr/local/bin/adsfuzz-entrypoint.sh

ENV ADSFUZZ_LANELET2_MAP=/opt/adsfuzz/maps/shinjuku_map/map/lanelet2_map.osm \
    ADSFUZZ_MAP_PATH=/opt/adsfuzz/maps/shinjuku_map/map \
    RMW_IMPLEMENTATION=rmw_cyclonedds_cpp \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=all

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/adsfuzz-entrypoint.sh"]
CMD ["bash"]
