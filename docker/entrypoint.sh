#!/bin/bash
# ADSFuzz container entrypoint: optional UID remap (files written to bind mounts belong
# to the host user), DDS tuning (needs --cap-add NET_ADMIN or --privileged), and
# sourcing of ROS 2 / Autoware / SS2 / adsfuzz overlays.
set -e
try_set() { "$@" >/dev/null 2>&1 || true; }
try_set ip link set lo multicast on
try_set sysctl -w net.core.rmem_max=2147483647
try_set sysctl -w net.ipv4.ipfrag_time=3
try_set sysctl -w net.ipv4.ipfrag_high_thresh=134217728

cat > /etc/profile.d/adsfuzz.sh <<'EOS'
source /opt/ros/humble/setup.bash
source /opt/autoware/setup.bash
source /opt/ss2/setup.bash
source /opt/adsfuzz_ros/setup.bash
# NOTE: do not put /opt/adsfuzz-venv/bin on PATH: SS2 launches Autoware via `python3 ros2 launch`,
# which must stay the system (ROS) python.  Only the adsfuzz CLI is exposed (symlink in /usr/local/bin).
export CYCLONEDDS_URI=${ADSFUZZ_CYCLONEDDS_URI:-file:///opt/adsfuzz/cyclonedds.xml}
EOS
# shellcheck disable=SC1091
source /etc/profile.d/adsfuzz.sh

if [ "$(id -u)" = "0" ] && [ -n "${HOST_UID}" ] && [ "${HOST_UID}" != "0" ]; then
  usermod -u "${HOST_UID}" aw >/dev/null 2>&1 || true
  groupmod -g "${HOST_GID:-$HOST_UID}" aw >/dev/null 2>&1 || true
  export HOME=/home/aw
  exec gosu aw bash -c 'source /etc/profile.d/adsfuzz.sh; exec "$@"' bash "$@"
fi
# HOST_UID=0: rootless docker (container root == host user); keep aw's home for Autoware.
[ "${HOST_UID:-}" = "0" ] && export HOME=/home/aw
exec "$@"
